#include "syssage/collectors/disk.hpp"

#include <sys/statvfs.h>

#include <algorithm>
#include <array>
#include <filesystem>
#include <set>

#include "syssage/util/fd.hpp"
#include "syssage/util/json.hpp"

namespace syssage {

std::optional<FsUsage> real_statvfs(const std::string& path) {
  struct statvfs vfs {};
  if (::statvfs(path.c_str(), &vfs) != 0) return std::nullopt;
  return FsUsage{static_cast<uint64_t>(vfs.f_blocks), static_cast<uint64_t>(vfs.f_bavail)};
}

DiskCollector::DiskCollector(std::chrono::milliseconds interval,
                             std::chrono::milliseconds usage_interval, bool include_dm,
                             StatvfsFn statvfs)
    : interval_(interval),
      usage_interval_(usage_interval),
      include_dm_(include_dm),
      statvfs_(std::move(statvfs)) {}

bool DiskCollector::is_real_filesystem(const std::string& fs_type) {
  static constexpr std::array<const char*, 6> kReal = {"ext4", "xfs",  "btrfs",
                                                       "vfat", "f2fs", "zfs"};
  return std::any_of(kReal.begin(), kReal.end(),
                     [&](const char* candidate) { return fs_type == candidate; });
}

bool DiskCollector::wanted_device(const CollectorContext& ctx, const std::string& name) const {
  if (name.rfind("loop", 0) == 0 || name.rfind("ram", 0) == 0) return false;
  if (!include_dm_ && name.rfind("dm-", 0) == 0) return false;
  // Whole devices only: partitions are not listed under /sys/block.
  std::error_code ec;
  return std::filesystem::exists(ctx.sys_root + "/block/" + name, ec);
}

std::optional<DiskIoSample> DiskCollector::collect_io(CollectorContext& ctx, bool& ok) {
  ok = read_file_into(ctx.proc_root + "/diskstats", buffer_);
  if (!ok) return std::nullopt;
  const int64_t now_mono = ctx.clock.mono_ms();
  std::unordered_map<std::string, Prev> current;
  uint64_t delta_read_sectors = 0;
  uint64_t delta_written_sectors = 0;
  double util = 0;
  const int64_t dt_ms = prev_mono_ms_ ? now_mono - *prev_mono_ms_ : 0;

  for (const auto& dev : proc::parse_diskstats(buffer_)) {
    if (!wanted_device(ctx, dev.name)) continue;
    const Prev cur{dev.sectors_read, dev.sectors_written, dev.io_ticks_ms};
    current[dev.name] = cur;
    const auto it = prev_.find(dev.name);
    if (dt_ms <= 0 || it == prev_.end()) continue;
    const auto d_read = proc::counter_delta(it->second.sectors_read, cur.sectors_read);
    const auto d_written = proc::counter_delta(it->second.sectors_written, cur.sectors_written);
    const auto d_ticks = proc::counter_delta(it->second.io_ticks_ms, cur.io_ticks_ms);
    if (!d_read || !d_written || !d_ticks) continue;  // counter reset
    delta_read_sectors += *d_read;
    delta_written_sectors += *d_written;
    util = std::max(util, proc::util_pct_from_ticks(*d_ticks, dt_ms));
  }
  const bool primed = prev_mono_ms_.has_value();
  prev_ = std::move(current);
  prev_mono_ms_ = now_mono;
  if (!primed || dt_ms <= 0) return std::nullopt;

  constexpr uint64_t kSectorBytes = 512;
  DiskIoSample io;
  io.read_kbps = proc::kbps_from_bytes(delta_read_sectors * kSectorBytes, dt_ms);
  io.write_kbps = proc::kbps_from_bytes(delta_written_sectors * kSectorBytes, dt_ms);
  io.util_pct = util;
  return io;
}

std::optional<DiskUsageSample> DiskCollector::collect_usage(CollectorContext& ctx) {
  if (!read_file_into(ctx.proc_root + "/mounts", buffer_)) return std::nullopt;
  DiskUsageSample usage;
  std::set<std::string> seen;
  for (const auto& mount : proc::parse_mounts(buffer_)) {
    if (!is_real_filesystem(mount.fs_type) || !seen.insert(mount.mount_point).second) continue;
    const auto fs = statvfs_(mount.mount_point);
    if (!fs || fs->blocks == 0) continue;
    const double used_pct =
        100.0 * (1.0 - static_cast<double>(fs->avail) / static_cast<double>(fs->blocks));
    usage.mounts.push_back(MountUsage{sanitize_text(mount.mount_point), used_pct});
    if (usage.mounts.size() == 1 || used_pct > usage.max_used_pct) {
      usage.max_used_pct = used_pct;
      usage.fullest_mount = sanitize_text(mount.mount_point);
    }
  }
  return usage;
}

void DiskCollector::collect(CollectorContext& ctx) {
  MetricSample sample;
  sample.ts_ms = ctx.clock.wall_ms();
  bool io_ok = true;
  sample.disk_io = collect_io(ctx, io_ok);

  const int64_t now_mono = ctx.clock.mono_ms();
  bool usage_ok = true;
  if (!last_usage_mono_ms_ || now_mono - *last_usage_mono_ms_ >= usage_interval_.count()) {
    last_usage_mono_ms_ = now_mono;
    sample.disk_usage = collect_usage(ctx);
    usage_ok = sample.disk_usage.has_value();
  }

  if (!io_ok || !usage_ok) {
    if (!error_reported_) {
      emit_collector_error(ctx, name(),
                           io_ok ? "cannot read /proc/mounts" : "cannot read /proc/diskstats");
    }
    error_reported_ = true;
  } else {
    error_reported_ = false;
  }
  if (sample.disk_io || sample.disk_usage) ctx.sink.on_sample(std::move(sample));
}

}  // namespace syssage
