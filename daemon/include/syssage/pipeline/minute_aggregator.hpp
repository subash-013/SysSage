#pragma once

#include <cstdint>
#include <optional>
#include <string>

#include "syssage/types.hpp"

namespace syssage {

// Accumulates 5 s samples and produces one metrics_1m row per wall-clock minute.
class MinuteAggregator {
 public:
  // Feeds one sample. If the sample belongs to a later minute than the one being accumulated,
  // the finished minute is returned.
  [[nodiscard]] std::optional<MetricsRow> on_sample(const MetricSample& sample);
  // Returns the row for the minute in progress (partial minute at shutdown), if any.
  [[nodiscard]] std::optional<MetricsRow> flush();
  // Finishes the current minute if `now_ms` is already past it (no sample needed).
  [[nodiscard]] std::optional<MetricsRow> flush_if_elapsed(int64_t now_ms);

 private:
  struct Stat {
    double sum = 0;
    double max = 0;
    double min = 0;
    int64_t count = 0;
    void add(double value);
    [[nodiscard]] std::optional<double> avg() const;
    [[nodiscard]] std::optional<double> maximum() const;
    [[nodiscard]] std::optional<double> minimum() const;
  };

  void reset(int64_t minute_s);
  void accumulate(const MetricSample& sample);
  [[nodiscard]] MetricsRow build_row() const;

  std::optional<int64_t> minute_s_;
  int64_t samples_ = 0;
  bool dirty_ = false;  // any data accumulated for the current minute
  Stat cpu_, load1_, mem_used_, mem_avail_, swap_used_;
  Stat psi_cpu_some_, psi_mem_some_, psi_mem_full_, psi_io_some_, psi_io_full_;
  Stat disk_read_, disk_write_, disk_util_;
  Stat net_rx_, net_tx_;
  int64_t net_errdrop_ = 0;
  bool have_net_ = false;
  // Disk usage is sampled every 60 s, so the latest value is carried across minutes.
  std::optional<double> disk_used_pct_;
  std::optional<ProcessSample> peak_procs_;
  std::optional<ProcessSample> latest_procs_;
};

}  // namespace syssage
