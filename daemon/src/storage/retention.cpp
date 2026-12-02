#include "syssage/storage/retention.hpp"

namespace syssage {
namespace {
constexpr int64_t kMsPerDay = 24LL * 60 * 60 * 1000;
}

bool Retention::delete_in_batches(const char* sql, int64_t cutoff, int64_t& deleted) {
  while (true) {
    Statement* stmt = db_.prepare(sql);
    if (stmt == nullptr) return false;
    stmt->bind(1, cutoff);
    stmt->bind(2, static_cast<int64_t>(kBatchSize));
    if (!stmt->execute()) return false;
    const int changed = db_.changes();
    deleted += changed;
    if (changed < kBatchSize) return true;
  }
}

RetentionResult Retention::run(int64_t now_ms) {
  RetentionResult result;
  const int64_t events_cutoff_ms = now_ms - events_days_ * kMsPerDay;
  const int64_t metrics_cutoff_s = (now_ms - metrics_days_ * kMsPerDay) / 1000;
  result.ok = delete_in_batches(
      "DELETE FROM events WHERE id IN (SELECT id FROM events WHERE ts < ?1 LIMIT ?2)",
      events_cutoff_ms, result.events_deleted);
  result.ok = delete_in_batches(
                  "DELETE FROM metrics_1m WHERE ts_minute IN "
                  "(SELECT ts_minute FROM metrics_1m WHERE ts_minute < ?1 LIMIT ?2)",
                  metrics_cutoff_s, result.metrics_deleted) &&
              result.ok;
  result.ok = delete_in_batches(
                  "DELETE FROM diagnostic_samples WHERE (ts,category,entity) IN "
                  "(SELECT ts,category,entity FROM diagnostic_samples WHERE ts < ?1 LIMIT ?2)",
                  events_cutoff_ms, result.diagnostics_deleted) &&
              result.ok;
  result.ok = db_.exec("PRAGMA wal_checkpoint(PASSIVE);") && result.ok;
  return result;
}

}  // namespace syssage
