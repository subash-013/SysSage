#include "syssage/pipeline/snapshot_builder.hpp"

#include <algorithm>
#include <cmath>

#include "syssage/util/json.hpp"
#include "syssage/util/time.hpp"

namespace syssage {
namespace {

using nlohmann::json;

json opt_number(const std::optional<double>& value) {
  return value ? json(round1(*value)) : json(nullptr);
}

}  // namespace

void SnapshotBuilder::on_sample(const MetricSample& sample) {
  if (!sample.diagnostics.empty()) {
    diagnostic_ts_ = sample.ts_ms;
    diagnostic_categories_.clear();
    for (const auto& diagnostic : sample.diagnostics) {
      if (std::find(diagnostic_categories_.begin(), diagnostic_categories_.end(),
                    diagnostic.category) == diagnostic_categories_.end()) {
        diagnostic_categories_.push_back(diagnostic.category);
      }
    }
  }
  if (sample.procs) procs_ = sample.procs;
  if (sample.psi) psi_ = sample.psi;
  if (sample.mem) mem_ = sample.mem;
  if (sample.load) load_ = sample.load;
  if (sample.disk_io) disk_io_ = sample.disk_io;
  if (sample.disk_usage) disk_usage_ = sample.disk_usage;
  if (sample.net) net_ = sample.net;
  if (sample.failed_units) failed_units_ = *sample.failed_units;
}

void SnapshotBuilder::push_log(const Event& event) {
  const std::string& origin =
      event.unit ? *event.unit
                 : (event.topic == Topic::kKernel ? std::string("kernel") : event.source);
  recent_logs_.push(truncate_text(format_hms_utc(event.ts) + " " + origin + ": " + event.message,
                                  kMaxLogLineChars));
}

std::string SnapshotBuilder::render(int64_t now_ms, std::size_t log_lines,
                                    std::size_t top_items) const {
  json doc;
  doc["captured_at"] = now_ms;
  if (diagnostic_ts_) {
    doc["diagnostic_history"] = {{"observed_at", *diagnostic_ts_},
                                 {"categories", diagnostic_categories_},
                                 {"table", "diagnostic_samples"}};
  }
  doc["top_cpu"] = procs_ ? proc_list_to_json(procs_->top_cpu, top_items) : json::array();
  doc["top_mem"] = procs_ ? proc_list_to_json(procs_->top_mem, top_items) : json::array();

  const PsiSample psi = psi_.value_or(PsiSample{});
  doc["psi"] = {{"cpu_some", opt_number(psi.cpu_some)},
                {"mem_some", opt_number(psi.mem_some)},
                {"mem_full", opt_number(psi.mem_full)},
                {"io_some", opt_number(psi.io_some)},
                {"io_full", opt_number(psi.io_full)}};

  if (mem_) {
    doc["memory"] = {{"total_mb", std::llround(mem_->total_mb)},
                     {"avail_mb", std::llround(mem_->avail_mb)},
                     {"swap_used_mb", std::llround(mem_->swap_used_mb)}};
  } else {
    doc["memory"] = nullptr;
  }
  if (load_) {
    doc["load"] = {
        {"l1", round1(load_->l1)}, {"l5", round1(load_->l5)}, {"l15", round1(load_->l15)}};
  } else {
    doc["load"] = nullptr;
  }

  json disk = {{"read_kbps", nullptr},
               {"write_kbps", nullptr},
               {"util_pct", nullptr},
               {"fullest_mount", nullptr},
               {"used_pct", nullptr}};
  if (disk_io_) {
    disk["read_kbps"] = round1(disk_io_->read_kbps);
    disk["write_kbps"] = round1(disk_io_->write_kbps);
    disk["util_pct"] = round1(disk_io_->util_pct);
  }
  if (disk_usage_ && !disk_usage_->mounts.empty()) {
    disk["fullest_mount"] = disk_usage_->fullest_mount;
    disk["used_pct"] = round1(disk_usage_->max_used_pct);
  }
  doc["disk"] = std::move(disk);

  if (net_) {
    doc["net"] = {{"rx_kbps", round1(net_->rx_kbps)}, {"tx_kbps", round1(net_->tx_kbps)}};
  } else {
    doc["net"] = nullptr;
  }

  constexpr std::size_t kMaxFailedUnits = 20;
  doc["failed_units"] = std::vector<std::string>(
      failed_units_.begin(), failed_units_.begin() + static_cast<std::ptrdiff_t>(std::min(
                                                         failed_units_.size(), kMaxFailedUnits)));

  auto logs = json::array();
  const std::vector<std::string> all = recent_logs_.to_vector();
  const std::size_t first = all.size() > log_lines ? all.size() - log_lines : 0;
  for (std::size_t i = first; i < all.size(); ++i) logs.push_back(all[i]);
  doc["recent_logs"] = std::move(logs);
  return dump_json(doc);
}

std::string SnapshotBuilder::build(int64_t now_ms) const {
  std::size_t log_lines = kMaxLogLines;
  std::size_t top_items = 5;
  std::string out = render(now_ms, log_lines, top_items);
  // Keep the snapshot under ~8 KB: drop the oldest log lines first, then shrink the top lists.
  while (out.size() > kMaxJsonBytes && (log_lines > 0 || top_items > 1)) {
    if (log_lines > 5) {
      log_lines = log_lines / 2;
    } else if (top_items > 1) {
      --top_items;
    } else {
      log_lines = 0;
    }
    out = render(now_ms, log_lines, top_items);
  }
  return out;
}

}  // namespace syssage
