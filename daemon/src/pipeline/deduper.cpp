#include "syssage/pipeline/deduper.hpp"

#include <cctype>

namespace syssage {

std::string normalize_message(std::string_view message) {
  std::string out;
  out.reserve(message.size());
  bool in_digits = false;
  for (const char c : message) {
    if (std::isdigit(static_cast<unsigned char>(c)) != 0) {
      if (!in_digits) out.push_back('#');
      in_digits = true;
    } else {
      out.push_back(c);
      in_digits = false;
    }
  }
  return out;
}

std::string Deduper::make_key(const Event& event) {
  std::string key = event.unit.value_or("");
  key.push_back('\x1f');
  key += event.type;
  key.push_back('\x1f');
  key += normalize_message(event.message);
  return key;
}

bool Deduper::offer(Event event, int64_t now_ms) {
  std::string key = make_key(event);
  const auto it = pending_.find(key);
  if (it != pending_.end()) {
    it->second.event.count += event.count;
    return true;
  }
  order_.push_back(key);
  pending_.emplace(std::move(key), Pending{std::move(event), now_ms});
  return false;
}

std::vector<Event> Deduper::drain_expired(int64_t now_ms) {
  std::vector<Event> released;
  while (!order_.empty()) {
    const auto it = pending_.find(order_.front());
    if (it != pending_.end() && now_ms - it->second.first_seen_ms < window_ms_) break;
    if (it != pending_.end()) {
      released.push_back(std::move(it->second.event));
      pending_.erase(it);
    }
    order_.pop_front();
  }
  return released;
}

std::vector<Event> Deduper::drain_all() {
  std::vector<Event> released;
  for (const std::string& key : order_) {
    const auto it = pending_.find(key);
    if (it != pending_.end()) released.push_back(std::move(it->second.event));
  }
  pending_.clear();
  order_.clear();
  return released;
}

}  // namespace syssage
