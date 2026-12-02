#include "syssage/util/json.hpp"

#include <cmath>

namespace syssage {
namespace {

// Length of the valid UTF-8 sequence starting at text[start], or 0 if invalid.
std::size_t utf8_sequence_length(std::string_view text, std::size_t start) {
  const auto byte_at = [&](std::size_t position) {
    return static_cast<unsigned char>(text[position]);
  };
  const unsigned char lead = byte_at(start);
  if (lead < 0x80) return 1;
  std::size_t sequence_length = 0;
  uint32_t code = 0;
  if (lead >= 0xC2 && lead <= 0xDF) {
    sequence_length = 2;
    code = lead & 0x1FU;
  } else if (lead >= 0xE0 && lead <= 0xEF) {
    sequence_length = 3;
    code = lead & 0x0FU;
  } else if (lead >= 0xF0 && lead <= 0xF4) {
    sequence_length = 4;
    code = lead & 0x07U;
  } else {
    return 0;
  }
  if (start + sequence_length > text.size()) return 0;
  for (std::size_t offset = 1; offset < sequence_length; ++offset) {
    const unsigned char continuation = byte_at(start + offset);
    if ((continuation & 0xC0U) != 0x80U) return 0;
    code = (code << 6U) | (continuation & 0x3FU);
  }
  if ((sequence_length == 3 && code < 0x800) ||
      (sequence_length == 4 && (code < 0x10000 || code > 0x10FFFF)) ||
      (code >= 0xD800 && code <= 0xDFFF)) {
    return 0;
  }
  return sequence_length;
}

}  // namespace

std::string sanitize_text(std::string_view text) {
  std::string sanitized;
  sanitized.reserve(text.size());
  std::size_t position = 0;
  while (position < text.size()) {
    const auto byte = static_cast<unsigned char>(text[position]);
    if (byte < 0x80) {
      sanitized.push_back((byte < 0x20 || byte == 0x7F) ? ' ' : static_cast<char>(byte));
      ++position;
      continue;
    }
    const std::size_t sequence_length = utf8_sequence_length(text, position);
    if (sequence_length == 0) {
      sanitized.append("\xEF\xBF\xBD");
      ++position;
    } else {
      sanitized.append(text.substr(position, sequence_length));
      position += sequence_length;
    }
  }
  return sanitized;
}

std::string truncate_text(std::string_view text, std::size_t max_bytes) {
  std::string clean = sanitize_text(text);
  if (clean.size() <= max_bytes) return clean;
  std::size_t cut = max_bytes;
  while (cut > 0 && (static_cast<unsigned char>(clean[cut]) & 0xC0U) == 0x80U) --cut;
  clean.resize(cut);
  return clean;
}

double round1(double value) {
  return std::round(value * 10.0) / 10.0;
}

std::string dump_json(const nlohmann::json& value) {
  return value.dump(-1, ' ', false, nlohmann::json::error_handler_t::replace);
}

nlohmann::json proc_to_json(const ProcInfo& proc) {
  return nlohmann::json{{"pid", proc.pid},
                        {"name", proc.name},
                        {"cpu_pct", round1(proc.cpu_pct)},
                        {"rss_mb", round1(proc.rss_mb)},
                        {"threads", proc.threads},
                        {"state", std::string(1, proc.state)}};
}

nlohmann::json proc_list_to_json(const std::vector<ProcInfo>& procs, std::size_t max_items) {
  auto list = nlohmann::json::array();
  for (std::size_t index = 0; index < procs.size() && index < max_items; ++index) {
    list.push_back(proc_to_json(procs[index]));
  }
  return list;
}

}  // namespace syssage
