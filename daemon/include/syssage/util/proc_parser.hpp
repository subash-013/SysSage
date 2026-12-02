#pragma once

#include <cstdint>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

// Pure parsers/delta helpers for /proc and /sys text files. No I/O, no global state.
namespace syssage::proc {

struct CpuTimes {
  uint64_t idle_all = 0;  // idle + iowait
  uint64_t total = 0;     // user + nice + system + idle + iowait + irq + softirq + steal
};

struct MemInfo {
  uint64_t total_kb = 0;
  uint64_t available_kb = 0;
  uint64_t swap_total_kb = 0;
  uint64_t swap_free_kb = 0;
};

struct LoadAvg {
  double l1 = 0;
  double l5 = 0;
  double l15 = 0;
};

struct PsiValues {
  std::optional<double> some_avg10;
  std::optional<double> full_avg10;
};

struct DiskStat {
  std::string name;
  uint64_t sectors_read = 0;
  uint64_t sectors_written = 0;
  uint64_t io_ticks_ms = 0;
};

struct NetDevStat {
  std::string name;
  uint64_t rx_bytes = 0;
  uint64_t rx_errs = 0;
  uint64_t rx_drop = 0;
  uint64_t tx_bytes = 0;
  uint64_t tx_errs = 0;
  uint64_t tx_drop = 0;
};

struct PidStat {
  int64_t pid = 0;
  std::string comm;
  char state = '?';
  uint64_t utime = 0;  // clock ticks
  uint64_t stime = 0;
  uint64_t starttime = 0;
  int64_t num_threads = 0;
  int64_t rss_pages = 0;
  uint64_t minor_faults = 0;
  uint64_t major_faults = 0;
};

struct MountEntry {
  std::string device;
  std::string mount_point;
  std::string fs_type;
};

[[nodiscard]] std::optional<uint64_t> parse_u64(std::string_view text);
[[nodiscard]] std::optional<double> parse_double(std::string_view text);

// First line `cpu ...` of /proc/stat.
[[nodiscard]] std::optional<CpuTimes> parse_cpu_stat(std::string_view content);
[[nodiscard]] std::optional<MemInfo> parse_meminfo(std::string_view content);
[[nodiscard]] std::optional<LoadAvg> parse_loadavg(std::string_view content);
// One /proc/pressure/<resource> file.
[[nodiscard]] std::optional<PsiValues> parse_psi(std::string_view content);
[[nodiscard]] std::vector<DiskStat> parse_diskstats(std::string_view content);
[[nodiscard]] std::vector<NetDevStat> parse_net_dev(std::string_view content);
// Robust against `comm` containing spaces and parentheses (uses the last ')').
[[nodiscard]] std::optional<PidStat> parse_pid_stat(std::string_view content);
[[nodiscard]] std::vector<MountEntry> parse_mounts(std::string_view content);
[[nodiscard]] std::optional<std::string> parse_os_release_pretty_name(std::string_view content);
// First number of /proc/uptime (seconds).
[[nodiscard]] std::optional<double> parse_uptime(std::string_view content);
// Number of `processor` lines in /proc/cpuinfo.
[[nodiscard]] int count_cpuinfo_processors(std::string_view content);

// ---- delta math --------------------------------------------------------------------------------

// 100 * (1 - Δidle/Δtotal), clamped to [0, 100]. nullopt when there was no progress or a reset.
[[nodiscard]] std::optional<double> cpu_percent(const CpuTimes& prev, const CpuTimes& cur);
// cur - prev, or nullopt on counter reset / wrap.
[[nodiscard]] std::optional<uint64_t> counter_delta(uint64_t prev, uint64_t cur);
// KiB/s from a byte delta over `dt_ms` milliseconds.
[[nodiscard]] double kbps_from_bytes(uint64_t delta_bytes, int64_t dt_ms);
// Δio_ticks_ms / Δt * 100, capped at 100.
[[nodiscard]] double util_pct_from_ticks(uint64_t delta_ticks_ms, int64_t dt_ms);

}  // namespace syssage::proc
