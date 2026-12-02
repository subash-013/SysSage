#include "syssage/util/fd.hpp"

#include <fcntl.h>
#include <unistd.h>

#include <cerrno>

namespace syssage {

void UniqueFd::reset(int fd) {
  if (fd_ >= 0) ::close(fd_);
  fd_ = fd;
}

bool read_file_into(const std::string& path, std::string& out, std::size_t max_bytes) {
  out.clear();
  UniqueFd fd(::open(path.c_str(), O_RDONLY | O_CLOEXEC));
  if (!fd.valid()) return false;
  char buf[4096];
  while (true) {
    const ssize_t n = ::read(fd.get(), buf, sizeof(buf));
    if (n < 0) {
      if (errno == EINTR) continue;
      out.clear();
      return false;
    }
    if (n == 0) break;
    out.append(buf, static_cast<std::size_t>(n));
    if (out.size() > max_bytes) {
      out.clear();
      return false;
    }
  }
  return true;
}

std::optional<std::string> read_file(const std::string& path, std::size_t max_bytes) {
  std::string out;
  if (!read_file_into(path, out, max_bytes)) return std::nullopt;
  return out;
}

}  // namespace syssage
