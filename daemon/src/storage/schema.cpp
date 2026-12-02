#include "syssage/storage/schema.hpp"

#include <charconv>

namespace syssage {
namespace {

// Exact DDL from SPEC section 5.2.
constexpr const char* kSchemaV1 = R"SQL(
CREATE TABLE IF NOT EXISTS schema_meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  ts           INTEGER NOT NULL,
  topic        TEXT NOT NULL CHECK (topic IN
                 ('cpu','memory','disk','network','services','kernel','process','security')),
  severity     TEXT NOT NULL CHECK (severity IN ('info','warning','error','critical')),
  source       TEXT NOT NULL,
  type         TEXT NOT NULL,
  unit         TEXT,
  pid          INTEGER,
  process_name TEXT,
  message      TEXT NOT NULL,
  count        INTEGER NOT NULL DEFAULT 1,
  fields_json  TEXT,
  context_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_topic_ts ON events(topic, ts);
CREATE INDEX IF NOT EXISTS idx_events_ts       ON events(ts);
CREATE INDEX IF NOT EXISTS idx_events_unit_ts  ON events(unit, ts);
CREATE INDEX IF NOT EXISTS idx_events_sev_ts   ON events(severity, ts);

CREATE VIRTUAL TABLE IF NOT EXISTS events_fts USING fts5(
  message, unit, process_name, content='events', content_rowid='id'
);
CREATE TRIGGER IF NOT EXISTS events_ai AFTER INSERT ON events BEGIN
  INSERT INTO events_fts(rowid, message, unit, process_name)
  VALUES (new.id, new.message, new.unit, new.process_name);
END;
CREATE TRIGGER IF NOT EXISTS events_ad AFTER DELETE ON events BEGIN
  INSERT INTO events_fts(events_fts, rowid, message, unit, process_name)
  VALUES ('delete', old.id, old.message, old.unit, old.process_name);
END;
CREATE TRIGGER IF NOT EXISTS events_au AFTER UPDATE ON events BEGIN
  INSERT INTO events_fts(events_fts, rowid, message, unit, process_name)
  VALUES ('delete', old.id, old.message, old.unit, old.process_name);
  INSERT INTO events_fts(rowid, message, unit, process_name)
  VALUES (new.id, new.message, new.unit, new.process_name);
END;

CREATE TABLE IF NOT EXISTS metrics_1m (
  ts_minute              INTEGER PRIMARY KEY,
  samples                INTEGER NOT NULL,
  cpu_pct_avg REAL, cpu_pct_max REAL,
  load1_avg   REAL, load1_max   REAL,
  mem_used_pct_avg REAL, mem_used_pct_max REAL,
  mem_avail_mb_min REAL, swap_used_mb_max  REAL,
  psi_cpu_some_max REAL,
  psi_mem_some_max REAL, psi_mem_full_max REAL,
  psi_io_some_max  REAL, psi_io_full_max  REAL,
  disk_read_kbps_avg REAL,  disk_read_kbps_max REAL,
  disk_write_kbps_avg REAL, disk_write_kbps_max REAL,
  disk_util_pct_max REAL,
  disk_used_pct_max REAL,
  net_rx_kbps_avg REAL, net_rx_kbps_max REAL,
  net_tx_kbps_avg REAL, net_tx_kbps_max REAL,
  net_errdrop_total INTEGER,
  top_cpu_json TEXT,
  top_mem_json TEXT
);

CREATE TABLE IF NOT EXISTS inventory (
  key TEXT PRIMARY KEY, value TEXT NOT NULL
);
)SQL";

constexpr const char* kSchemaV2 = R"SQL(
CREATE TABLE diagnostic_samples (
  ts INTEGER NOT NULL,
  category TEXT NOT NULL,
  topic TEXT NOT NULL,
  entity TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('ok','warming_up','partial','unavailable')),
  interval_ms INTEGER NOT NULL,
  values_json TEXT NOT NULL,
  PRIMARY KEY(ts, category, entity)
) WITHOUT ROWID;
CREATE INDEX idx_diagnostics_category_ts ON diagnostic_samples(category, ts);
CREATE INDEX idx_diagnostics_topic_ts ON diagnostic_samples(topic, ts);
)SQL";
}  // namespace

bool apply_pragmas(SqliteDb& db) {
  return db.exec("PRAGMA journal_mode=WAL;") && db.exec("PRAGMA synchronous=NORMAL;") &&
         db.exec("PRAGMA busy_timeout=5000;") && db.exec("PRAGMA foreign_keys=ON;");
}

bool ensure_schema(SqliteDb& db, std::string& error) {
  if (!db.exec("CREATE TABLE IF NOT EXISTS schema_meta (key TEXT PRIMARY KEY, "
               "value TEXT NOT NULL);")) {
    error = "cannot create schema_meta: " + db.last_error();
    return false;
  }
  int current = 0;
  if (const auto version = get_meta(db, "schema_version")) {
    const auto [ptr, ec] =
        std::from_chars(version->data(), version->data() + version->size(), current);
    if (ec != std::errc()) current = 0;
  }
  if (current > kSchemaVersion) {
    error = "database schema version " + std::to_string(current) +
            " is newer than this daemon supports (" + std::to_string(kSchemaVersion) + ")";
    return false;
  }
  if (current < kSchemaVersion) {
    if (!db.exec("BEGIN IMMEDIATE;")) {
      error = "cannot begin migration: " + db.last_error();
      return false;
    }
    if ((current < 1 && !db.exec(kSchemaV1)) || !db.exec(kSchemaV2)) {
      error = "schema migration failed: " + db.last_error();
      (void)db.exec("ROLLBACK;");
      return false;
    }
    if (!set_meta(db, "schema_version", std::to_string(kSchemaVersion))) {
      error = "cannot record schema_version: " + db.last_error();
      (void)db.exec("ROLLBACK;");
      return false;
    }
    if (!db.exec("COMMIT;")) {
      error = "cannot commit migration: " + db.last_error();
      return false;
    }
  }
  return true;
}

bool insert_diagnostic(SqliteDb& db, const DiagnosticRow& row) {
  Statement* stmt = db.prepare(
      "INSERT INTO diagnostic_samples(ts,category,topic,entity,status,interval_ms,values_json) "
      "VALUES (?1,?2,?3,?4,?5,?6,?7)");
  if (stmt == nullptr) return false;
  stmt->bind(1, row.ts);
  stmt->bind(2, std::string_view(row.category));
  stmt->bind(3, to_string(row.topic));
  stmt->bind(4, std::string_view(row.entity));
  stmt->bind(5, std::string_view(row.status));
  stmt->bind(6, row.interval_ms);
  stmt->bind(7, std::string_view(row.values_json));
  return stmt->execute();
}

bool set_meta(SqliteDb& db, std::string_view key, std::string_view value) {
  Statement* stmt = db.prepare(
      "INSERT INTO schema_meta(key, value) VALUES (?1, ?2) "
      "ON CONFLICT(key) DO UPDATE SET value = excluded.value");
  if (stmt == nullptr) return false;
  stmt->bind(1, key);
  stmt->bind(2, value);
  return stmt->execute();
}

std::optional<std::string> get_meta(SqliteDb& db, std::string_view key) {
  Statement* stmt = db.prepare("SELECT value FROM schema_meta WHERE key = ?1");
  if (stmt == nullptr) return std::nullopt;
  stmt->bind(1, key);
  std::optional<std::string> value;
  if (stmt->step() == StepResult::kRow) value = stmt->column_text(0);
  stmt->reset();
  return value;
}

bool upsert_inventory(SqliteDb& db, const std::vector<std::pair<std::string, std::string>>& items) {
  Statement* stmt = db.prepare(
      "INSERT INTO inventory(key, value) VALUES (?1, ?2) "
      "ON CONFLICT(key) DO UPDATE SET value = excluded.value");
  if (stmt == nullptr) return false;
  bool ok = true;
  for (const auto& [key, value] : items) {
    stmt->reset();
    stmt->bind(1, std::string_view(key));
    stmt->bind(2, std::string_view(value));
    ok = stmt->execute() && ok;
  }
  return ok;
}

}  // namespace syssage
