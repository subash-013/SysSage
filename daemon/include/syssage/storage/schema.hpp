#pragma once

#include <optional>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include "syssage/storage/sqlite_db.hpp"
#include "syssage/types.hpp"

namespace syssage {

inline constexpr int kSchemaVersion = 2;

// Applies the pragmas of spec section 5.1 (WAL, synchronous=NORMAL, busy_timeout, foreign_keys).
[[nodiscard]] bool apply_pragmas(SqliteDb& db);
// Creates/migrates the schema (section 5.2) and records schema_meta.schema_version.
// Fails if the database was created by a newer schema version.
[[nodiscard]] bool ensure_schema(SqliteDb& db, std::string& error);

[[nodiscard]] bool set_meta(SqliteDb& db, std::string_view key, std::string_view value);
[[nodiscard]] std::optional<std::string> get_meta(SqliteDb& db, std::string_view key);
[[nodiscard]] bool upsert_inventory(SqliteDb& db,
                                    const std::vector<std::pair<std::string, std::string>>& items);
[[nodiscard]] bool insert_diagnostic(SqliteDb& db, const DiagnosticRow& row);

}  // namespace syssage
