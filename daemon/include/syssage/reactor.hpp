#pragma once

#include <sys/epoll.h>

#include <chrono>
#include <csignal>
#include <cstdint>
#include <functional>
#include <memory>
#include <vector>

#include "syssage/util/fd.hpp"

namespace syssage {

// Single-threaded epoll loop: timerfd timers, arbitrary fds, and signalfd (SIGINT/SIGTERM).
class Reactor {
 public:
  using Callback = std::function<void()>;
  using FdCallback = std::function<void(uint32_t events)>;

  Reactor();
  ~Reactor();
  Reactor(const Reactor&) = delete;
  Reactor& operator=(const Reactor&) = delete;

  // Periodic timer on the monotonic clock. With `fire_immediately` the first tick is ~now.
  [[nodiscard]] bool add_timer(std::chrono::milliseconds interval, Callback callback,
                               bool fire_immediately = false);
  // Watches `fd` (not owned) for `events` (EPOLLIN...).
  [[nodiscard]] bool add_fd(int fd, uint32_t events, FdCallback callback);

  // Called (on the reactor thread) when SIGINT/SIGTERM is received; the loop is stopped after it.
  void set_signal_handler(std::function<void(int signo)> handler) {
    signal_handler_ = std::move(handler);
  }

  // Runs until stop() or a termination signal. Returns false on an unrecoverable epoll error.
  bool run();
  // May be called from callbacks only (reactor thread).
  void stop() { stopping_ = true; }

 private:
  struct Entry {
    UniqueFd timer_fd;  // valid for timers only
    int fd = -1;
    FdCallback fd_callback;
    Callback timer_callback;
    bool is_signal = false;
  };

  [[nodiscard]] bool register_entry(std::unique_ptr<Entry> entry, uint32_t events);
  void dispatch(Entry& entry, uint32_t events);
  void handle_signal(Entry& entry);

  UniqueFd epoll_fd_;
  std::vector<std::unique_ptr<Entry>> entries_;
  std::function<void(int)> signal_handler_;
  bool stopping_ = false;
  bool signals_blocked_ = false;
  sigset_t old_mask_{};
};

}  // namespace syssage
