#include "syssage/storage/writer_thread.hpp"

#include <spdlog/spdlog.h>
#include <sys/stat.h>

#include <cerrno>
#include <cstring>
#include <exception>

#include "syssage/storage/event_store.hpp"
#include "syssage/storage/metrics_store.hpp"
#include "syssage/storage/retention.hpp"
#include "syssage/storage/schema.hpp"

namespace syssage {
namespace {

// SQLite creates the database (and its -wal/-shm files) with mode 0644. WAL readers need write
// access to the -shm file, so make the files group-writable for the backend's shared group.
void relax_permissions(const std::string& db_path) {
  if (db_path == ":memory:") return;
  for (const char* suffix : {"", "-wal", "-shm"}) {
    const std::string path = db_path + suffix;
    if (::chmod(path.c_str(), 0664) != 0 && errno != ENOENT) {
      spdlog::warn("cannot chmod {}: {}", path, std::strerror(errno));
    }
  }
}

}  // namespace

WriterThread::WriterThread(WriterOptions options, RecordQueue& queue, const IClock& clock)
    : options_(std::move(options)), queue_(queue), clock_(clock) {}

WriterThread::~WriterThread() {
  queue_.close();
  join();
}

bool WriterThread::start(std::string& error) {
  auto result_future = start_promise_.get_future();
  thread_ = std::thread([this] { run(); });
  const StartResult result = result_future.get();
  if (!result.ok) {
    error = result.error;
    join();
    return false;
  }
  startup_cursor_ = result.journal_cursor;
  return true;
}

void WriterThread::join() {
  if (thread_.joinable()) thread_.join();
}

void WriterThread::write_batch(SqliteDb& db, std::vector<Record>& batch) {
  EventStore events(db);
  MetricsStore metrics(db);
  if (!db.exec("BEGIN IMMEDIATE;")) {
    spdlog::error("writer: cannot begin transaction: {}", db.last_error());
    failures_ += batch.size();
    return;
  }
  uint64_t ok_count = 0;
  uint64_t fail_count = 0;
  for (const Record& record : batch) {
    bool ok = true;
    if (const auto* event = std::get_if<Event>(&record)) {
      ok = events.insert(*event) >= 0;
    } else if (const auto* row = std::get_if<MetricsRow>(&record)) {
      ok = metrics.upsert(*row);
    } else if (const auto* meta = std::get_if<MetaUpdate>(&record)) {
      ok = set_meta(db, meta->key, meta->value);
    } else if (const auto* inventory = std::get_if<InventoryUpdate>(&record)) {
      ok = upsert_inventory(db, inventory->items);
    } else if (const auto* diagnostic = std::get_if<DiagnosticRow>(&record)) {
      ok = insert_diagnostic(db, *diagnostic);
    }
    if (ok) {
      ++ok_count;
    } else {
      ++fail_count;
      spdlog::error("writer: record insert failed: {}", db.last_error());
    }
  }
  if (!db.exec("COMMIT;")) {
    spdlog::error("writer: commit failed: {}", db.last_error());
    (void)db.exec("ROLLBACK;");
    failures_ += batch.size();
    return;
  }
  written_ += ok_count;
  failures_ += fail_count;
}

void WriterThread::run() {
  std::string error;
  auto db = SqliteDb::open(options_.db_path, error);
  if (!db || !apply_pragmas(*db) || !ensure_schema(*db, error)) {
    if (db && error.empty()) error = "cannot initialise database: " + db->last_error();
    start_promise_.set_value(StartResult{false, error, std::nullopt});
    return;
  }
  relax_permissions(options_.db_path);
  start_promise_.set_value(StartResult{true, {}, get_meta(*db, "journal_cursor")});

  try {
    Retention retention(*db, options_.events_retention_days, options_.metrics_retention_days);
    auto next_retention = std::chrono::steady_clock::now();
    std::vector<Record> batch;
    batch.reserve(options_.batch_size);
    EventStore events(*db);
    while (true) {
      if (std::chrono::steady_clock::now() >= next_retention) {
        const RetentionResult result = retention.run(clock_.wall_ms());
        spdlog::info("retention: deleted {} events, {} metric rows, {} diagnostic rows{}",
                     result.events_deleted, result.metrics_deleted, result.diagnostics_deleted,
                     result.ok ? "" : " (with errors)");
        next_retention = std::chrono::steady_clock::now() + options_.retention_interval;
      }
      batch.clear();
      (void)queue_.pop_batch(batch, options_.batch_size, options_.flush_interval);
      if (!batch.empty()) write_batch(*db, batch);

      // Space has been freed: report how many records were dropped while the queue was full.
      if (const uint64_t dropped = queue_.take_dropped(); dropped > 0) {
        Event event;
        event.ts = clock_.wall_ms();
        event.topic = Topic::kServices;
        event.severity = Severity::kWarning;
        event.source = std::string(source::kCollector);
        event.type = std::string(event_type::kCollectorError);
        event.message = std::to_string(dropped) + " records dropped (writer queue overflow)";
        event.fields_json =
            "{\"collector\":\"writer_queue\",\"dropped\":" + std::to_string(dropped) + "}";
        if (events.insert(event) < 0) {
          spdlog::error("writer: cannot record drop event: {}", db->last_error());
        }
      }
      if (queue_.finished()) break;
    }
  } catch (const std::exception& e) {
    spdlog::error("writer thread terminated by exception: {}", e.what());
  }
  spdlog::info("writer thread stopped (written={}, failures={})", written_.load(),
               failures_.load());
}

}  // namespace syssage
