#pragma once

#include <chrono>
#include <optional>
#include <string>

#include "syssage/collectors/collector.hpp"
#include "syssage/util/proc_parser.hpp"

namespace syssage {

// /proc/stat + /proc/meminfo + /proc/loadavg every sample interval (spec 7.1).
class CpuMemCollector final : public ICollector {
 public:
  explicit CpuMemCollector(std::chrono::milliseconds interval) : interval_(interval) {}

  [[nodiscard]] std::string_view name() const override { return "cpu_mem"; }
  [[nodiscard]] std::chrono::milliseconds interval() const override { return interval_; }
  void collect(CollectorContext& ctx) override;

 private:
  std::chrono::milliseconds interval_;
  std::optional<proc::CpuTimes> prev_cpu_;  // first sample only primes the counters
  std::string buffer_;
  bool error_reported_ = false;
};

}  // namespace syssage
