#pragma once

#include <cstdint>
#include <deque>
#include <string>
#include <string_view>
#include <unordered_map>
#include <vector>

#include "syssage/types.hpp"

namespace syssage {

// Collapses runs of digits to '#', so "pid 123 failed" and "pid 456 failed" share a key.
[[nodiscard]] std::string normalize_message(std::string_view message);

// Merges duplicate events (same unit, type and normalized message) seen within a window.
// The first occurrence is held back; repeats only increment its `count`. It is released once the
// window has elapsed (drain_expired) or on drain_all (shutdown).
class Deduper {
 public:
  explicit Deduper(int64_t window_ms) : window_ms_(window_ms) {}

  // Returns true if the event was merged into a pending one (and must not be emitted itself).
  bool offer(Event event, int64_t now_ms);
  // Releases pending events whose window elapsed, oldest first.
  [[nodiscard]] std::vector<Event> drain_expired(int64_t now_ms);
  [[nodiscard]] std::vector<Event> drain_all();
  [[nodiscard]] std::size_t pending() const { return pending_.size(); }

 private:
  struct Pending {
    Event event;
    int64_t first_seen_ms;
  };
  [[nodiscard]] static std::string make_key(const Event& event);

  int64_t window_ms_;
  std::unordered_map<std::string, Pending> pending_;
  std::deque<std::string> order_;
};

}  // namespace syssage
