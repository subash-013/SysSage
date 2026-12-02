#include "syssage/pipeline/minute_aggregator.hpp"

#include <algorithm>

#include "syssage/util/json.hpp"
#include "syssage/util/time.hpp"

namespace syssage {

void MinuteAggregator::Stat::add(double value) {
  if (count == 0) {
    max = value;
    min = value;
  } else {
    max = std::max(max, value);
    min = std::min(min, value);
  }
  sum += value;
  ++count;
}

std::optional<double> MinuteAggregator::Stat::avg() const {
  if (count == 0) return std::nullopt;
  return sum / static_cast<double>(count);
}
std::optional<double> MinuteAggregator::Stat::maximum() const {
  if (count == 0) return std::nullopt;
  return max;
}
std::optional<double> MinuteAggregator::Stat::minimum() const {
  if (count == 0) return std::nullopt;
  return min;
}

void MinuteAggregator::reset(int64_t minute_s) {
  const std::optional<double> carried_disk_used = disk_used_pct_;
  *this = MinuteAggregator();
  minute_s_ = minute_s;
  disk_used_pct_ = carried_disk_used;
}

void MinuteAggregator::accumulate(const MetricSample& sample) {
  if (sample.cpu_pct || sample.mem || sample.load || sample.psi || sample.disk_io ||
      sample.disk_usage || sample.net || sample.procs) {
    dirty_ = true;
  }
  if (sample.mem || sample.cpu_pct || sample.load) ++samples_;
  if (sample.cpu_pct) cpu_.add(*sample.cpu_pct);
  if (sample.load) load1_.add(sample.load->l1);
  if (sample.mem) {
    mem_used_.add(sample.mem->used_pct);
    mem_avail_.add(sample.mem->avail_mb);
    swap_used_.add(sample.mem->swap_used_mb);
  }
  if (sample.psi) {
    const auto add = [](Stat& stat, const std::optional<double>& value) {
      if (value) stat.add(*value);
    };
    add(psi_cpu_some_, sample.psi->cpu_some);
    add(psi_mem_some_, sample.psi->mem_some);
    add(psi_mem_full_, sample.psi->mem_full);
    add(psi_io_some_, sample.psi->io_some);
    add(psi_io_full_, sample.psi->io_full);
  }
  if (sample.disk_io) {
    disk_read_.add(sample.disk_io->read_kbps);
    disk_write_.add(sample.disk_io->write_kbps);
    disk_util_.add(sample.disk_io->util_pct);
  }
  if (sample.disk_usage && !sample.disk_usage->mounts.empty()) {
    disk_used_pct_ = sample.disk_usage->max_used_pct;
  }
  if (sample.net) {
    net_rx_.add(sample.net->rx_kbps);
    net_tx_.add(sample.net->tx_kbps);
    net_errdrop_ += sample.net->errdrop;
    have_net_ = true;
  }
  if (sample.procs) {
    latest_procs_ = sample.procs;
    if (!peak_procs_ || sample.procs->total_cpu_pct > peak_procs_->total_cpu_pct) {
      peak_procs_ = sample.procs;
    }
  }
}

MetricsRow MinuteAggregator::build_row() const {
  MetricsRow row;
  row.ts_minute = minute_s_.value_or(0);
  row.samples = samples_;
  row.cpu_pct_avg = cpu_.avg();
  row.cpu_pct_max = cpu_.maximum();
  row.load1_avg = load1_.avg();
  row.load1_max = load1_.maximum();
  row.mem_used_pct_avg = mem_used_.avg();
  row.mem_used_pct_max = mem_used_.maximum();
  row.mem_avail_mb_min = mem_avail_.minimum();
  row.swap_used_mb_max = swap_used_.maximum();
  row.psi_cpu_some_max = psi_cpu_some_.maximum();
  row.psi_mem_some_max = psi_mem_some_.maximum();
  row.psi_mem_full_max = psi_mem_full_.maximum();
  row.psi_io_some_max = psi_io_some_.maximum();
  row.psi_io_full_max = psi_io_full_.maximum();
  row.disk_read_kbps_avg = disk_read_.avg();
  row.disk_read_kbps_max = disk_read_.maximum();
  row.disk_write_kbps_avg = disk_write_.avg();
  row.disk_write_kbps_max = disk_write_.maximum();
  row.disk_util_pct_max = disk_util_.maximum();
  row.disk_used_pct_max = disk_used_pct_;
  row.net_rx_kbps_avg = net_rx_.avg();
  row.net_rx_kbps_max = net_rx_.maximum();
  row.net_tx_kbps_avg = net_tx_.avg();
  row.net_tx_kbps_max = net_tx_.maximum();
  if (have_net_) row.net_errdrop_total = net_errdrop_;
  if (peak_procs_) row.top_cpu_json = dump_json(proc_list_to_json(peak_procs_->top_cpu, 5));
  if (latest_procs_) row.top_mem_json = dump_json(proc_list_to_json(latest_procs_->top_mem, 5));
  return row;
}

std::optional<MetricsRow> MinuteAggregator::on_sample(const MetricSample& sample) {
  const int64_t minute = floor_to_minute_s(sample.ts_ms);
  std::optional<MetricsRow> finished;
  if (minute_s_ && minute > *minute_s_) {
    if (dirty_) finished = build_row();
    reset(minute);
  } else if (!minute_s_) {
    reset(minute);
  }
  // A late sample (older minute) is folded into the current minute rather than dropped.
  accumulate(sample);
  return finished;
}

std::optional<MetricsRow> MinuteAggregator::flush() {
  if (!minute_s_ || !dirty_) return std::nullopt;
  MetricsRow row = build_row();
  const int64_t minute = *minute_s_;
  reset(minute);
  return row;
}

std::optional<MetricsRow> MinuteAggregator::flush_if_elapsed(int64_t now_ms) {
  if (!minute_s_ || floor_to_minute_s(now_ms) <= *minute_s_) return std::nullopt;
  std::optional<MetricsRow> row;
  if (dirty_) row = build_row();
  minute_s_.reset();
  return row;
}

}  // namespace syssage
