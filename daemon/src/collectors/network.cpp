#include "syssage/collectors/network.hpp"

#include <algorithm>

#include "syssage/util/fd.hpp"
#include "syssage/util/proc_parser.hpp"

namespace syssage {

bool NetworkCollector::excluded(const std::string& iface) const {
  return std::any_of(exclude_prefixes_.begin(), exclude_prefixes_.end(),
                     [&](const std::string& prefix) {
                       return !prefix.empty() && iface.compare(0, prefix.size(), prefix) == 0;
                     });
}

void NetworkCollector::collect(CollectorContext& ctx) {
  if (!read_file_into(ctx.proc_root + "/net/dev", buffer_)) {
    if (!error_reported_) emit_collector_error(ctx, name(), "cannot read /proc/net/dev");
    error_reported_ = true;
    return;
  }
  error_reported_ = false;

  const int64_t now_mono = ctx.clock.mono_ms();
  const int64_t dt_ms = prev_mono_ms_ ? now_mono - *prev_mono_ms_ : 0;
  std::unordered_map<std::string, Prev> current;
  uint64_t d_rx = 0;
  uint64_t d_tx = 0;
  uint64_t d_errdrop = 0;

  for (const auto& dev : proc::parse_net_dev(buffer_)) {
    if (excluded(dev.name)) continue;
    const Prev cur{dev.rx_bytes, dev.tx_bytes,
                   dev.rx_errs + dev.rx_drop + dev.tx_errs + dev.tx_drop};
    current[dev.name] = cur;
    const auto it = prev_.find(dev.name);
    if (dt_ms <= 0 || it == prev_.end()) continue;
    const auto rx = proc::counter_delta(it->second.rx_bytes, cur.rx_bytes);
    const auto tx = proc::counter_delta(it->second.tx_bytes, cur.tx_bytes);
    const auto ed = proc::counter_delta(it->second.errdrop, cur.errdrop);
    if (!rx || !tx || !ed) continue;  // counter reset
    d_rx += *rx;
    d_tx += *tx;
    d_errdrop += *ed;
  }
  const bool primed = prev_mono_ms_.has_value();
  prev_ = std::move(current);
  prev_mono_ms_ = now_mono;
  if (!primed || dt_ms <= 0) return;

  MetricSample sample;
  sample.ts_ms = ctx.clock.wall_ms();
  sample.net = NetSample{proc::kbps_from_bytes(d_rx, dt_ms), proc::kbps_from_bytes(d_tx, dt_ms),
                         static_cast<int64_t>(d_errdrop)};
  ctx.sink.on_sample(std::move(sample));
}

}  // namespace syssage
