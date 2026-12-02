#pragma once

#include "syssage/storage/sqlite_db.hpp"
#include "syssage/types.hpp"

namespace syssage {

class MetricsStore {
 public:
  explicit MetricsStore(SqliteDb& db) : db_(db) {}
  // Inserts or replaces the row for `row.ts_minute`.
  [[nodiscard]] bool upsert(const MetricsRow& row);

 private:
  SqliteDb& db_;
};

}  // namespace syssage
