#pragma once

#include <cstddef>
#include <cstdint>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

namespace syssage {

struct DatabaseConfig {
  std::string events_db_path = "/var/lib/syssage/events.db";
};

struct LoggingConfig {
  std::string level = "INFO";  // DEBUG, INFO, WARN, ERROR or FATAL
  std::string directory = "logs";
  std::uintmax_t max_file_size_bytes = 10ULL * 1024 * 1024;
  int max_backup_files = 5;
};

struct DaemonConfig {
  std::string proc_root = "/proc";
  std::string sys_root = "/sys";
  std::size_t queue_capacity = 10000;
  int heartbeat_interval_s = 300;
};

struct IntervalsConfig {
  int sample_s = 5;
  int processes_s = 10;
  int disk_usage_s = 60;
  int failed_units_s = 30;
  int diagnostics_s = 60;
};

struct RetentionConfig {
  int events_days = 14;
  int metrics_days = 30;
};

struct TriggersConfig {
  int cooldown_s = 300;
  double cpu_high_pct = 90;
  int cpu_high_samples = 6;
  double mem_avail_low_pct = 10;
  int mem_low_samples = 3;
  double psi_cpu_some = 40;
  double psi_mem_some = 20;
  double psi_io_some = 40;
  int psi_samples = 3;
  double disk_used_pct = 90;
  int disk_cooldown_s = 3600;
};

struct NetworkConfig {
  std::vector<std::string> exclude_prefixes = {"lo", "veth", "docker", "br-", "virbr"};
};

struct DiskConfig {
  bool include_dm = false;
};

struct JournalConfig {
  int dedup_window_s = 10;
  int rate_limit_per_unit_per_min = 50;
  std::vector<std::string> security_identifiers = {"sshd", "sudo", "su", "login"};
};

struct Config {
  DatabaseConfig database;
  LoggingConfig logging;
  DaemonConfig daemon;
  IntervalsConfig intervals;
  RetentionConfig retention;
  TriggersConfig triggers;
  NetworkConfig network;
  DiskConfig disk;
  JournalConfig journal;
};

// Parses TOML text. Missing keys keep their defaults; wrong types / out-of-range values are errors.
// Relative paths are resolved against `base_directory` (the directory of the config file).
// On failure returns nullopt and fills `error`.
[[nodiscard]] std::optional<Config> parse_config(std::string_view toml_text, std::string& error,
                                                 const std::string& base_directory = "");
[[nodiscard]] std::optional<Config> load_config(const std::string& path, std::string& error);

}  // namespace syssage
