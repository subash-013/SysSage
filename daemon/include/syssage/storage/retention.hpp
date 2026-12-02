#pragma once

#include <cstdint>

#include "syssage/storage/sqlite_db.hpp"

namespace syssage {

struct RetentionResult {
  int64_t events_deleted = 0;
  int64_t metrics_deleted = 0;
  int64_t diagnostics_deleted = 0;
  bool ok = true;
};

// Deletes expired events / metrics rows in batches, then runs a passive WAL checkpoint.
class Retention {
 public:
  static constexpr int kBatchSize = 5000;

  Retention(SqliteDb& db, int events_days, int metrics_days)
      : db_(db), events_days_(events_days), metrics_days_(metrics_days) {}

  RetentionResult run(int64_t now_ms);

 private:
  [[nodiscard]] bool delete_in_batches(const char* sql, int64_t cutoff, int64_t& deleted);

  SqliteDb& db_;
  int events_days_;
  int metrics_days_;
};

}  // namespace syssage
