#include "syssage/config.hpp"

#include <array>
#include <cctype>
#include <cmath>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <map>
#include <set>
#include <sstream>
#include <utility>

#define TOML_EXCEPTIONS 0
#include <toml++/toml.hpp>

namespace syssage {
namespace {

class Reader {
 public:
  explicit Reader(const toml::table& root) : root_(root) {}

  void read_string(std::string_view section, std::string_view key, std::string& out) {
    const auto node = lookup(section, key);
    if (!node) return;
    if (const auto value = node.value<std::string>()) {
      out = *value;
    } else {
      type_error(section, key, "a string");
    }
  }

  void read_int(std::string_view section, std::string_view key, int& out, int min_value,
                int max_value = 1'000'000'000) {
    const auto node = lookup(section, key);
    if (!node) return;
    const auto value = node.is_integer() ? node.value<int64_t>() : std::nullopt;
    if (!value) {
      type_error(section, key, "an integer");
    } else if (*value < min_value || *value > max_value) {
      range_error(section, key, min_value, max_value);
    } else {
      out = static_cast<int>(*value);
    }
  }

  void read_size(std::string_view section, std::string_view key, std::size_t& out,
                 int64_t min_value) {
    const auto node = lookup(section, key);
    if (!node) return;
    const auto value = node.is_integer() ? node.value<int64_t>() : std::nullopt;
    if (!value) {
      type_error(section, key, "an integer");
    } else if (*value < min_value) {
      range_error(section, key, min_value, INT32_MAX);
    } else {
      out = static_cast<std::size_t>(*value);
    }
  }

  void read_percent(std::string_view section, std::string_view key, double& out) {
    const auto node = lookup(section, key);
    if (!node) return;
    const auto value =
        (node.is_integer() || node.is_floating_point()) ? node.value<double>() : std::nullopt;
    if (!value) {
      type_error(section, key, "a number");
    } else if (!std::isfinite(*value) || *value < 0.0 || *value > 100.0) {
      range_error(section, key, 0, 100);
    } else {
      out = *value;
    }
  }

  void read_bool(std::string_view section, std::string_view key, bool& out) {
    const auto node = lookup(section, key);
    if (!node) return;
    if (const auto value = node.is_boolean() ? node.value<bool>() : std::nullopt) {
      out = *value;
    } else {
      type_error(section, key, "a boolean");
    }
  }

  void read_strings(std::string_view section, std::string_view key, std::vector<std::string>& out) {
    const auto node = lookup(section, key);
    if (!node) return;
    const toml::array* array = node.as_array();
    if (array == nullptr) {
      type_error(section, key, "an array of strings");
      return;
    }
    std::vector<std::string> values;
    for (const auto& element : *array) {
      const auto value = element.value<std::string>();
      if (!value) {
        type_error(section, key, "an array of strings");
        return;
      }
      values.push_back(*value);
    }
    out = std::move(values);
  }

  [[nodiscard]] std::string error() const {
    std::string joined;
    for (const auto& message : errors_) {
      if (!joined.empty()) joined += "; ";
      joined += message;
    }
    return joined;
  }
  [[nodiscard]] bool ok() const { return errors_.empty(); }

  void check_tables() {
    for (const auto& [section, fields] : fields_) {
      const auto node = root_[section];
      if (!node) continue;
      const auto* table = node.as_table();
      if (table == nullptr) {
        errors_.push_back("[" + section + "] must be a table");
        continue;
      }
      if (section == "database") continue;  // Other database keys belong to the backend.
      for (const auto& [key, value] : *table) {
        (void)value;
        if (fields.count(std::string(key.str())) == 0) {
          errors_.push_back("[" + section + "] has an unknown key '" + std::string(key.str()) +
                            "'");
        }
      }
    }
  }

 private:
  toml::node_view<const toml::node> lookup(std::string_view section, std::string_view key) {
    fields_[std::string(section)].insert(std::string(key));
    return root_[section][key];
  }
  void type_error(std::string_view section, std::string_view key, std::string_view expected) {
    errors_.push_back("[" + std::string(section) + "] " + std::string(key) + " must be " +
                      std::string(expected));
  }
  void range_error(std::string_view section, std::string_view key, int64_t lo, int64_t hi) {
    std::ostringstream out;
    out << "[" << section << "] " << key << " must be in [" << lo << ", " << hi << "]";
    errors_.push_back(out.str());
  }

  const toml::table& root_;
  std::map<std::string, std::set<std::string>> fields_;
  std::vector<std::string> errors_;
};

bool valid_log_level(const std::string& level) {
  static constexpr std::array<std::string_view, 5> kLevels = {"DEBUG", "INFO", "WARN", "ERROR",
                                                              "FATAL"};
  for (const auto candidate : kLevels) {
    if (candidate == level) return true;
  }
  return false;
}

std::string to_upper(std::string text) {
  for (char& character : text) {
    character = static_cast<char>(std::toupper(static_cast<unsigned char>(character)));
  }
  return text;
}

// "10MB" -> bytes. Accepts KB, MB and GB (case-insensitive); anything else is rejected.
std::optional<std::uintmax_t> parse_size(const std::string& text) {
  std::size_t digits_end = 0;
  while (digits_end < text.size() && std::isdigit(static_cast<unsigned char>(text[digits_end]))) {
    ++digits_end;
  }
  if (digits_end == 0 || digits_end > 9) return std::nullopt;
  const std::uintmax_t amount = std::stoull(text.substr(0, digits_end));
  std::string unit = to_upper(text.substr(digits_end));
  while (!unit.empty() && unit.front() == ' ') unit.erase(unit.begin());
  if (unit == "KB") return amount * 1024ULL;
  if (unit == "MB") return amount * 1024ULL * 1024ULL;
  if (unit == "GB") return amount * 1024ULL * 1024ULL * 1024ULL;
  return std::nullopt;
}

std::string resolve_path(const std::string& configured, const std::string& base_directory) {
  const std::filesystem::path path(configured);
  if (path.is_absolute() || base_directory.empty()) return configured;
  return (std::filesystem::path(base_directory) / path).lexically_normal().string();
}

}  // namespace

std::optional<Config> parse_config(std::string_view toml_text, std::string& error,
                                   const std::string& base_directory) {
  toml::parse_result parsed = toml::parse(toml_text);
  if (!parsed) {
    std::ostringstream out;
    out << parsed.error().description() << " (line " << parsed.error().source().begin.line
        << ", column " << parsed.error().source().begin.column << ")";
    error = out.str();
    return std::nullopt;
  }

  Config cfg;
  Reader r(parsed.table());

  r.read_string("database", "events_db_path", cfg.database.events_db_path);

  r.read_string("logging", "level", cfg.logging.level);
  r.read_string("logging", "directory", cfg.logging.directory);
  std::string max_file_size = "10MB";
  r.read_string("logging", "max_file_size", max_file_size);
  r.read_int("logging", "max_backup_files", cfg.logging.max_backup_files, 1, 1000);

  r.read_string("daemon", "proc_root", cfg.daemon.proc_root);
  r.read_string("daemon", "sys_root", cfg.daemon.sys_root);
  r.read_size("daemon", "queue_capacity", cfg.daemon.queue_capacity, 100);
  r.read_int("daemon", "heartbeat_interval_s", cfg.daemon.heartbeat_interval_s, 1);

  r.read_int("intervals_s", "sample", cfg.intervals.sample_s, 1);
  r.read_int("intervals_s", "processes", cfg.intervals.processes_s, 1);
  r.read_int("intervals_s", "disk_usage", cfg.intervals.disk_usage_s, 1);
  r.read_int("intervals_s", "failed_units", cfg.intervals.failed_units_s, 1);
  r.read_int("intervals_s", "diagnostics", cfg.intervals.diagnostics_s, 10);

  r.read_int("retention_days", "events", cfg.retention.events_days, 1);
  r.read_int("retention_days", "metrics", cfg.retention.metrics_days, 1);

  r.read_int("triggers", "cooldown_s", cfg.triggers.cooldown_s, 0);
  r.read_percent("triggers", "cpu_high_pct", cfg.triggers.cpu_high_pct);
  r.read_int("triggers", "cpu_high_samples", cfg.triggers.cpu_high_samples, 1);
  r.read_percent("triggers", "mem_avail_low_pct", cfg.triggers.mem_avail_low_pct);
  r.read_int("triggers", "mem_low_samples", cfg.triggers.mem_low_samples, 1);
  r.read_percent("triggers", "psi_cpu_some", cfg.triggers.psi_cpu_some);
  r.read_percent("triggers", "psi_mem_some", cfg.triggers.psi_mem_some);
  r.read_percent("triggers", "psi_io_some", cfg.triggers.psi_io_some);
  r.read_int("triggers", "psi_samples", cfg.triggers.psi_samples, 1);
  r.read_percent("triggers", "disk_used_pct", cfg.triggers.disk_used_pct);
  r.read_int("triggers", "disk_cooldown_s", cfg.triggers.disk_cooldown_s, 0);

  r.read_strings("network", "exclude_prefixes", cfg.network.exclude_prefixes);
  r.read_bool("disk", "include_dm", cfg.disk.include_dm);

  r.read_int("journal", "dedup_window_s", cfg.journal.dedup_window_s, 0);
  r.read_int("journal", "rate_limit_per_unit_per_min", cfg.journal.rate_limit_per_unit_per_min, 1);
  r.read_strings("journal", "security_identifiers", cfg.journal.security_identifiers);

  r.check_tables();
  cfg.logging.level = to_upper(cfg.logging.level);
  if (!valid_log_level(cfg.logging.level)) {
    error = "[logging] level must be one of DEBUG, INFO, WARN, ERROR, FATAL";
    return std::nullopt;
  }
  if (cfg.database.events_db_path.empty()) {
    error = "[database] events_db_path must not be empty";
    return std::nullopt;
  }
  if (cfg.logging.directory.empty()) {
    error = "[logging] directory must not be empty";
    return std::nullopt;
  }
  const auto size = parse_size(max_file_size);
  if (!size || *size == 0) {
    error = "[logging] max_file_size must be a number with KB, MB or GB, e.g. 10MB";
    return std::nullopt;
  }
  cfg.logging.max_file_size_bytes = *size;
  if (!r.ok()) {
    error = r.error();
    return std::nullopt;
  }
  cfg.database.events_db_path = resolve_path(cfg.database.events_db_path, base_directory);
  cfg.logging.directory = resolve_path(cfg.logging.directory, base_directory);
  return cfg;
}

std::optional<Config> load_config(const std::string& path, std::string& error) {
  std::ifstream file(path);
  if (!file) {
    error = "cannot open config file: " + path;
    return std::nullopt;
  }
  std::ostringstream content;
  content << file.rdbuf();
  auto cfg =
      parse_config(content.str(), error, std::filesystem::absolute(path).parent_path().string());
  if (!cfg) error = path + ": " + error;
  return cfg;
}

}  // namespace syssage
