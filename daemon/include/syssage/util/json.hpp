#pragma once

#include <cstddef>
#include <nlohmann/json.hpp>
#include <string>
#include <string_view>
#include <vector>

#include "syssage/types.hpp"

namespace syssage {

// Replaces invalid UTF-8 sequences with U+FFFD and control characters with a space.
[[nodiscard]] std::string sanitize_text(std::string_view text);
// sanitize_text() + truncation to at most `max_bytes` bytes on a character boundary.
[[nodiscard]] std::string truncate_text(std::string_view text, std::size_t max_bytes);
// Rounds to one decimal place.
[[nodiscard]] double round1(double value);
// Compact JSON dump that never throws on invalid UTF-8.
[[nodiscard]] std::string dump_json(const nlohmann::json& value);
[[nodiscard]] nlohmann::json proc_to_json(const ProcInfo& proc);
[[nodiscard]] nlohmann::json proc_list_to_json(const std::vector<ProcInfo>& procs,
                                               std::size_t max_items);

}  // namespace syssage
