#include "syssage/storage/event_store.hpp"

namespace syssage {

int64_t EventStore::insert(const Event& event) {
  Statement* stmt = db_.prepare(
      "INSERT INTO events(ts, topic, severity, source, type, unit, pid, process_name, message, "
      "count, fields_json, context_json) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, "
      "?12)");
  if (stmt == nullptr) return -1;
  stmt->bind(1, event.ts);
  stmt->bind(2, to_string(event.topic));
  stmt->bind(3, to_string(event.severity));
  stmt->bind(4, std::string_view(event.source));
  stmt->bind(5, std::string_view(event.type));
  stmt->bind(6, event.unit);
  stmt->bind(7, event.pid);
  stmt->bind(8, event.process_name);
  stmt->bind(9, std::string_view(event.message));
  stmt->bind(10, event.count);
  stmt->bind(11, event.fields_json);
  stmt->bind(12, event.context_json);
  if (!stmt->execute()) return -1;
  return db_.last_insert_rowid();
}

}  // namespace syssage
