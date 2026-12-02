#pragma once

#include <cstdint>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

namespace syssage {

enum class Topic { kCpu, kMemory, kDisk, kNetwork, kServices, kKernel, kProcess, kSecurity };
enum class Severity { kInfo, kWarning, kError, kCritical };

[[nodiscard]] std::string_view to_string(Topic topic);
[[nodiscard]] std::string_view to_string(Severity severity);
[[nodiscard]] std::optional<Topic> topic_from_string(std::string_view text);
[[nodiscard]] std::optional<Severity> severity_from_string(std::string_view text);
// journald PRIORITY: 0-2 critical, 3 error, 4 warning, 5+ info.
[[nodiscard]] Severity severity_from_priority(int priority);

namespace source {
inline constexpr std::string_view kJournald = "journald";
inline constexpr std::string_view kSystemd = "systemd";
inline constexpr std::string_view kTrigger = "trigger";
inline constexpr std::string_view kCollector = "collector";
inline constexpr std::string_view kDaemon = "daemon";
}  // namespace source

namespace event_type {
inline constexpr std::string_view kLog = "log";
inline constexpr std::string_view kOomKill = "oom_kill";
inline constexpr std::string_view kDiskIoError = "disk_io_error";
inline constexpr std::string_view kSegfault = "segfault";
inline constexpr std::string_view kNetworkLinkChange = "network_link_change";
inline constexpr std::string_view kKernelError = "kernel_error";
inline constexpr std::string_view kServiceFailed = "service_failed";
inline constexpr std::string_view kAuthFailure = "auth_failure";
inline constexpr std::string_view kAuthSuccess = "auth_success";
inline constexpr std::string_view kSudoUsed = "sudo_used";
inline constexpr std::string_view kCpuHigh = "cpu_high";
inline constexpr std::string_view kMemoryLow = "memory_low";
inline constexpr std::string_view kPressureHigh = "pressure_high";
inline constexpr std::string_view kDiskSpaceHigh = "disk_space_high";
inline constexpr std::string_view kLogRateLimited = "log_rate_limited";
inline constexpr std::string_view kCollectorError = "collector_error";
inline constexpr std::string_view kDaemonStarted = "daemon_started";
inline constexpr std::string_view kDaemonStopped = "daemon_stopped";
}  // namespace event_type

// One row of the `events` table. `ts` is epoch milliseconds (UTC).
struct Event {
  int64_t ts = 0;
  Topic topic = Topic::kServices;
  Severity severity = Severity::kInfo;
  std::string source;
  std::string type;
  std::optional<std::string> unit;
  std::optional<int64_t> pid;
  std::optional<std::string> process_name;
  std::string message;
  int64_t count = 1;
  std::optional<std::string> fields_json;
  std::optional<std::string> context_json;
};

// ---- metric samples (one per collector tick; each collector fills only its own parts) ---------

struct MemSample {
  double total_mb = 0;
  double avail_mb = 0;
  double used_pct = 0;
  double swap_used_mb = 0;
};

struct LoadSample {
  double l1 = 0;
  double l5 = 0;
  double l15 = 0;
};

// PSI avg10 values; nullopt when the kernel does not expose pressure files.
struct PsiSample {
  std::optional<double> cpu_some;
  std::optional<double> mem_some;
  std::optional<double> mem_full;
  std::optional<double> io_some;
  std::optional<double> io_full;
};

struct DiskIoSample {
  double read_kbps = 0;
  double write_kbps = 0;
  double util_pct = 0;
};

struct MountUsage {
  std::string mount;
  double used_pct = 0;
};

struct DiskUsageSample {
  std::vector<MountUsage> mounts;
  double max_used_pct = 0;
  std::string fullest_mount;
};

struct NetSample {
  double rx_kbps = 0;
  double tx_kbps = 0;
  int64_t errdrop = 0;
};

struct ProcInfo {
  int64_t pid = 0;
  std::string name;
  double cpu_pct = 0;
  double rss_mb = 0;
  int64_t threads = 0;
  char state = '?';
};

struct ProcessSample {
  std::vector<ProcInfo> top_cpu;
  std::vector<ProcInfo> top_mem;
  double total_cpu_pct = 0;
};

struct DiagnosticRow {
  int64_t ts = 0;  // epoch milliseconds, actual observation time
  std::string category;
  Topic topic = Topic::kKernel;
  std::string entity;
  std::string status;       // ok, warming_up, partial, unavailable
  int64_t interval_ms = 0;  // measured counter interval; zero for first observation
  std::string values_json = "{}";
};

struct MetricSample {
  int64_t ts_ms = 0;
  std::optional<double> cpu_pct;
  std::optional<MemSample> mem;
  std::optional<LoadSample> load;
  std::optional<PsiSample> psi;
  std::optional<DiskIoSample> disk_io;
  std::optional<DiskUsageSample> disk_usage;
  std::optional<NetSample> net;
  std::optional<ProcessSample> procs;
  std::optional<std::vector<std::string>> failed_units;
  std::vector<DiagnosticRow> diagnostics;
};

// One row of `metrics_1m`. `ts_minute` is epoch seconds floored to the minute.
struct MetricsRow {
  int64_t ts_minute = 0;
  int64_t samples = 0;
  std::optional<double> cpu_pct_avg, cpu_pct_max;
  std::optional<double> load1_avg, load1_max;
  std::optional<double> mem_used_pct_avg, mem_used_pct_max;
  std::optional<double> mem_avail_mb_min, swap_used_mb_max;
  std::optional<double> psi_cpu_some_max;
  std::optional<double> psi_mem_some_max, psi_mem_full_max;
  std::optional<double> psi_io_some_max, psi_io_full_max;
  std::optional<double> disk_read_kbps_avg, disk_read_kbps_max;
  std::optional<double> disk_write_kbps_avg, disk_write_kbps_max;
  std::optional<double> disk_util_pct_max;
  std::optional<double> disk_used_pct_max;
  std::optional<double> net_rx_kbps_avg, net_rx_kbps_max;
  std::optional<double> net_tx_kbps_avg, net_tx_kbps_max;
  std::optional<int64_t> net_errdrop_total;
  std::optional<std::string> top_cpu_json;
  std::optional<std::string> top_mem_json;
};

}  // namespace syssage
