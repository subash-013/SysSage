#include "syssage/storage/sqlite_db.hpp"

namespace syssage {

Statement::~Statement() {
  sqlite3_finalize(stmt_);
}

void Statement::reset() {
  sqlite3_reset(stmt_);
  sqlite3_clear_bindings(stmt_);
}

void Statement::bind(int index, int64_t value) {
  sqlite3_bind_int64(stmt_, index, value);
}
void Statement::bind(int index, double value) {
  sqlite3_bind_double(stmt_, index, value);
}
void Statement::bind(int index, std::string_view value) {
  sqlite3_bind_text64(stmt_, index, value.data(), static_cast<sqlite3_uint64>(value.size()),
                      SQLITE_TRANSIENT, SQLITE_UTF8);
}
void Statement::bind_null(int index) {
  sqlite3_bind_null(stmt_, index);
}
void Statement::bind(int index, const std::optional<int64_t>& value) {
  value ? bind(index, *value) : bind_null(index);
}
void Statement::bind(int index, const std::optional<double>& value) {
  value ? bind(index, *value) : bind_null(index);
}
void Statement::bind(int index, const std::optional<std::string>& value) {
  value ? bind(index, std::string_view(*value)) : bind_null(index);
}

StepResult Statement::step() {
  const int rc = sqlite3_step(stmt_);
  if (rc == SQLITE_ROW) return StepResult::kRow;
  if (rc == SQLITE_DONE) return StepResult::kDone;
  return StepResult::kError;
}

bool Statement::execute() {
  const StepResult result = step();
  sqlite3_reset(stmt_);
  return result != StepResult::kError;
}

int64_t Statement::column_int64(int index) const {
  return sqlite3_column_int64(stmt_, index);
}
double Statement::column_double(int index) const {
  return sqlite3_column_double(stmt_, index);
}
std::string Statement::column_text(int index) const {
  const auto* text = reinterpret_cast<const char*>(sqlite3_column_text(stmt_, index));
  if (text == nullptr) return {};
  return std::string(text, static_cast<std::size_t>(sqlite3_column_bytes(stmt_, index)));
}
bool Statement::column_is_null(int index) const {
  return sqlite3_column_type(stmt_, index) == SQLITE_NULL;
}

void SqliteDb::Closer::operator()(sqlite3* db) const {
  sqlite3_close(db);
}

std::optional<SqliteDb> SqliteDb::open(const std::string& path, std::string& error) {
  sqlite3* raw = nullptr;
  const int rc =
      sqlite3_open_v2(path.c_str(), &raw,
                      SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE | SQLITE_OPEN_FULLMUTEX, nullptr);
  if (rc != SQLITE_OK) {
    error = std::string("cannot open database '") + path +
            "': " + (raw != nullptr ? sqlite3_errmsg(raw) : sqlite3_errstr(rc));
    if (raw != nullptr) sqlite3_close(raw);
    return std::nullopt;
  }
  return SqliteDb(raw);
}

bool SqliteDb::exec(const char* sql) {
  char* message = nullptr;
  const int rc = sqlite3_exec(db_.get(), sql, nullptr, nullptr, &message);
  if (rc != SQLITE_OK) {
    last_error_ = message != nullptr ? message : sqlite3_errstr(rc);
    sqlite3_free(message);
    return false;
  }
  return true;
}

Statement* SqliteDb::prepare(const std::string& sql) {
  const auto it = cache_.find(sql);
  if (it != cache_.end()) {
    it->second->reset();
    return it->second.get();
  }
  sqlite3_stmt* stmt = nullptr;
  const int rc =
      sqlite3_prepare_v2(db_.get(), sql.c_str(), static_cast<int>(sql.size()), &stmt, nullptr);
  if (rc != SQLITE_OK) {
    last_error_ = sqlite3_errmsg(db_.get());
    return nullptr;
  }
  auto inserted = cache_.emplace(sql, std::make_unique<Statement>(stmt));
  return inserted.first->second.get();
}

int64_t SqliteDb::last_insert_rowid() const {
  return sqlite3_last_insert_rowid(db_.get());
}
int SqliteDb::changes() const {
  return sqlite3_changes(db_.get());
}

}  // namespace syssage
