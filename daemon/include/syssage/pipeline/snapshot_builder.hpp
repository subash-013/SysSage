#pragma once

#include <cstddef>
#include <cstdint>
#include <optional>
#include <string>
#include <vector>

#include "syssage/types.hpp"
#include "syssage/util/ring_buffer.hpp"

namespace syssage {

// Keeps the latest value of every metric plus the last log lines, and renders the
// `context_json` snapshot attached to trigger events (spec 8.3).
class SnapshotBuilder {
 public:
  static constexpr std::size_t kMaxLogLines = 30;
  static constexpr std::size_t kMaxLogLineChars = 200;
  static constexpr std::size_t kMaxJsonBytes = 8192;

  SnapshotBuilder() : recent_logs_(kMaxLogLines) {}

  void on_sample(const MetricSample& sample);
  // Remembers "HH:MM:SS <unit|source>: message" for the recent_logs list.
  void push_log(const Event& event);
  [[nodiscard]] std::string build(int64_t now_ms) const;

 private:
  [[nodiscard]] std::string render(int64_t now_ms, std::size_t log_lines,
                                   std::size_t top_items) const;

  std::optional<ProcessSample> procs_;
  std::optional<PsiSample> psi_;
  std::optional<MemSample> mem_;
  std::optional<LoadSample> load_;
  std::optional<DiskIoSample> disk_io_;
  std::optional<DiskUsageSample> disk_usage_;
  std::optional<NetSample> net_;
  std::vector<std::string> failed_units_;
  std::optional<int64_t> diagnostic_ts_;
  std::vector<std::string> diagnostic_categories_;
  RingBuffer<std::string> recent_logs_;
};

}  // namespace syssage
