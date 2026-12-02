#pragma once

#include <atomic>
#include <chrono>
#include <cstdint>
#include <future>
#include <optional>
#include <string>
#include <thread>
#include <utility>
#include <variant>
#include <vector>

#include "syssage/storage/sqlite_db.hpp"
#include "syssage/types.hpp"
#include "syssage/util/bounded_queue.hpp"
#include "syssage/util/time.hpp"

namespace syssage {

struct MetaUpdate {
  std::string key;
  std::string value;
};

struct InventoryUpdate {
  std::vector<std::pair<std::string, std::string>> items;
};

using Record = std::variant<Event, MetricsRow, MetaUpdate, InventoryUpdate, DiagnosticRow>;
using RecordQueue = BoundedQueue<Record>;

struct WriterOptions {
  std::string db_path;
  int events_retention_days = 14;
  int metrics_retention_days = 30;
  std::size_t batch_size = 100;
  std::chrono::milliseconds flush_interval{1000};
  std::chrono::seconds retention_interval{3600};
};

// Owns the SQLite connection (single writer). Drains `queue` in batched transactions.
class WriterThread {
 public:
  WriterThread(WriterOptions options, RecordQueue& queue, const IClock& clock);
  ~WriterThread();
  WriterThread(const WriterThread&) = delete;
  WriterThread& operator=(const WriterThread&) = delete;

  // Starts the thread and blocks until the database is open and the schema is ready.
  [[nodiscard]] bool start(std::string& error);
  // Waits for the thread to finish; call after closing the queue.
  void join();

  // schema_meta.journal_cursor as found at startup (valid after a successful start()).
  [[nodiscard]] const std::optional<std::string>& startup_journal_cursor() const {
    return startup_cursor_;
  }
  [[nodiscard]] uint64_t records_written() const { return written_.load(); }
  [[nodiscard]] uint64_t write_failures() const { return failures_.load(); }

 private:
  void run();
  void write_batch(SqliteDb& db, std::vector<Record>& batch);

  WriterOptions options_;
  RecordQueue& queue_;
  const IClock& clock_;
  std::thread thread_;
  std::optional<std::string> startup_cursor_;
  std::atomic<uint64_t> written_{0};
  std::atomic<uint64_t> failures_{0};
  struct StartResult {
    bool ok = false;
    std::string error;
    std::optional<std::string> journal_cursor;
  };
  std::promise<StartResult> start_promise_;
};

}  // namespace syssage
