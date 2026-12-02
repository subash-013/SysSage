#pragma once

#include <sqlite3.h>

#include <cstdint>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <unordered_map>

namespace syssage {

enum class StepResult { kRow, kDone, kError };

// Prepared statement wrapper. Owned by (and valid only as long as) the SqliteDb that created it.
class Statement {
 public:
  explicit Statement(sqlite3_stmt* stmt) : stmt_(stmt) {}
  ~Statement();
  Statement(const Statement&) = delete;
  Statement& operator=(const Statement&) = delete;

  // Clears bindings and rewinds the statement so it can be re-used.
  void reset();

  void bind(int index, int64_t value);
  void bind(int index, double value);
  void bind(int index, std::string_view value);
  void bind_null(int index);
  void bind(int index, const std::optional<int64_t>& value);
  void bind(int index, const std::optional<double>& value);
  void bind(int index, const std::optional<std::string>& value);

  [[nodiscard]] StepResult step();
  // Steps once and returns true iff the statement completed without error.
  [[nodiscard]] bool execute();

  [[nodiscard]] int64_t column_int64(int index) const;
  [[nodiscard]] double column_double(int index) const;
  [[nodiscard]] std::string column_text(int index) const;
  [[nodiscard]] bool column_is_null(int index) const;

 private:
  sqlite3_stmt* stmt_;
};

// RAII SQLite connection with a prepared-statement cache. Not thread-safe.
class SqliteDb {
 public:
  // Opens (creating if needed) `path`; ":memory:" is supported. On failure returns nullopt.
  [[nodiscard]] static std::optional<SqliteDb> open(const std::string& path, std::string& error);

  SqliteDb(SqliteDb&&) noexcept = default;
  SqliteDb& operator=(SqliteDb&&) noexcept = default;
  SqliteDb(const SqliteDb&) = delete;
  SqliteDb& operator=(const SqliteDb&) = delete;
  ~SqliteDb() = default;

  // Runs one or more constant SQL statements (DDL / pragmas / BEGIN / COMMIT).
  [[nodiscard]] bool exec(const char* sql);
  // Returns a cached prepared statement (already reset), or nullptr on error (see last_error()).
  [[nodiscard]] Statement* prepare(const std::string& sql);

  [[nodiscard]] int64_t last_insert_rowid() const;
  [[nodiscard]] int changes() const;
  [[nodiscard]] const std::string& last_error() const { return last_error_; }

 private:
  struct Closer {
    void operator()(sqlite3* db) const;
  };
  explicit SqliteDb(sqlite3* db) : db_(db) {}

  std::unique_ptr<sqlite3, Closer> db_;
  // Declared after db_ so statements are finalized before the connection is closed.
  std::unordered_map<std::string, std::unique_ptr<Statement>> cache_;
  std::string last_error_;
};

}  // namespace syssage
