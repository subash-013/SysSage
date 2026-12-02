#include "syssage/pipeline/trigger_engine.hpp"

#include <gtest/gtest.h>

#include <map>

namespace syssage {
namespace {

constexpr int64_t kT0 = 1'761'882'000'000;
constexpr int64_t kStep = 5000;

MetricSample cpu_sample(int i, double cpu) {
  MetricSample s;
  s.ts_ms = kT0 + i * kStep;
  s.cpu_pct = cpu;
  return s;
}

MetricSample mem_sample(int i, double total_mb, double avail_mb) {
  MetricSample s;
  s.ts_ms = kT0 + i * kStep;
  s.mem = MemSample{total_mb, avail_mb, 100.0 * (1 - avail_mb / total_mb), 0};
  return s;
}

MetricSample psi_sample(int i, std::optional<double> cpu, std::optional<double> mem,
                        std::optional<double> io) {
  MetricSample s;
  s.ts_ms = kT0 + i * kStep;
  s.psi = PsiSample{cpu, mem, std::nullopt, io, std::nullopt};
  return s;
}

MetricSample disk_sample(int i, std::vector<MountUsage> mounts) {
  MetricSample s;
  s.ts_ms = kT0 + i * kStep;
  DiskUsageSample usage;
  usage.mounts = std::move(mounts);
  for (const auto& m : usage.mounts) {
    if (m.used_pct >= usage.max_used_pct) {
      usage.max_used_pct = m.used_pct;
      usage.fullest_mount = m.mount;
    }
  }
  s.disk_usage = usage;
  return s;
}

class TriggerTest : public ::testing::Test {
 protected:
  TriggerTest() : engine(config, 5, snapshot) {}

  // Feeds samples and returns the total number of events fired.
  size_t feed(const MetricSample& sample) {
    snapshot.on_sample(sample);
    return engine.on_sample(sample).size();
  }

  TriggersConfig config;
  SnapshotBuilder snapshot;
  TriggerEngine engine;
};

TEST_F(TriggerTest, CpuHighNeedsConsecutiveSamples) {
  for (int i = 0; i < 5; ++i) EXPECT_EQ(feed(cpu_sample(i, 95)), 0U) << i;
  EXPECT_EQ(feed(cpu_sample(5, 95)), 1U);  // 6th consecutive sample
}

TEST_F(TriggerTest, CpuHighEventContent) {
  snapshot.on_sample([] {
    MetricSample s;
    ProcessSample p;
    p.top_cpu = {ProcInfo{7, "stress-ng", 99.0, 12.0, 4, 'R'}};
    s.procs = p;
    return s;
  }());
  std::vector<Event> events;
  for (int i = 0; i < 6; ++i) events = engine.on_sample(cpu_sample(i, 95.25));
  ASSERT_EQ(events.size(), 1U);
  const Event& e = events[0];
  EXPECT_EQ(e.type, event_type::kCpuHigh);
  EXPECT_EQ(e.topic, Topic::kCpu);
  EXPECT_EQ(e.source, source::kTrigger);
  EXPECT_EQ(e.severity, Severity::kWarning);
  EXPECT_EQ(e.ts, kT0 + 5 * kStep);
  EXPECT_NE(e.message.find("95.2%"), std::string::npos) << e.message;
  EXPECT_NE(e.message.find("30 s"), std::string::npos) << e.message;
  ASSERT_TRUE(e.context_json);
  EXPECT_NE(e.context_json->find("stress-ng"), std::string::npos);
  ASSERT_TRUE(e.fields_json);
  EXPECT_NE(e.fields_json->find("\"trigger\":\"cpu_high\""), std::string::npos);
}

TEST_F(TriggerTest, InterruptedStreakResetsTheCounter) {
  for (int i = 0; i < 5; ++i) EXPECT_EQ(feed(cpu_sample(i, 95)), 0U);
  EXPECT_EQ(feed(cpu_sample(5, 10)), 0U);
  for (int i = 6; i < 11; ++i) EXPECT_EQ(feed(cpu_sample(i, 95)), 0U);
  EXPECT_EQ(feed(cpu_sample(11, 95)), 1U);
}

TEST_F(TriggerTest, ThresholdIsInclusiveForCpu) {
  size_t fired = 0;
  for (int i = 0; i < 6; ++i) fired += feed(cpu_sample(i, 90.0));
  EXPECT_EQ(fired, 1U);
}

TEST_F(TriggerTest, HysteresisPreventsRefiringWhileConditionPersists) {
  size_t fired = 0;
  // 400 s of continuous high CPU: well beyond the 300 s cooldown, but never cleared.
  for (int i = 0; i < 80; ++i) fired += feed(cpu_sample(i, 99));
  EXPECT_EQ(fired, 1U);
}

TEST_F(TriggerTest, CooldownSuppressesRefireAfterRearm) {
  config.cooldown_s = 100;
  TriggerEngine local(config, 5, snapshot);
  const auto run = [&](int from, int to, double cpu) {
    size_t fired = 0;
    for (int i = from; i < to; ++i) fired += local.on_sample(cpu_sample(i, cpu)).size();
    return fired;
  };
  EXPECT_EQ(run(0, 6, 99), 1U);    // fires at t=25 s
  EXPECT_EQ(run(6, 7, 5), 0U);     // cleared: re-armed
  EXPECT_EQ(run(7, 14, 99), 0U);   // 6+ consecutive samples but still inside the cooldown
  EXPECT_EQ(run(14, 24, 99), 0U);  // t=70..115 s
  EXPECT_EQ(run(24, 26, 99), 1U);  // t=125 s: cooldown elapsed (>=100 s since 25 s) -> fires
}

TEST_F(TriggerTest, RefiresAfterClearOnceCooldownElapsed) {
  config.cooldown_s = 10;
  TriggerEngine local(config, 5, snapshot);
  size_t fired = 0;
  for (int i = 0; i < 6; ++i) fired += local.on_sample(cpu_sample(i, 99)).size();
  EXPECT_EQ(fired, 1U);
  (void)local.on_sample(cpu_sample(6, 1));
  for (int i = 7; i < 13; ++i) fired += local.on_sample(cpu_sample(i, 99)).size();
  EXPECT_EQ(fired, 2U);
}

TEST_F(TriggerTest, SamplesWithoutCpuDoNotBreakTheStreak) {
  for (int i = 0; i < 3; ++i) EXPECT_EQ(feed(cpu_sample(i, 95)), 0U);
  MetricSample other;  // e.g. a PSI-only sample in between
  other.ts_ms = kT0 + 3 * kStep;
  other.psi = PsiSample{};
  EXPECT_EQ(feed(other), 0U);
  for (int i = 3; i < 5; ++i) EXPECT_EQ(feed(cpu_sample(i, 95)), 0U);
  EXPECT_EQ(feed(cpu_sample(5, 95)), 1U);
}

TEST_F(TriggerTest, MemoryLowMessageAndThreshold) {
  EXPECT_EQ(feed(mem_sample(0, 8000, 390)), 0U);
  EXPECT_EQ(feed(mem_sample(1, 8000, 390)), 0U);
  std::vector<Event> events = engine.on_sample(mem_sample(2, 8000, 390));
  ASSERT_EQ(events.size(), 1U);
  EXPECT_EQ(events[0].type, event_type::kMemoryLow);
  EXPECT_EQ(events[0].topic, Topic::kMemory);
  EXPECT_EQ(events[0].severity, Severity::kError);
  EXPECT_EQ(events[0].message,
            "Memory pressure: 7.4 GB of 7.8 GB used, MemAvailable 4.9% for 15 s");
  EXPECT_TRUE(events[0].context_json);
}

TEST_F(TriggerTest, MemoryLowBoundaries) {
  size_t fired = 0;
  for (int i = 0; i < 5; ++i) fired += feed(mem_sample(i, 1000, 101));  // 10.1% > 10%
  EXPECT_EQ(fired, 0U);
  for (int i = 5; i < 8; ++i) fired += feed(mem_sample(i, 1000, 100));  // exactly 10%
  EXPECT_EQ(fired, 1U);
}

TEST_F(TriggerTest, PressureFiresPerResourceWithRightTopic) {
  size_t fired = 0;
  std::vector<Event> all;
  for (int i = 0; i < 3; ++i) {
    auto events = engine.on_sample(psi_sample(i, 50.0, 25.0, 45.0));
    all.insert(all.end(), events.begin(), events.end());
  }
  fired = all.size();
  ASSERT_EQ(fired, 3U);
  std::map<Topic, std::string> by_topic;
  for (const Event& e : all) {
    EXPECT_EQ(e.type, event_type::kPressureHigh);
    by_topic[e.topic] = e.message;
  }
  EXPECT_EQ(by_topic.size(), 3U);
  EXPECT_NE(by_topic[Topic::kCpu].find("CPU pressure"), std::string::npos);
  EXPECT_NE(by_topic[Topic::kMemory].find("Memory pressure"), std::string::npos);
  EXPECT_NE(by_topic[Topic::kDisk].find("I/O pressure"), std::string::npos);
}

TEST_F(TriggerTest, PressureStrictlyAboveThresholdAndNullValuesSkipped) {
  size_t fired = 0;
  for (int i = 0; i < 6; ++i) {
    fired += engine.on_sample(psi_sample(i, 40.0, std::nullopt, std::nullopt)).size();
  }
  EXPECT_EQ(fired, 0U);  // exactly at the threshold is not "above"
}

TEST_F(TriggerTest, DiskSpaceFiresImmediatelyWithPerMountCooldown) {
  EXPECT_EQ(feed(disk_sample(0, {{"/", 50.0}, {"/data", 80.0}})), 0U);
  auto events = engine.on_sample(disk_sample(1, {{"/", 91.0}, {"/data", 80.0}}));
  ASSERT_EQ(events.size(), 1U);
  EXPECT_EQ(events[0].type, event_type::kDiskSpaceHigh);
  EXPECT_EQ(events[0].topic, Topic::kDisk);
  EXPECT_EQ(events[0].severity, Severity::kWarning);
  EXPECT_NE(events[0].message.find("/ is 91.0% full"), std::string::npos) << events[0].message;
  EXPECT_NE(events[0].fields_json->find("\"mount\":\"/\""), std::string::npos);

  // Still full: no re-fire (hysteresis). Clear and fill again within 3600 s: cooldown holds.
  EXPECT_EQ(engine.on_sample(disk_sample(2, {{"/", 92.0}})).size(), 0U);
  EXPECT_EQ(engine.on_sample(disk_sample(3, {{"/", 10.0}})).size(), 0U);
  EXPECT_EQ(engine.on_sample(disk_sample(4, {{"/", 99.0}})).size(), 0U);
  // A different mount is tracked independently.
  EXPECT_EQ(engine.on_sample(disk_sample(5, {{"/data", 97.0}})).size(), 1U);
}

TEST_F(TriggerTest, DiskSpaceRefiresAfterLongCooldown) {
  EXPECT_EQ(feed(disk_sample(0, {{"/", 95.0}})), 1U);
  EXPECT_EQ(feed(disk_sample(1, {{"/", 10.0}})), 0U);
  MetricSample later = disk_sample(0, {{"/", 96.0}});
  later.ts_ms = kT0 + 3601 * 1000;
  EXPECT_EQ(feed(later), 1U);
}

TEST_F(TriggerTest, EnrichAttachesContextOnlyToTriggerTypes) {
  Event oom;
  oom.type = std::string(event_type::kOomKill);
  Event failed;
  failed.type = std::string(event_type::kServiceFailed);
  Event plain;
  plain.type = std::string(event_type::kLog);
  engine.enrich(oom, kT0);
  engine.enrich(failed, kT0);
  engine.enrich(plain, kT0);
  ASSERT_TRUE(oom.context_json);
  EXPECT_NE(oom.context_json->find("\"captured_at\":" + std::to_string(kT0)), std::string::npos);
  EXPECT_TRUE(failed.context_json);
  EXPECT_FALSE(plain.context_json);
}

}  // namespace
}  // namespace syssage
