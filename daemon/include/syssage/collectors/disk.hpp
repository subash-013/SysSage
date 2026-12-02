#pragma once

#include <chrono>
#include <functional>
#include <optional>
#include <string>
#include <unordered_map>

#include "syssage/collectors/collector.hpp"
#include "syssage/util/proc_parser.hpp"

namespace syssage {

struct FsUsage {
  uint64_t blocks = 0;  // f_blocks
  uint64_t avail = 0;   // f_bavail
};
using StatvfsFn = std::function<std::optional<FsUsage>(const std::string& path)>;
[[nodiscard]] std::optional<FsUsage> real_statvfs(const std::string& path);

// Block-device throughput/utilisation every tick; filesystem usage every `usage_interval`
// (spec 7.3).
class DiskCollector final : public ICollector {
 public:
  DiskCollector(std::chrono::milliseconds interval, std::chrono::milliseconds usage_interval,
                bool include_dm, StatvfsFn statvfs = real_statvfs);

  [[nodiscard]] std::string_view name() const override { return "disk"; }
  [[nodiscard]] std::chrono::milliseconds interval() const override { return interval_; }
  void collect(CollectorContext& ctx) override;

  [[nodiscard]] static bool is_real_filesystem(const std::string& fs_type);

 private:
  struct Prev {
    uint64_t sectors_read = 0;
    uint64_t sectors_written = 0;
    uint64_t io_ticks_ms = 0;
  };

  [[nodiscard]] bool wanted_device(const CollectorContext& ctx, const std::string& name) const;
  [[nodiscard]] std::optional<DiskIoSample> collect_io(CollectorContext& ctx, bool& ok);
  [[nodiscard]] std::optional<DiskUsageSample> collect_usage(CollectorContext& ctx);

  std::chrono::milliseconds interval_;
  std::chrono::milliseconds usage_interval_;
  bool include_dm_;
  StatvfsFn statvfs_;
  std::unordered_map<std::string, Prev> prev_;
  std::optional<int64_t> prev_mono_ms_;
  std::optional<int64_t> last_usage_mono_ms_;
  std::string buffer_;
  bool error_reported_ = false;
};

}  // namespace syssage
