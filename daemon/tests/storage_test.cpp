#include <gtest/gtest.h>
#include <sys/stat.h>

#include "syssage/storage/event_store.hpp"
#include "syssage/storage/metrics_store.hpp"
#include "syssage/storage/retention.hpp"
#include "syssage/storage/schema.hpp"
#include "syssage/storage/sqlite_db.hpp"
#include "syssage/storage/writer_thread.hpp"
#include "test_support.hpp"

namespace syssage {
namespace {

using testing::FakeClock;
using testing::TempTree;

SqliteDb open_memory() {
  std::string error;
  auto db = SqliteDb::open(":memory:", error);
  EXPECT_TRUE(db) << error;
  return std::move(*db);
}

int64_t scalar(SqliteDb& db, const std::string& sql) {
  Statement* stmt = db.prepare(sql);
  EXPECT_NE(stmt, nullptr) << db.last_error();
  int64_t value = -1;
  if (stmt != nullptr && stmt->step() == StepResult::kRow) value = stmt->column_int64(0);
  if (stmt != nullptr) stmt->reset();
  return value;
}

Event sample_event(int64_t ts, std::string message = "nginx crashed") {
  Event e;
  e.ts = ts;
  e.topic = Topic::kServices;
  e.severity = Severity::kError;
  e.source = "journald";
  e.type = "service_failed";
  e.unit = "nginx.service";
  e.pid = 1234;
  e.process_name = "nginx";
  e.message = std::move(message);
  e.count = 2;
  e.fields_json = R"({"a":1})";
  e.context_json = R"({"captured_at":1})";
  return e;
}

// ---- SqliteDb -----------------------------------------------------------------------------------

TEST(SqliteDb, ExecPrepareBindAndReadBack) {
  SqliteDb db = open_memory();
  ASSERT_TRUE(db.exec("CREATE TABLE t (a INTEGER, b REAL, c TEXT, d TEXT);"));
  Statement* insert = db.prepare("INSERT INTO t VALUES (?1, ?2, ?3, ?4)");
  ASSERT_NE(insert, nullptr);
  insert->bind(1, static_cast<int64_t>(7));
  insert->bind(2, 2.5);
  insert->bind(3, std::string_view("hello"));
  insert->bind(4, std::optional<std::string>());
  ASSERT_TRUE(insert->execute());
  Statement* select = db.prepare("SELECT a, b, c, d FROM t");
  ASSERT_EQ(select->step(), StepResult::kRow);
  EXPECT_EQ(select->column_int64(0), 7);
  EXPECT_DOUBLE_EQ(select->column_double(1), 2.5);
  EXPECT_EQ(select->column_text(2), "hello");
  EXPECT_TRUE(select->column_is_null(3));
  EXPECT_EQ(select->step(), StepResult::kDone);
  EXPECT_EQ(db.prepare("SELECT a, b, c, d FROM t"), select);  // cached
  EXPECT_EQ(db.changes(), 1);
}

TEST(SqliteDb, ErrorsAreReportedNotThrown) {
  SqliteDb db = open_memory();
  EXPECT_FALSE(db.exec("THIS IS NOT SQL"));
  EXPECT_FALSE(db.last_error().empty());
  EXPECT_EQ(db.prepare("SELECT * FROM missing_table"), nullptr);
  std::string error;
  EXPECT_FALSE(SqliteDb::open("/nonexistent-dir/x/y.db", error));
  EXPECT_FALSE(error.empty());
}

// ---- schema -------------------------------------------------------------------------------------

TEST(Schema, CreatesAllObjectsAndIsIdempotent) {
  SqliteDb db = open_memory();
  std::string error;
  ASSERT_TRUE(ensure_schema(db, error)) << error;
  ASSERT_TRUE(ensure_schema(db, error)) << error;  // second run is a no-op
  for (const char* table : {"schema_meta", "events", "events_fts", "metrics_1m", "inventory"}) {
    EXPECT_EQ(
        scalar(db, std::string("SELECT count(*) FROM sqlite_master WHERE name = '") + table + "'"),
        1)
        << table;
  }
  for (const char* index :
       {"idx_events_topic_ts", "idx_events_ts", "idx_events_unit_ts", "idx_events_sev_ts"}) {
    EXPECT_EQ(scalar(db, std::string("SELECT count(*) FROM sqlite_master WHERE type='index' AND "
                                     "name = '") +
                             index + "'"),
              1)
        << index;
  }
  EXPECT_EQ(scalar(db, "SELECT count(*) FROM sqlite_master WHERE type='trigger'"), 3);
  EXPECT_EQ(get_meta(db, "schema_version"), "2");
}

TEST(Schema, RejectsDatabaseFromNewerVersion) {
  SqliteDb db = open_memory();
  std::string error;
  ASSERT_TRUE(ensure_schema(db, error));
  ASSERT_TRUE(set_meta(db, "schema_version", "99"));
  EXPECT_FALSE(ensure_schema(db, error));
  EXPECT_NE(error.find("newer"), std::string::npos);
}

TEST(Schema, MetricsTableHasAllSpecColumns) {
  SqliteDb db = open_memory();
  std::string error;
  ASSERT_TRUE(ensure_schema(db, error));
  EXPECT_EQ(scalar(db, "SELECT count(*) FROM pragma_table_info('metrics_1m')"), 28);
  EXPECT_EQ(scalar(db, "SELECT count(*) FROM pragma_table_info('events')"), 13);
}

TEST(Schema, ConstraintsRejectInvalidTopicAndSeverity) {
  SqliteDb db = open_memory();
  std::string error;
  ASSERT_TRUE(ensure_schema(db, error));
  EXPECT_FALSE(
      db.exec("INSERT INTO events(ts,topic,severity,source,type,message) "
              "VALUES (1,'bogus','info','x','log','m')"));
  EXPECT_FALSE(
      db.exec("INSERT INTO events(ts,topic,severity,source,type,message) "
              "VALUES (1,'cpu','fatal','x','log','m')"));
  EXPECT_TRUE(
      db.exec("INSERT INTO events(ts,topic,severity,source,type,message) "
              "VALUES (1,'cpu','info','x','log','m')"));
}

TEST(Schema, PragmasAppliedOnFileDatabase) {
  TempTree tree;
  std::string error;
  auto db = SqliteDb::open(tree.path("p.db"), error);
  ASSERT_TRUE(db) << error;
  ASSERT_TRUE(apply_pragmas(*db));
  EXPECT_EQ(scalar(*db, "PRAGMA foreign_keys"), 1);
  EXPECT_EQ(scalar(*db, "PRAGMA synchronous"), 1);  // NORMAL
  EXPECT_EQ(scalar(*db, "PRAGMA busy_timeout"), 5000);
  Statement* mode = db->prepare("PRAGMA journal_mode");
  ASSERT_EQ(mode->step(), StepResult::kRow);
  EXPECT_EQ(mode->column_text(0), "wal");
}

TEST(Schema, MetaAndInventoryUpsert) {
  SqliteDb db = open_memory();
  std::string error;
  ASSERT_TRUE(ensure_schema(db, error));
  EXPECT_FALSE(get_meta(db, "journal_cursor"));
  ASSERT_TRUE(set_meta(db, "journal_cursor", "s=abc"));
  ASSERT_TRUE(set_meta(db, "journal_cursor", "s=def"));
  EXPECT_EQ(get_meta(db, "journal_cursor"), "s=def");
  ASSERT_TRUE(upsert_inventory(db, {{"hostname", "a"}, {"cpu_count", "4"}}));
  ASSERT_TRUE(upsert_inventory(db, {{"hostname", "b"}}));
  EXPECT_EQ(scalar(db, "SELECT count(*) FROM inventory"), 2);
  Statement* stmt = db.prepare("SELECT value FROM inventory WHERE key='hostname'");
  ASSERT_EQ(stmt->step(), StepResult::kRow);
  EXPECT_EQ(stmt->column_text(0), "b");
}

// ---- event / metrics stores
// ----------------------------------------------------------------------

TEST(EventStore, InsertRoundTripAndFullTextSearch) {
  SqliteDb db = open_memory();
  std::string error;
  ASSERT_TRUE(ensure_schema(db, error));
  EventStore store(db);
  const int64_t id = store.insert(sample_event(1000));
  ASSERT_GT(id, 0);
  Event minimal;
  minimal.ts = 2000;
  minimal.source = "daemon";
  minimal.type = "daemon_started";
  minimal.message = "started";
  ASSERT_GT(store.insert(minimal), id);

  Statement* stmt = db.prepare(
      "SELECT ts, topic, severity, source, type, unit, pid, process_name, message, count, "
      "fields_json, context_json FROM events WHERE id = ?1");
  stmt->bind(1, id);
  ASSERT_EQ(stmt->step(), StepResult::kRow);
  EXPECT_EQ(stmt->column_int64(0), 1000);
  EXPECT_EQ(stmt->column_text(1), "services");
  EXPECT_EQ(stmt->column_text(2), "error");
  EXPECT_EQ(stmt->column_text(5), "nginx.service");
  EXPECT_EQ(stmt->column_int64(6), 1234);
  EXPECT_EQ(stmt->column_text(7), "nginx");
  EXPECT_EQ(stmt->column_int64(9), 2);
  EXPECT_EQ(stmt->column_text(10), R"({"a":1})");
  EXPECT_EQ(stmt->column_text(11), R"({"captured_at":1})");

  stmt = db.prepare("SELECT unit, pid, fields_json, context_json, count FROM events WHERE ts=2000");
  ASSERT_EQ(stmt->step(), StepResult::kRow);
  EXPECT_TRUE(stmt->column_is_null(0));
  EXPECT_TRUE(stmt->column_is_null(1));
  EXPECT_TRUE(stmt->column_is_null(2));
  EXPECT_TRUE(stmt->column_is_null(3));
  EXPECT_EQ(stmt->column_int64(4), 1);

  EXPECT_EQ(scalar(db, "SELECT count(*) FROM events_fts WHERE events_fts MATCH 'nginx'"), 1);
  EXPECT_EQ(scalar(db, "SELECT rowid FROM events_fts WHERE events_fts MATCH 'crashed'"), id);
  EXPECT_EQ(scalar(db, "SELECT count(*) FROM events_fts WHERE events_fts MATCH 'unit:nginx'"), 1);
}

TEST(EventStore, UpdateAndDeleteKeepFtsInSync) {
  SqliteDb db = open_memory();
  std::string error;
  ASSERT_TRUE(ensure_schema(db, error));
  EventStore store(db);
  const int64_t id = store.insert(sample_event(1000));
  ASSERT_TRUE(db.exec("UPDATE events SET message = 'apache exploded' WHERE id = 1"));
  EXPECT_EQ(scalar(db, "SELECT count(*) FROM events_fts WHERE events_fts MATCH 'crashed'"), 0);
  EXPECT_EQ(scalar(db, "SELECT count(*) FROM events_fts WHERE events_fts MATCH 'apache'"), 1);
  ASSERT_TRUE(db.exec("DELETE FROM events WHERE id = 1"));
  EXPECT_EQ(scalar(db, "SELECT count(*) FROM events_fts WHERE events_fts MATCH 'apache'"), 0);
  (void)id;
}

TEST(MetricsStore, UpsertReplacesRowAndKeepsNulls) {
  SqliteDb db = open_memory();
  std::string error;
  ASSERT_TRUE(ensure_schema(db, error));
  MetricsStore store(db);
  MetricsRow row;
  row.ts_minute = 1'761'882'000;
  row.samples = 12;
  row.cpu_pct_avg = 12.5;
  row.net_errdrop_total = 3;
  row.top_cpu_json = "[]";
  ASSERT_TRUE(store.upsert(row));
  row.samples = 11;
  row.cpu_pct_avg = 20.0;
  ASSERT_TRUE(store.upsert(row));
  EXPECT_EQ(scalar(db, "SELECT count(*) FROM metrics_1m"), 1);
  Statement* stmt = db.prepare(
      "SELECT samples, cpu_pct_avg, cpu_pct_max, psi_cpu_some_max, net_errdrop_total, "
      "top_cpu_json, top_mem_json FROM metrics_1m");
  ASSERT_EQ(stmt->step(), StepResult::kRow);
  EXPECT_EQ(stmt->column_int64(0), 11);
  EXPECT_DOUBLE_EQ(stmt->column_double(1), 20.0);
  EXPECT_TRUE(stmt->column_is_null(2));
  EXPECT_TRUE(stmt->column_is_null(3));  // PSI unavailable -> NULL
  EXPECT_EQ(stmt->column_int64(4), 3);
  EXPECT_EQ(stmt->column_text(5), "[]");
  EXPECT_TRUE(stmt->column_is_null(6));
}

// ---- retention ----------------------------------------------------------------------------------

constexpr int64_t kDayMs = 24LL * 3600 * 1000;

TEST(Retention, DeletesExpiredRowsInBatchesAndKeepsRecentOnes) {
  SqliteDb db = open_memory();
  std::string error;
  ASSERT_TRUE(ensure_schema(db, error));
  const int64_t now = 1'761'882'000'000;
  ASSERT_TRUE(db.exec("BEGIN"));
  EventStore store(db);
  for (int i = 0; i < 12'000; ++i) {  // more than two 5000-row batches
    ASSERT_GT(store.insert(sample_event(now - 20 * kDayMs + i, "old event " + std::to_string(i))),
              0);
  }
  for (int i = 0; i < 3; ++i) ASSERT_GT(store.insert(sample_event(now - kDayMs + i, "fresh")), 0);
  ASSERT_GT(store.insert(sample_event(now - 14 * kDayMs + 1000, "borderline kept")), 0);
  MetricsStore metrics(db);
  for (int i = 0; i < 6; ++i) {
    MetricsRow row;
    row.samples = 1;
    row.ts_minute = (now - 40 * kDayMs) / 1000 + i * 60;  // expired
    ASSERT_TRUE(metrics.upsert(row));
  }
  for (int i = 0; i < 4; ++i) {
    MetricsRow row;
    row.samples = 1;
    row.ts_minute = (now - 5 * kDayMs) / 1000 + i * 60;  // kept
    ASSERT_TRUE(metrics.upsert(row));
  }
  ASSERT_TRUE(db.exec("COMMIT"));

  Retention retention(db, 14, 30);
  const RetentionResult result = retention.run(now);
  EXPECT_TRUE(result.ok);
  EXPECT_EQ(result.events_deleted, 12'000);
  EXPECT_EQ(result.metrics_deleted, 6);
  EXPECT_EQ(scalar(db, "SELECT count(*) FROM events"), 4);
  EXPECT_EQ(scalar(db, "SELECT count(*) FROM metrics_1m"), 4);
  // FTS index must not retain the deleted rows.
  EXPECT_EQ(scalar(db, "SELECT count(*) FROM events_fts WHERE events_fts MATCH 'old'"), 0);
  EXPECT_EQ(scalar(db, "SELECT count(*) FROM events_fts WHERE events_fts MATCH 'fresh'"), 3);

  const RetentionResult again = retention.run(now);  // idempotent
  EXPECT_EQ(again.events_deleted, 0);
  EXPECT_EQ(again.metrics_deleted, 0);
}

TEST(Retention, ConfigurableWindows) {
  SqliteDb db = open_memory();
  std::string error;
  ASSERT_TRUE(ensure_schema(db, error));
  const int64_t now = 1'761'882'000'000;
  EventStore store(db);
  ASSERT_GT(store.insert(sample_event(now - 3 * kDayMs)), 0);
  ASSERT_GT(store.insert(sample_event(now - 1 * kDayMs)), 0);
  Retention retention(db, 2, 30);
  EXPECT_EQ(retention.run(now).events_deleted, 1);
  EXPECT_EQ(scalar(db, "SELECT count(*) FROM events"), 1);
}

// ---- writer thread ------------------------------------------------------------------------------

WriterOptions fast_options(const std::string& path) {
  WriterOptions options;
  options.db_path = path;
  options.flush_interval = std::chrono::milliseconds(20);
  return options;
}

TEST(WriterThread, WritesAllRecordTypesAndExposesStartupCursor) {
  TempTree tree;
  const std::string path = tree.path("events.db");
  {
    std::string error;
    auto db = SqliteDb::open(path, error);
    ASSERT_TRUE(db);
    ASSERT_TRUE(apply_pragmas(*db));
    ASSERT_TRUE(ensure_schema(*db, error));
    ASSERT_TRUE(set_meta(*db, "journal_cursor", "s=resume-here"));
  }

  FakeClock clock;
  RecordQueue queue(1000);
  WriterThread writer(fast_options(path), queue, clock);
  std::string error;
  ASSERT_TRUE(writer.start(error)) << error;
  EXPECT_EQ(writer.startup_journal_cursor(), "s=resume-here");

  ASSERT_TRUE(queue.push(sample_event(clock.wall), false));
  MetricsRow row;
  row.ts_minute = clock.wall / 1000;
  row.samples = 12;
  ASSERT_TRUE(queue.push(row, false));
  ASSERT_TRUE(queue.push(MetaUpdate{"journal_cursor", "s=new"}, false));
  ASSERT_TRUE(queue.push(InventoryUpdate{{{"hostname", "box"}}}, false));
  queue.close();
  writer.join();
  EXPECT_EQ(writer.records_written(), 4U);
  EXPECT_EQ(writer.write_failures(), 0U);

  std::string read_error;
  auto db = SqliteDb::open(path, read_error);
  ASSERT_TRUE(db);
  EXPECT_EQ(scalar(*db, "SELECT count(*) FROM events"), 1);
  EXPECT_EQ(scalar(*db, "SELECT samples FROM metrics_1m"), 12);
  EXPECT_EQ(get_meta(*db, "journal_cursor"), "s=new");
  EXPECT_EQ(scalar(*db, "SELECT count(*) FROM inventory WHERE key='hostname'"), 1);
}

TEST(WriterThread, DatabaseFilesAreGroupWritableAndWorldReadable) {
  TempTree tree;
  const std::string path = tree.path("events.db");
  FakeClock clock;
  RecordQueue queue(100);
  WriterThread writer(fast_options(path), queue, clock);
  std::string error;
  ASSERT_TRUE(writer.start(error)) << error;
  ASSERT_TRUE(queue.push(sample_event(clock.wall), false));
  // Keep the connection open (WAL files exist) while checking the modes.
  for (const char* suffix : {"", "-wal", "-shm"}) {
    struct stat st {};
    ASSERT_EQ(::stat((path + suffix).c_str(), &st), 0) << suffix;
    EXPECT_EQ(st.st_mode & 0777, 0664U) << suffix;
  }
  queue.close();
  writer.join();
}

TEST(WriterThread, ReportsDroppedRecordsOnceSpaceFrees) {
  TempTree tree;
  FakeClock clock;
  RecordQueue queue(3);
  for (int i = 0; i < 10; ++i) {
    Event e = sample_event(clock.wall + i, "info " + std::to_string(i));
    e.severity = Severity::kInfo;
    ASSERT_TRUE(queue.push(std::move(e), true));
  }
  WriterThread writer(fast_options(tree.path("events.db")), queue, clock);
  std::string error;
  ASSERT_TRUE(writer.start(error)) << error;
  queue.close();
  writer.join();

  std::string read_error;
  auto db = SqliteDb::open(tree.path("events.db"), read_error);
  ASSERT_TRUE(db);
  EXPECT_EQ(scalar(*db, "SELECT count(*) FROM events WHERE type='service_failed'"), 3);
  Statement* stmt =
      db->prepare("SELECT message, topic, severity FROM events WHERE type='collector_error'");
  ASSERT_EQ(stmt->step(), StepResult::kRow);
  EXPECT_NE(stmt->column_text(0).find("7 records dropped"), std::string::npos);
  EXPECT_EQ(stmt->column_text(1), "services");
}

TEST(WriterThread, StartFailsCleanlyForBadPathOrNewerSchema) {
  FakeClock clock;
  {
    RecordQueue queue(10);
    WriterThread writer(fast_options("/nonexistent-dir/xyz/events.db"), queue, clock);
    std::string error;
    EXPECT_FALSE(writer.start(error));
    EXPECT_FALSE(error.empty());
  }
  TempTree tree;
  {
    std::string error;
    auto db = SqliteDb::open(tree.path("new.db"), error);
    ASSERT_TRUE(db);
    ASSERT_TRUE(ensure_schema(*db, error));
    ASSERT_TRUE(set_meta(*db, "schema_version", "42"));
  }
  RecordQueue queue(10);
  WriterThread writer(fast_options(tree.path("new.db")), queue, clock);
  std::string error;
  EXPECT_FALSE(writer.start(error));
  EXPECT_NE(error.find("newer"), std::string::npos);
}

TEST(WriterThread, RunsRetentionAtStartup) {
  TempTree tree;
  const std::string path = tree.path("events.db");
  FakeClock clock;
  {
    std::string error;
    auto db = SqliteDb::open(path, error);
    ASSERT_TRUE(db);
    ASSERT_TRUE(apply_pragmas(*db));
    ASSERT_TRUE(ensure_schema(*db, error));
    EventStore store(*db);
    ASSERT_GT(store.insert(sample_event(clock.wall - 20 * kDayMs)), 0);
    ASSERT_GT(store.insert(sample_event(clock.wall - 1000)), 0);
  }
  RecordQueue queue(10);
  WriterThread writer(fast_options(path), queue, clock);
  std::string error;
  ASSERT_TRUE(writer.start(error)) << error;
  queue.close();
  writer.join();
  std::string read_error;
  auto db = SqliteDb::open(path, read_error);
  EXPECT_EQ(scalar(*db, "SELECT count(*) FROM events"), 1);
}

}  // namespace
}  // namespace syssage
