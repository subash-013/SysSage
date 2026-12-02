#include <gtest/gtest.h>

#include "syssage/daemon.hpp"
#include "syssage/util/json.hpp"
#include "test_support.hpp"

namespace syssage {
namespace {

using testing::FakeClock;

constexpr int64_t kT0 = 1'761'882'000'000;

MetricSample cpumem(int i, double cpu) {
  MetricSample s;
  s.ts_ms = kT0 + i * 5000;
  s.cpu_pct = cpu;
  s.mem = MemSample{8000, 4000, 50, 0};
  s.load = LoadSample{1, 1, 1};
  return s;
}

std::vector<Record> drain(RecordQueue& queue) {
  std::vector<Record> out;
  while (queue.pop_batch(out, 1000, std::chrono::milliseconds(1)) > 0) {
  }
  return out;
}

template <typename T>
std::vector<T> of_type(const std::vector<Record>& records) {
  std::vector<T> out;
  for (const Record& r : records) {
    if (const auto* v = std::get_if<T>(&r)) out.push_back(*v);
  }
  return out;
}

TEST(RecordRouter, EmitsMinuteRowWhenMinuteChanges) {
  Config config;
  RecordQueue queue(100);
  FakeClock clock;
  RecordRouter router(config, queue, clock);
  for (int i = 1; i <= 11; ++i) router.on_sample(cpumem(i, 10));  // 5..55 s
  EXPECT_TRUE(of_type<MetricsRow>(drain(queue)).empty());
  router.on_sample(cpumem(12, 10));  // 60 s: next minute
  const auto rows = of_type<MetricsRow>(drain(queue));
  ASSERT_EQ(rows.size(), 1U);
  EXPECT_EQ(rows[0].ts_minute, kT0 / 1000);
  EXPECT_EQ(rows[0].samples, 11);
  router.flush_aggregator();
  const auto partial = of_type<MetricsRow>(drain(queue));
  ASSERT_EQ(partial.size(), 1U);
  EXPECT_EQ(partial[0].samples, 1);
}

TEST(RecordRouter, SustainedCpuProducesTriggerEventWithContext) {
  Config config;
  RecordQueue queue(100);
  FakeClock clock;
  RecordRouter router(config, queue, clock);

  Event log;
  log.ts = kT0;
  log.source = "journald";
  log.unit = "stress.service";
  log.message = "worker started";
  router.on_event(log);

  for (int i = 0; i < 6; ++i) router.on_sample(cpumem(i, 97));
  const auto events = of_type<Event>(drain(queue));
  ASSERT_EQ(events.size(), 2U);
  const Event& trigger = events[1];
  EXPECT_EQ(trigger.type, event_type::kCpuHigh);
  ASSERT_TRUE(trigger.context_json);
  const auto context = nlohmann::json::parse(*trigger.context_json);
  EXPECT_EQ(context["memory"]["total_mb"], 8000);
  EXPECT_EQ(context["recent_logs"][0], "03:40:00 stress.service: worker started");
}

TEST(RecordRouter, OomAndServiceFailedEventsGetContextOthersDoNot) {
  Config config;
  RecordQueue queue(100);
  FakeClock clock;
  RecordRouter router(config, queue, clock);
  router.on_sample(cpumem(0, 5));
  Event oom;
  oom.type = std::string(event_type::kOomKill);
  oom.message = "killed";
  Event plain;
  plain.type = std::string(event_type::kLog);
  plain.message = "hello";
  router.on_event(oom);
  router.on_event(plain);
  const auto events = of_type<Event>(drain(queue));
  ASSERT_EQ(events.size(), 2U);
  EXPECT_TRUE(events[0].context_json);
  EXPECT_FALSE(events[1].context_json);
}

TEST(RecordRouter, OnlyInfoEventsAreDroppedUnderBackpressure) {
  Config config;
  RecordQueue queue(2);
  FakeClock clock;
  RecordRouter router(config, queue, clock);
  Event error;
  error.severity = Severity::kError;
  error.message = "important";
  router.on_event(error);
  for (int i = 0; i < 5; ++i) {
    Event info;
    info.severity = Severity::kInfo;
    info.message = "noise " + std::to_string(i);
    router.on_event(info);
  }
  EXPECT_EQ(queue.total_dropped(), 4U);
  const auto events = of_type<Event>(drain(queue));
  ASSERT_EQ(events.size(), 2U);
  EXPECT_EQ(events[0].message, "important");
  EXPECT_EQ(events[1].message, "noise 4");
}

}  // namespace
}  // namespace syssage
