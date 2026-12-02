#include "syssage/reactor.hpp"

#include <spdlog/spdlog.h>
#include <sys/signalfd.h>
#include <sys/timerfd.h>
#include <unistd.h>

#include <cerrno>
#include <cstring>
#include <exception>

namespace syssage {

Reactor::Reactor() : epoll_fd_(::epoll_create1(EPOLL_CLOEXEC)) {
  if (!epoll_fd_.valid()) {
    spdlog::error("epoll_create1 failed: {}", std::strerror(errno));
    return;
  }
  sigset_t mask;
  sigemptyset(&mask);
  sigaddset(&mask, SIGINT);
  sigaddset(&mask, SIGTERM);
  if (pthread_sigmask(SIG_BLOCK, &mask, &old_mask_) != 0) {
    spdlog::error("pthread_sigmask failed");
    return;
  }
  signals_blocked_ = true;
  const int sfd = ::signalfd(-1, &mask, SFD_NONBLOCK | SFD_CLOEXEC);
  if (sfd < 0) {
    spdlog::error("signalfd failed: {}", std::strerror(errno));
    return;
  }
  auto entry = std::make_unique<Entry>();
  entry->timer_fd = UniqueFd(sfd);
  entry->fd = sfd;
  entry->is_signal = true;
  if (!register_entry(std::move(entry), EPOLLIN)) spdlog::error("cannot register signalfd");
}

Reactor::~Reactor() {
  entries_.clear();
  if (signals_blocked_) pthread_sigmask(SIG_SETMASK, &old_mask_, nullptr);
}

bool Reactor::register_entry(std::unique_ptr<Entry> entry, uint32_t events) {
  if (!epoll_fd_.valid()) return false;
  epoll_event ev{};
  ev.events = events;
  ev.data.ptr = entry.get();
  if (::epoll_ctl(epoll_fd_.get(), EPOLL_CTL_ADD, entry->fd, &ev) != 0) {
    spdlog::error("epoll_ctl(ADD) failed: {}", std::strerror(errno));
    return false;
  }
  entries_.push_back(std::move(entry));
  return true;
}

bool Reactor::add_timer(std::chrono::milliseconds interval, Callback callback,
                        bool fire_immediately) {
  if (interval.count() <= 0) return false;
  const int tfd = ::timerfd_create(CLOCK_MONOTONIC, TFD_NONBLOCK | TFD_CLOEXEC);
  if (tfd < 0) {
    spdlog::error("timerfd_create failed: {}", std::strerror(errno));
    return false;
  }
  auto entry = std::make_unique<Entry>();
  entry->timer_fd = UniqueFd(tfd);
  entry->fd = tfd;
  entry->timer_callback = std::move(callback);

  const auto to_timespec = [](std::chrono::nanoseconds ns) {
    timespec ts{};
    ts.tv_sec = static_cast<time_t>(ns.count() / 1'000'000'000);
    ts.tv_nsec = static_cast<long>(ns.count() % 1'000'000'000);
    return ts;
  };
  itimerspec spec{};
  spec.it_interval = to_timespec(interval);
  spec.it_value = to_timespec(fire_immediately ? std::chrono::nanoseconds(1) : interval);
  if (::timerfd_settime(tfd, 0, &spec, nullptr) != 0) {
    spdlog::error("timerfd_settime failed: {}", std::strerror(errno));
    return false;
  }
  return register_entry(std::move(entry), EPOLLIN);
}

bool Reactor::add_fd(int fd, uint32_t events, FdCallback callback) {
  auto entry = std::make_unique<Entry>();
  entry->fd = fd;
  entry->fd_callback = std::move(callback);
  return register_entry(std::move(entry), events);
}

void Reactor::handle_signal(Entry& entry) {
  signalfd_siginfo info{};
  while (::read(entry.fd, &info, sizeof(info)) == static_cast<ssize_t>(sizeof(info))) {
    spdlog::info("received signal {}, shutting down", info.ssi_signo);
    if (signal_handler_) signal_handler_(static_cast<int>(info.ssi_signo));
    stopping_ = true;
  }
}

void Reactor::dispatch(Entry& entry, uint32_t events) {
  try {
    if (entry.is_signal) {
      handle_signal(entry);
    } else if (entry.timer_callback) {
      uint64_t expirations = 0;
      if (::read(entry.fd, &expirations, sizeof(expirations)) < 0) return;  // EAGAIN: nothing due
      entry.timer_callback();
    } else if (entry.fd_callback) {
      entry.fd_callback(events);
    }
  } catch (const std::exception& e) {
    spdlog::error("unhandled exception in reactor callback: {}", e.what());
  } catch (...) {
    spdlog::error("unhandled unknown exception in reactor callback");
  }
}

bool Reactor::run() {
  if (!epoll_fd_.valid()) return false;
  constexpr int kMaxEvents = 16;
  epoll_event events[kMaxEvents];
  while (!stopping_) {
    const int ready_count = ::epoll_wait(epoll_fd_.get(), events, kMaxEvents, -1);
    if (ready_count < 0) {
      if (errno == EINTR) continue;
      spdlog::error("epoll_wait failed: {}", std::strerror(errno));
      return false;
    }
    for (int index = 0; index < ready_count && !stopping_; ++index) {
      dispatch(*static_cast<Entry*>(events[index].data.ptr), events[index].events);
    }
  }
  return true;
}

}  // namespace syssage
