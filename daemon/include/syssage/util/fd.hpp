#pragma once

#include <cstddef>
#include <optional>
#include <string>

namespace syssage {

// Owning file descriptor (closes on destruction). Move-only.
class UniqueFd {
 public:
  UniqueFd() = default;
  explicit UniqueFd(int fd) : fd_(fd) {}
  ~UniqueFd() { reset(); }
  UniqueFd(const UniqueFd&) = delete;
  UniqueFd& operator=(const UniqueFd&) = delete;
  UniqueFd(UniqueFd&& other) noexcept : fd_(other.release()) {}
  UniqueFd& operator=(UniqueFd&& other) noexcept {
    if (this != &other) reset(other.release());
    return *this;
  }

  [[nodiscard]] int get() const { return fd_; }
  [[nodiscard]] bool valid() const { return fd_ >= 0; }
  int release() {
    const int fd = fd_;
    fd_ = -1;
    return fd;
  }
  void reset(int fd = -1);

 private:
  int fd_ = -1;
};

inline constexpr std::size_t kMaxReadBytes = 8U * 1024U * 1024U;

// Reads a whole (proc)file into `out` (replacing its content). Returns false on any error.
[[nodiscard]] bool read_file_into(const std::string& path, std::string& out,
                                  std::size_t max_bytes = kMaxReadBytes);
[[nodiscard]] std::optional<std::string> read_file(const std::string& path,
                                                   std::size_t max_bytes = kMaxReadBytes);

}  // namespace syssage
