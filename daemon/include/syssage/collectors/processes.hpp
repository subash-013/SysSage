#pragma once

#include <chrono>
#include <cstdint>
#include <optional>
#include <string>
#include <unordered_map>

#include "syssage/collectors/collector.hpp"

namespace syssage {

// Top processes by CPU and RSS from /proc/<pid>/stat (spec 7.5). Stores only `comm`.
class ProcessesCollector final : public ICollector {
 public:
  static constexpr std::size_t kTopN = 5;

  ProcessesCollector(std::chrono::milliseconds interval, int64_t clock_ticks_per_sec,
                     int64_t page_size_bytes)
      : interval_(interval), clk_tck_(clock_ticks_per_sec), page_size_(page_size_bytes) {}

  [[nodiscard]] std::string_view name() const override { return "processes"; }
  [[nodiscard]] std::chrono::milliseconds interval() const override { return interval_; }
  void collect(CollectorContext& ctx) override;

 private:
  struct Prev {
    uint64_t starttime = 0;
    uint64_t ticks = 0;
  };

  std::chrono::milliseconds interval_;
  int64_t clk_tck_;
  int64_t page_size_;
  // Keyed by pid; the stored starttime guards against PID reuse.
  std::unordered_map<int64_t, Prev> prev_;
  std::optional<int64_t> prev_mono_ms_;
  std::string buffer_;
  bool error_reported_ = false;
};

}  // namespace syssage
