#include <gtest/gtest.h>

#include "syssage/pipeline/deduper.hpp"
#include "syssage/pipeline/rate_limiter.hpp"

namespace syssage {
namespace {

Event make_event(std::string unit, std::string type, std::string message) {
  Event e;
  e.unit = std::move(unit);
  e.type = std::move(type);
  e.message = std::move(message);
  return e;
}

TEST(Deduper, NormalizeCollapsesDigitRuns) {
  EXPECT_EQ(normalize_message("pid 123 failed at 10:45:03"), "pid # failed at #:#:#");
  EXPECT_EQ(normalize_message("no digits"), "no digits");
  EXPECT_EQ(normalize_message("a1b22c333"), "a#b#c#");
  EXPECT_EQ(normalize_message(""), "");
}

TEST(Deduper, MergesDuplicatesAndKeepsFirstMessage) {
  Deduper dedup(10'000);
  EXPECT_FALSE(dedup.offer(make_event("u", "log", "error code 1"), 0));
  EXPECT_TRUE(dedup.offer(make_event("u", "log", "error code 2"), 1000));
  EXPECT_TRUE(dedup.offer(make_event("u", "log", "error code 99"), 2000));
  EXPECT_EQ(dedup.pending(), 1U);
  EXPECT_TRUE(dedup.drain_expired(9'999).empty());
  const auto released = dedup.drain_expired(10'000);
  ASSERT_EQ(released.size(), 1U);
  EXPECT_EQ(released[0].count, 3);
  EXPECT_EQ(released[0].message, "error code 1");
  EXPECT_EQ(dedup.pending(), 0U);
}

TEST(Deduper, KeyIncludesUnitAndType) {
  Deduper dedup(1000);
  EXPECT_FALSE(dedup.offer(make_event("a", "log", "m"), 0));
  EXPECT_FALSE(dedup.offer(make_event("b", "log", "m"), 0));
  EXPECT_FALSE(dedup.offer(make_event("a", "service_failed", "m"), 0));
  Event no_unit = make_event("", "log", "m");
  no_unit.unit.reset();
  EXPECT_FALSE(dedup.offer(no_unit, 0));
  EXPECT_TRUE(dedup.offer(no_unit, 1));
  EXPECT_EQ(dedup.pending(), 4U);
}

TEST(Deduper, ExpiredWindowStartsFreshEvent) {
  Deduper dedup(1000);
  EXPECT_FALSE(dedup.offer(make_event("u", "log", "m 1"), 0));
  ASSERT_EQ(dedup.drain_expired(1500).size(), 1U);
  EXPECT_FALSE(dedup.offer(make_event("u", "log", "m 2"), 2000));  // new window
  const auto released = dedup.drain_expired(3000);
  ASSERT_EQ(released.size(), 1U);
  EXPECT_EQ(released[0].count, 1);
}

TEST(Deduper, ReleasesOldestFirstAndDrainAllFlushesEverything) {
  Deduper dedup(1000);
  (void)dedup.offer(make_event("u", "log", "first"), 0);
  (void)dedup.offer(make_event("u", "log", "second"), 500);
  const auto first = dedup.drain_expired(1000);
  ASSERT_EQ(first.size(), 1U);
  EXPECT_EQ(first[0].message, "first");
  const auto rest = dedup.drain_all();
  ASSERT_EQ(rest.size(), 1U);
  EXPECT_EQ(rest[0].message, "second");
  EXPECT_TRUE(dedup.drain_all().empty());
}

TEST(Deduper, ZeroWindowReleasesImmediately) {
  Deduper dedup(0);
  EXPECT_FALSE(dedup.offer(make_event("u", "log", "m"), 5));
  EXPECT_EQ(dedup.drain_expired(5).size(), 1U);
}

constexpr int64_t kMin = 1'761'882'000'000;  // minute boundary

TEST(RateLimiter, AllowsUpToLimitPerUnitPerMinute) {
  RateLimiter limiter(3);
  for (int i = 0; i < 3; ++i) EXPECT_TRUE(limiter.allow("a.service", kMin + i * 1000));
  EXPECT_FALSE(limiter.allow("a.service", kMin + 4000));
  EXPECT_FALSE(limiter.allow("a.service", kMin + 5000));
  EXPECT_TRUE(limiter.allow("b.service", kMin + 5000));  // other units unaffected
}

TEST(RateLimiter, BudgetResetsInNextMinuteAndSummaryReportedOnce) {
  RateLimiter limiter(2);
  EXPECT_TRUE(limiter.allow("a", kMin));
  EXPECT_TRUE(limiter.allow("a", kMin + 1000));
  EXPECT_FALSE(limiter.allow("a", kMin + 2000));
  EXPECT_FALSE(limiter.allow("a", kMin + 3000));
  EXPECT_FALSE(limiter.allow("a", kMin + 4000));

  EXPECT_TRUE(limiter.take_summaries(kMin + 30'000).empty());  // minute still running
  auto summaries = limiter.take_summaries(kMin + 60'000);
  ASSERT_EQ(summaries.size(), 1U);
  EXPECT_EQ(summaries[0].unit, "a");
  EXPECT_EQ(summaries[0].dropped, 3);
  EXPECT_EQ(summaries[0].minute_start_ms, kMin);
  EXPECT_TRUE(limiter.take_summaries(kMin + 61'000).empty());  // reported once

  EXPECT_TRUE(limiter.allow("a", kMin + 62'000));  // fresh budget
}

TEST(RateLimiter, SummaryAlsoProducedWhenNextRecordArrivesBeforeHousekeeping) {
  RateLimiter limiter(1);
  EXPECT_TRUE(limiter.allow("a", kMin));
  EXPECT_FALSE(limiter.allow("a", kMin + 1000));
  EXPECT_TRUE(limiter.allow("a", kMin + 61'000));  // rolls the bucket over
  const auto summaries = limiter.take_summaries(kMin + 61'500);
  ASSERT_EQ(summaries.size(), 1U);
  EXPECT_EQ(summaries[0].dropped, 1);
}

TEST(RateLimiter, UnitsWithoutDropsProduceNoSummary) {
  RateLimiter limiter(5);
  EXPECT_TRUE(limiter.allow("a", kMin));
  EXPECT_TRUE(limiter.take_summaries(kMin + 120'000).empty());
}

}  // namespace
}  // namespace syssage
