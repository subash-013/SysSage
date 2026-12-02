#include "syssage/util/time.hpp"

#include <time.h>

#include <chrono>
#include <cstdio>

namespace syssage {
namespace {

std::tm to_utc_tm(int64_t ms) {
  const time_t secs = static_cast<time_t>(ms >= 0 ? ms / 1000 : -((-ms + 999) / 1000));
  std::tm tm_utc{};
  gmtime_r(&secs, &tm_utc);
  return tm_utc;
}

}  // namespace

int64_t SystemClock::wall_ms() const {
  using namespace std::chrono;
  return duration_cast<milliseconds>(system_clock::now().time_since_epoch()).count();
}

int64_t SystemClock::mono_ms() const {
  using namespace std::chrono;
  return duration_cast<milliseconds>(steady_clock::now().time_since_epoch()).count();
}

int64_t floor_to_minute_s(int64_t ms) {
  int64_t secs = ms / 1000;
  if (ms < 0 && ms % 1000 != 0) --secs;
  int64_t minute = secs / 60;
  if (secs < 0 && secs % 60 != 0) --minute;
  return minute * 60;
}

std::string format_hms_utc(int64_t ms) {
  const std::tm tm_utc = to_utc_tm(ms);
  char buf[32];
  std::snprintf(buf, sizeof(buf), "%02d:%02d:%02d", tm_utc.tm_hour, tm_utc.tm_min, tm_utc.tm_sec);
  return buf;
}

std::string format_iso8601_utc(int64_t ms) {
  const std::tm tm_utc = to_utc_tm(ms);
  char buf[64];
  std::snprintf(buf, sizeof(buf), "%04d-%02d-%02dT%02d:%02d:%02dZ", tm_utc.tm_year + 1900,
                tm_utc.tm_mon + 1, tm_utc.tm_mday, tm_utc.tm_hour, tm_utc.tm_min, tm_utc.tm_sec);
  return buf;
}

}  // namespace syssage
