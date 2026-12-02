#pragma once

#include <cstdint>

#include "syssage/storage/sqlite_db.hpp"
#include "syssage/types.hpp"

namespace syssage {

class EventStore {
 public:
  explicit EventStore(SqliteDb& db) : db_(db) {}
  // Inserts the event; returns its row id, or -1 on failure.
  [[nodiscard]] int64_t insert(const Event& event);

 private:
  SqliteDb& db_;
};

}  // namespace syssage
