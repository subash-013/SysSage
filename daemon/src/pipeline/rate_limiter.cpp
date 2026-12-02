#include "syssage/pipeline/rate_limiter.hpp"

namespace syssage {
namespace {
constexpr int64_t kMinuteMs = 60'000;
int64_t minute_floor_ms(int64_t ms) {
  return ms - (((ms % kMinuteMs) + kMinuteMs) % kMinuteMs);
}
}  // namespace

bool RateLimiter::allow(const std::string& unit, int64_t now_ms) {
  const int64_t minute = minute_floor_ms(now_ms);
  Bucket& bucket = buckets_[unit];
  if (bucket.minute_start_ms != minute) {
    if (bucket.dropped > 0) {
      finished_.push_back(RateLimitSummary{unit, bucket.dropped, bucket.minute_start_ms});
    }
    bucket = Bucket{minute, 0, 0};
  }
  if (bucket.allowed < limit_) {
    ++bucket.allowed;
    return true;
  }
  ++bucket.dropped;
  return false;
}

std::vector<RateLimitSummary> RateLimiter::take_summaries(int64_t now_ms) {
  const int64_t minute = minute_floor_ms(now_ms);
  for (auto it = buckets_.begin(); it != buckets_.end();) {
    Bucket& bucket = it->second;
    if (bucket.minute_start_ms < minute) {
      if (bucket.dropped > 0) {
        finished_.push_back(RateLimitSummary{it->first, bucket.dropped, bucket.minute_start_ms});
      }
      it = buckets_.erase(it);
    } else {
      ++it;
    }
  }
  std::vector<RateLimitSummary> out;
  out.swap(finished_);
  return out;
}

}  // namespace syssage
