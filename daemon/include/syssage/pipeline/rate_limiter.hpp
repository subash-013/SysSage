#pragma once

#include <cstdint>
#include <string>
#include <unordered_map>
#include <vector>

namespace syssage {

struct RateLimitSummary {
  std::string unit;
  int64_t dropped = 0;
  int64_t minute_start_ms = 0;
};

// Allows at most `limit_per_min` records per unit per wall-clock minute; counts the rest.
class RateLimiter {
 public:
  explicit RateLimiter(int limit_per_min) : limit_(limit_per_min) {}

  // True if the record may pass; false if it must be dropped (and is counted).
  bool allow(const std::string& unit, int64_t now_ms);
  // Summaries (one per unit) for minutes that have ended and had drops; each is reported once.
  [[nodiscard]] std::vector<RateLimitSummary> take_summaries(int64_t now_ms);

 private:
  struct Bucket {
    int64_t minute_start_ms = 0;
    int allowed = 0;
    int64_t dropped = 0;
  };
  std::unordered_map<std::string, Bucket> buckets_;
  std::vector<RateLimitSummary> finished_;
  int limit_;
};

}  // namespace syssage
