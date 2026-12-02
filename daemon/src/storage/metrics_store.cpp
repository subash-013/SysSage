#include "syssage/storage/metrics_store.hpp"

namespace syssage {

bool MetricsStore::upsert(const MetricsRow& row) {
  Statement* stmt = db_.prepare(
      "INSERT OR REPLACE INTO metrics_1m(ts_minute, samples, cpu_pct_avg, cpu_pct_max, load1_avg, "
      "load1_max, mem_used_pct_avg, mem_used_pct_max, mem_avail_mb_min, swap_used_mb_max, "
      "psi_cpu_some_max, psi_mem_some_max, psi_mem_full_max, psi_io_some_max, psi_io_full_max, "
      "disk_read_kbps_avg, disk_read_kbps_max, disk_write_kbps_avg, disk_write_kbps_max, "
      "disk_util_pct_max, disk_used_pct_max, net_rx_kbps_avg, net_rx_kbps_max, net_tx_kbps_avg, "
      "net_tx_kbps_max, net_errdrop_total, top_cpu_json, top_mem_json) VALUES "
      "(?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13, ?14, ?15, ?16, ?17, ?18, ?19, "
      "?20, ?21, ?22, ?23, ?24, ?25, ?26, ?27, ?28)");
  if (stmt == nullptr) return false;
  int parameter_index = 1;
  stmt->bind(parameter_index++, row.ts_minute);
  stmt->bind(parameter_index++, row.samples);
  stmt->bind(parameter_index++, row.cpu_pct_avg);
  stmt->bind(parameter_index++, row.cpu_pct_max);
  stmt->bind(parameter_index++, row.load1_avg);
  stmt->bind(parameter_index++, row.load1_max);
  stmt->bind(parameter_index++, row.mem_used_pct_avg);
  stmt->bind(parameter_index++, row.mem_used_pct_max);
  stmt->bind(parameter_index++, row.mem_avail_mb_min);
  stmt->bind(parameter_index++, row.swap_used_mb_max);
  stmt->bind(parameter_index++, row.psi_cpu_some_max);
  stmt->bind(parameter_index++, row.psi_mem_some_max);
  stmt->bind(parameter_index++, row.psi_mem_full_max);
  stmt->bind(parameter_index++, row.psi_io_some_max);
  stmt->bind(parameter_index++, row.psi_io_full_max);
  stmt->bind(parameter_index++, row.disk_read_kbps_avg);
  stmt->bind(parameter_index++, row.disk_read_kbps_max);
  stmt->bind(parameter_index++, row.disk_write_kbps_avg);
  stmt->bind(parameter_index++, row.disk_write_kbps_max);
  stmt->bind(parameter_index++, row.disk_util_pct_max);
  stmt->bind(parameter_index++, row.disk_used_pct_max);
  stmt->bind(parameter_index++, row.net_rx_kbps_avg);
  stmt->bind(parameter_index++, row.net_rx_kbps_max);
  stmt->bind(parameter_index++, row.net_tx_kbps_avg);
  stmt->bind(parameter_index++, row.net_tx_kbps_max);
  stmt->bind(parameter_index++, row.net_errdrop_total);
  stmt->bind(parameter_index++, row.top_cpu_json);
  stmt->bind(parameter_index++, row.top_mem_json);
  return stmt->execute();
}

}  // namespace syssage
