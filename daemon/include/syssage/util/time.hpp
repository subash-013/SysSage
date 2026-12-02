#pragma once

#include <cstdint>
#include <string>

namespace syssage {

// Time source injected into collectors and pipeline components so tests can control it.
class IClock {
 public:
  virtual ~IClock() = default;
  // Wall clock, epoch milliseconds (UTC).
  [[nodiscard]] virtual int64_t wall_ms() const = 0;
  // Monotonic milliseconds, used for rate/delta computations.
  [[nodiscard]] virtual int64_t mono_ms() const = 0;
};

class SystemClock final : public IClock {
 public:
  [[nodiscard]] int64_t wall_ms() const override;
  [[nodiscard]] int64_t mono_ms() const override;
};

// Epoch milliseconds -> epoch seconds floored to the minute.
[[nodiscard]] int64_t floor_to_minute_s(int64_t ms);
// "HH:MM:SS" in UTC.
[[nodiscard]] std::string format_hms_utc(int64_t ms);
// "YYYY-MM-DDTHH:MM:SSZ" in UTC.
[[nodiscard]] std::string format_iso8601_utc(int64_t ms);

}  // namespace syssage
