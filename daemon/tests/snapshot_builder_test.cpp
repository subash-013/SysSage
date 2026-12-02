#include "syssage/pipeline/snapshot_builder.hpp"

#include <gtest/gtest.h>

#include "syssage/util/json.hpp"

namespace syssage {
namespace {

using nlohmann::json;
constexpr int64_t kNow = 1'761'882'123'456;

Event log_event(int64_t ts, std::optional<std::string> unit, std::string message,
                Topic topic = Topic::kServices) {
  Event e;
  e.ts = ts;
  e.topic = topic;
  e.unit = std::move(unit);
  e.source = "journald";
  e.message = std::move(message);
  return e;
}

TEST(SnapshotBuilder, EmptySnapshotHasAllKeys) {
  SnapshotBuilder builder;
  const json doc = json::parse(builder.build(kNow));
  EXPECT_EQ(doc["captured_at"], kNow);
  EXPECT_TRUE(doc["top_cpu"].is_array());
  EXPECT_TRUE(doc["top_mem"].is_array());
  EXPECT_TRUE(doc["psi"]["cpu_some"].is_null());
  EXPECT_TRUE(doc["memory"].is_null());
  EXPECT_TRUE(doc["load"].is_null());
  EXPECT_TRUE(doc["disk"]["util_pct"].is_null());
  EXPECT_TRUE(doc["net"].is_null());
  EXPECT_TRUE(doc["failed_units"].empty());
  EXPECT_TRUE(doc["recent_logs"].empty());
}

TEST(SnapshotBuilder, ReflectsLatestSamples) {
  SnapshotBuilder builder;
  MetricSample s;
  ProcessSample procs;
  procs.top_cpu = {ProcInfo{4211, "java", 87.24, 6120.44, 42, 'R'}};
  procs.top_mem = {ProcInfo{4211, "java", 87.24, 6120.44, 42, 'R'}};
  s.procs = procs;
  s.psi = PsiSample{12.1, 31.4, 8.2, 2.0, 0.4};
  s.mem = MemSample{7900, 390, 95.1, 812};
  s.load = LoadSample{6.2, 4.1, 2.0};
  s.disk_io = DiskIoSample{120, 90500, 97};
  s.disk_usage = DiskUsageSample{{{"/", 71}}, 71, "/"};
  s.net = NetSample{50, 30, 0};
  s.failed_units = std::vector<std::string>{"nginx.service"};
  builder.on_sample(s);

  const json doc = json::parse(builder.build(kNow));
  EXPECT_EQ(doc["top_cpu"][0]["name"], "java");
  EXPECT_DOUBLE_EQ(doc["top_cpu"][0]["cpu_pct"], 87.2);
  EXPECT_DOUBLE_EQ(doc["psi"]["mem_some"], 31.4);
  EXPECT_EQ(doc["memory"]["total_mb"], 7900);
  EXPECT_EQ(doc["memory"]["avail_mb"], 390);
  EXPECT_EQ(doc["memory"]["swap_used_mb"], 812);
  EXPECT_DOUBLE_EQ(doc["load"]["l1"], 6.2);
  EXPECT_DOUBLE_EQ(doc["disk"]["write_kbps"], 90500.0);
  EXPECT_EQ(doc["disk"]["fullest_mount"], "/");
  EXPECT_DOUBLE_EQ(doc["disk"]["used_pct"], 71.0);
  EXPECT_DOUBLE_EQ(doc["net"]["rx_kbps"], 50.0);
  EXPECT_EQ(doc["failed_units"][0], "nginx.service");

  // Partial samples update only their own parts.
  MetricSample later;
  later.net = NetSample{1, 2, 0};
  builder.on_sample(later);
  const json doc2 = json::parse(builder.build(kNow));
  EXPECT_DOUBLE_EQ(doc2["net"]["rx_kbps"], 1.0);
  EXPECT_EQ(doc2["top_cpu"][0]["name"], "java");
}

TEST(SnapshotBuilder, RecentLogsFormattedAndTruncated) {
  SnapshotBuilder builder;
  builder.push_log(log_event(1'761'882'010'000, "nginx.service", "worker crashed"));
  builder.push_log(log_event(1'761'882'020'000, std::nullopt, "Link is Down", Topic::kKernel));
  builder.push_log(log_event(1'761'882'030'000, std::nullopt, std::string(500, 'x')));
  const json doc = json::parse(builder.build(kNow));
  ASSERT_EQ(doc["recent_logs"].size(), 3U);
  EXPECT_EQ(doc["recent_logs"][0], "03:40:10 nginx.service: worker crashed");
  EXPECT_EQ(doc["recent_logs"][1], "03:40:20 kernel: Link is Down");
  EXPECT_EQ(doc["recent_logs"][2].get<std::string>().size(), SnapshotBuilder::kMaxLogLineChars);
}

TEST(SnapshotBuilder, KeepsOnlyLast30Lines) {
  SnapshotBuilder builder;
  for (int i = 0; i < 45; ++i) builder.push_log(log_event(kNow, "u", "line " + std::to_string(i)));
  const json doc = json::parse(builder.build(kNow));
  ASSERT_EQ(doc["recent_logs"].size(), 30U);
  EXPECT_NE(doc["recent_logs"][0].get<std::string>().find("line 15"), std::string::npos);
  EXPECT_NE(doc["recent_logs"][29].get<std::string>().find("line 44"), std::string::npos);
}

TEST(SnapshotBuilder, StaysUnderEightKilobytes) {
  SnapshotBuilder builder;
  for (int i = 0; i < 30; ++i) {
    builder.push_log(log_event(kNow, "unit.service", std::string(400, 'a' + (i % 26))));
  }
  MetricSample s;
  std::vector<std::string> units;
  for (int i = 0; i < 120; ++i)
    units.push_back("failed-unit-number-" + std::to_string(i) + ".service");
  s.failed_units = units;
  ProcessSample procs;
  for (int i = 0; i < 5; ++i) {
    procs.top_cpu.push_back(ProcInfo{i, "proc" + std::to_string(i), 1.0, 1.0, 1, 'S'});
    procs.top_mem.push_back(ProcInfo{i, "proc" + std::to_string(i), 1.0, 1.0, 1, 'S'});
  }
  s.procs = procs;
  builder.on_sample(s);
  const std::string out = builder.build(kNow);
  EXPECT_LE(out.size(), SnapshotBuilder::kMaxJsonBytes);
  EXPECT_TRUE(json::parse(out).is_object());
}

}  // namespace
}  // namespace syssage
