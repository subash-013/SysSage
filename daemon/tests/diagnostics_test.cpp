#include "syssage/collectors/diagnostics.hpp"

#include <gtest/gtest.h>

#include "syssage/daemon.hpp"
#include "syssage/storage/retention.hpp"
#include "syssage/storage/schema.hpp"
#include "syssage/storage/writer_thread.hpp"
#include "test_support.hpp"

namespace syssage {
namespace {
using Json = nlohmann::json;
using testing::TempTree;

class DiagnosticsTest : public ::testing::Test {
 protected:
  void SetUp() override {
    proc = tree.path("proc");
    sys = tree.path("sys");
    tree.write("proc/stat", "cpu 100 0 50 800 20 10 10 10\n");
    tree.write("proc/vmstat",
               "pgpgin 100\npgpgout 200\npswpin 20\npswpout 30\n"
               "pgfault 1000\npgmajfault 100\n");
    tree.write("proc/sys/fs/file-nr", "100 0 1000\n");
    tree.write("proc/diskstats", "8 0 sda 10 0 100 20 20 0 200 40 0 100 200\n");
    tree.write("sys/block/sda/marker", "");
    tree.write("proc/mounts", "tmpfs " + tree.path() + " tmpfs rw 0 0\n");
    tree.write("proc/net/dev", "eth0: 1000 0 1 2 0 0 0 0 2000 0 3 4 0 0 0 0\n");
    tree.write("proc/net/snmp", "Tcp: InSegs OutSegs RetransSegs CurrEstab\nTcp: 100 200 10 2\n");
    tree.write("proc/net/netstat", "TcpExt: ListenDrops TCPTimeouts\nTcpExt: 2 3\n");
    tree.write("sys/fs/cgroup/cgroup.controllers", "cpu memory\n");
    tree.write("sys/fs/cgroup/cpu.stat", "usage_usec 100\nnr_throttled 2\nthrottled_usec 1000\n");
    tree.write("sys/fs/cgroup/memory.current", "1024\n");
    tree.write("sys/fs/cgroup/memory.max", "2048\n");
    tree.write("sys/fs/cgroup/memory.events", "oom 0\noom_kill 0\n");
    tree.write("sys/class/hwmon/hwmon0/name", "coretemp\n");
    tree.write("sys/class/hwmon/hwmon0/temp1_input", "45000\n");
    tree.write("sys/class/hwmon/hwmon0/temp1_crit", "100000\n");
    tree.write("sys/devices/system/edac/mc/mc0/ce_count", "3\n");
    tree.write("sys/devices/system/edac/mc/mc0/ue_count", "0\n");
  }
  DiagnosticsCollector collector() {
    return DiagnosticsCollector(
        std::chrono::seconds(60), [this] { return gpu; }, [this] { return services; });
  }
  void tick(DiagnosticsCollector& collector) {
    CollectorContext context{clock, proc, sys, sink};
    collector.collect(context);
  }
  DiagnosticRow row(const std::string& category, const std::string& entity) {
    for (const auto& row : sink.samples.back().diagnostics) {
      if (row.category == category && row.entity == entity) return row;
    }
    ADD_FAILURE() << "Missing " << category << ":" << entity;
    return {};
  }
  Json values(const std::string& category, const std::string& entity) {
    return Json::parse(row(category, entity).values_json);
  }
  TempTree tree;
  testing::FakeClock clock;
  testing::CapturingSink sink;
  std::string proc, sys;
  Json gpu = {{"devices", Json::array({{{"index", 0},
                                        {"utilization_pct", 20},
                                        {"temperature_c", 40},
                                        {"memory_used_bytes", 1024}}})}};
  Json services = {{"services", Json::array({{{"unit", "test.service"},
                                              {"active", "active"},
                                              {"sub", "running"},
                                              {"NRestarts", 0U},
                                              {"ExecMainStatus", 0}}})}};
};

TEST_F(DiagnosticsTest, FirstCountersAreWarmupNotZeroAndGaugesAreAvailable) {
  auto collector = this->collector();
  tick(collector);
  EXPECT_EQ(row("cpu_modes", "host").status, "warming_up");
  EXPECT_TRUE(values("cpu_modes", "host")["percentages"].empty());
  EXPECT_EQ(row("disk_device", "sda").status, "warming_up");
  EXPECT_EQ(values("temperature", "hwmon0/temp1")["temperature_c"], 45);
  EXPECT_EQ(values("gpu", "0")["utilization_pct"], 20);
  EXPECT_EQ(values("filesystem", tree.path())["fstype"], "tmpfs");
  EXPECT_TRUE(values("filesystem", tree.path()).contains("inodes_free"));
  EXPECT_EQ(values("service", "test.service")["NRestarts"], 0);
  EXPECT_EQ(values("hardware_errors", "mc0")["counters"]["ce_count"], 3);
  EXPECT_EQ(values("cpu_modes", "host")["expected_interval_ms"], 60000);
}

TEST_F(DiagnosticsTest, RatesCpuBreakdownAndDeviceLatencyUseMeasuredInterval) {
  auto collector = this->collector();
  tick(collector);
  clock.advance(1000);
  tree.write("proc/stat", "cpu 120 0 60 850 30 10 10 20\n");
  tree.write("proc/vmstat",
             "pgpgin 110\npgpgout 220\npswpin 22\npswpout 34\n"
             "pgfault 1020\npgmajfault 103\n");
  tree.write("proc/diskstats", "8 0 sda 12 0 108 30 23 0 216 55 1 110 240\n");
  tree.write("proc/net/dev", "eth0: 2024 0 2 4 0 0 0 0 4048 0 4 8 0 0 0 0\n");
  tick(collector);
  const auto cpu = values("cpu_modes", "host");
  EXPECT_DOUBLE_EQ(cpu["percentages"]["user_pct"], 20);
  EXPECT_DOUBLE_EQ(cpu["percentages"]["iowait_pct"], 10);
  EXPECT_DOUBLE_EQ(cpu["percentages"]["steal_pct"], 10);
  EXPECT_EQ(row("cpu_modes", "host").interval_ms, 1000);
  EXPECT_DOUBLE_EQ(values("vm", "host")["rates"]["pgmajfault_per_s"], 3);
  EXPECT_DOUBLE_EQ(values("disk_device", "sda")["await_ms"], 5);
  EXPECT_DOUBLE_EQ(values("disk_device", "sda")["iops"], 5);
  EXPECT_DOUBLE_EQ(values("disk_device", "sda")["queue_depth_avg"], 0.04);
  EXPECT_DOUBLE_EQ(values("interface", "eth0")["rates"]["rx_bytes_per_s"], 1024);
}

TEST_F(DiagnosticsTest, CounterResetNeverProducesNegativeRatesOrSpikes) {
  auto collector = this->collector();
  tick(collector);
  clock.advance(60000);
  tree.write("proc/stat", "cpu 1 0 1 1 1 0 0 0\n");
  tree.write("proc/net/dev", "eth0: 1 0 0 0 0 0 0 0 1 0 0 0 0 0 0 0\n");
  tick(collector);
  EXPECT_TRUE(values("cpu_modes", "host")["percentages"].empty());
  EXPECT_FALSE(values("interface", "eth0")["rates"].contains("rx_bytes_per_s"));
}

TEST_F(DiagnosticsTest, UnreadableAndUnsupportedSourcesAreExplicitAndErrorsDoNotFlood) {
  auto collector = this->collector();
  tree.remove("proc/vmstat");
  tree.remove("sys/fs/cgroup");
  gpu = {{"error", "driver mismatch"}};
  services = {{"error", "no system bus"}};
  tick(collector);
  EXPECT_EQ(row("vm", "coverage").status, "unavailable");
  EXPECT_EQ(row("cgroup", "coverage").status, "unavailable");
  EXPECT_EQ(row("gpu", "coverage").status, "unavailable");
  EXPECT_EQ(values("gpu", "coverage")["error"], "driver mismatch");
  const auto errors = sink.events.size();
  clock.advance(60000);
  tick(collector);
  EXPECT_EQ(sink.events.size(), errors);
  tree.write("proc/vmstat", "pgpgin 1\npgpgout 1\npswpin 1\npswpout 1\npgfault 1\npgmajfault 1\n");
  clock.advance(60000);
  tick(collector);
  EXPECT_EQ(row("vm", "host").status, "warming_up");
}

TEST_F(DiagnosticsTest, CgroupOomThermalAndServiceChangesProduceEvidenceEvents) {
  auto collector = this->collector();
  tick(collector);
  clock.advance(60000);
  tree.write("sys/fs/cgroup/memory.events", "oom 1\noom_kill 1\n");
  tree.write("sys/class/hwmon/hwmon0/temp1_input", "101000\n");
  tree.write("sys/devices/system/edac/mc/mc0/ue_count", "1\n");
  services["services"][0]["NRestarts"] = 2U;
  tick(collector);
  bool thermal = false, oom = false, service = false, ecc = false;
  for (const auto& event : sink.events) {
    thermal = thermal || event.message.find("Temperature reached") != std::string::npos;
    oom = oom || event.message.find("OOM kill") != std::string::npos;
    service = service || event.type == "service_state_changed";
    ecc = ecc || event.message.find("EDAC uncorrected") != std::string::npos;
    if (event.type == "service_state_changed") {
      EXPECT_EQ(event.unit, "test.service");
      EXPECT_EQ(event.severity, Severity::kWarning);
      EXPECT_EQ(Json::parse(*event.fields_json)["previous"]["NRestarts"], 0);
    }
  }
  EXPECT_TRUE(thermal);
  EXPECT_TRUE(oom);
  EXPECT_TRUE(service);
  EXPECT_TRUE(ecc);
}

TEST_F(DiagnosticsTest, InactiveServiceTransitionsAreRecordedWithoutInventingFailures) {
  auto collector = this->collector();
  tick(collector);
  clock.advance(60000);
  services["services"][0]["active"] = "inactive";
  services["services"][0]["sub"] = "dead";
  tick(collector);
  bool seen = false;
  for (const auto& event : sink.events) {
    if (event.type == "service_state_changed") {
      seen = true;
      EXPECT_EQ(event.severity, Severity::kInfo);
    }
  }
  EXPECT_TRUE(seen);
}

TEST_F(DiagnosticsTest, ProcessIdentityUsesStartTimeAndCapturesIoFdsAndLimits) {
  tree.copy_from(testing::fixture_dir());
  tree.write("proc/42/io", "read_bytes: 4096\nwrite_bytes: 2048\n");
  tree.write("proc/42/limits", "Max open files            1024                 2048 files\n");
  tree.write("proc/42/status", "VmRSS: 100 kB\nVmSwap: 1 kB\nThreads: 2\n");
  tree.write("proc/42/fd/0", "");
  auto collector = this->collector();
  tick(collector);
  bool found = false;
  for (const auto& sample : sink.samples.back().diagnostics) {
    if (sample.category == "process_detail" && sample.entity.rfind("42:", 0) == 0) {
      const auto data = Json::parse(sample.values_json);
      EXPECT_EQ(data["pid"], 42);
      EXPECT_EQ(data["fd_soft_limit"], "1024");
      EXPECT_EQ(data["fd_count_observed"], 1);
      EXPECT_EQ(data["io_counters"]["write_bytes"], 2048);
      found = true;
    }
  }
  EXPECT_TRUE(found);
}

TEST_F(DiagnosticsTest, PidReusePrimesNewProcessInsteadOfSubtractingOldCounters) {
  tree.copy_from(testing::fixture_dir());
  tree.write("proc/42/io", "read_bytes: 4096\nwrite_bytes: 2048\n");
  auto collector = this->collector();
  tick(collector);
  clock.advance(60000);
  std::string stat = testing::read_fixture("proc/42/stat");
  const auto at = stat.find(" 2000 ");
  ASSERT_NE(at, std::string::npos);
  stat.replace(at, 6, " 3000 ");
  tree.write("proc/42/stat", stat);
  tree.write("proc/42/io", "read_bytes: 999999\nwrite_bytes: 999999\n");
  tick(collector);
  const auto sample = row("process_detail", "42:3000");
  EXPECT_EQ(sample.interval_ms, 0);
  EXPECT_TRUE(Json::parse(sample.values_json)["rates"].empty());
}

TEST_F(DiagnosticsTest, PartialCgroupEntitiesDoNotEmitOneCollectorErrorEach) {
  for (int i = 0; i < 130; ++i) {
    const auto path = "sys/fs/cgroup/g" + std::to_string(i);
    tree.write(path + "/cpu.stat", "throttled_usec 1000\n");
  }
  auto collector = this->collector();
  tick(collector);
  int cgroup_errors = 0;
  for (const auto& event : sink.events) {
    if (event.type == "collector_error" && event.message.find("'cgroup'") != std::string::npos) {
      ++cgroup_errors;
    }
  }
  EXPECT_EQ(row("cgroup", "coverage").status, "partial");
  EXPECT_EQ(cgroup_errors, 1);  // only the aggregate coverage record, not one per cgroup
}

TEST_F(DiagnosticsTest, RotatingCgroupsUseEachEntitysActualCounterInterval) {
  for (int i = 0; i < 130; ++i) {
    const auto path = "sys/fs/cgroup/g" + std::to_string(i);
    tree.write(path + "/cpu.stat", "throttled_usec 1000\n");
    tree.write(path + "/memory.current", "1024\n");
  }
  auto collector = this->collector();
  tick(collector);
  EXPECT_EQ(row("cgroup", "coverage").status, "partial");
  clock.advance(60000);
  tick(collector);
  clock.advance(60000);
  tree.write("sys/fs/cgroup/g0/cpu.stat", "throttled_usec 1120\n");
  tick(collector);
  const auto sample = row("cgroup", "/g0");
  EXPECT_EQ(sample.interval_ms, 120000);
  EXPECT_DOUBLE_EQ(Json::parse(sample.values_json)["rates"]["cpu.stat:throttled_usec_per_s"], 1);
}

TEST_F(DiagnosticsTest, DescriptorLimitWarningUsesObservedCountAndSoftLimit) {
  tree.copy_from(testing::fixture_dir());
  tree.write("proc/42/io", "read_bytes: 0\nwrite_bytes: 0\n");
  tree.write("proc/42/limits", "Max open files            1                 2048 files\n");
  tree.write("proc/42/status", "VmRSS: 100 kB\n");
  tree.write("proc/42/fd/0", "");
  auto collector = this->collector();
  tick(collector);
  EXPECT_EQ(values("process_detail", "42:2000")["fd_used_pct"], 100);
  bool warning = false;
  for (const auto& event : sink.events) {
    warning = warning || event.message.find("descriptor usage") != std::string::npos;
  }
  EXPECT_TRUE(warning);
}

TEST(DiagnosticStorage, MigrationPreservesVersionOneDataAndIsIdempotent) {
  std::string error;
  auto db = SqliteDb::open(":memory:", error);
  ASSERT_TRUE(db);
  ASSERT_TRUE(ensure_schema(*db, error)) << error;
  ASSERT_TRUE(db->exec("DROP TABLE diagnostic_samples"));
  ASSERT_TRUE(set_meta(*db, "schema_version", "1"));
  ASSERT_TRUE(db->exec("INSERT INTO inventory VALUES('old','preserved')"));
  ASSERT_TRUE(ensure_schema(*db, error)) << error;
  ASSERT_TRUE(ensure_schema(*db, error)) << error;
  EXPECT_EQ(get_meta(*db, "schema_version"), "2");
  auto* statement = db->prepare("SELECT value FROM inventory WHERE key='old'");
  ASSERT_EQ(statement->step(), StepResult::kRow);
  EXPECT_EQ(statement->column_text(0), "preserved");
  statement->reset();
  EXPECT_TRUE(insert_diagnostic(*db, {1000, "vm", Topic::kMemory, "host", "ok", 60000, "{}"}));
}

TEST(DiagnosticStorage, FailedMigrationRollsBackVersionAndPreservesExistingData) {
  std::string error;
  auto db = SqliteDb::open(":memory:", error);
  ASSERT_TRUE(db);
  ASSERT_TRUE(ensure_schema(*db, error));
  ASSERT_TRUE(set_meta(*db, "schema_version", "1"));
  ASSERT_TRUE(db->exec("INSERT INTO inventory VALUES('keep','this')"));
  EXPECT_FALSE(ensure_schema(*db, error));  // conflicting table deliberately remains
  EXPECT_EQ(get_meta(*db, "schema_version"), "1");
  auto* statement = db->prepare("SELECT value FROM inventory WHERE key='keep'");
  ASSERT_EQ(statement->step(), StepResult::kRow);
  EXPECT_EQ(statement->column_text(0), "this");
}
TEST(DiagnosticStorage, RetentionRemovesOnlyExpiredDiagnosticRows) {
  std::string error;
  auto db = SqliteDb::open(":memory:", error);
  ASSERT_TRUE(db);
  ASSERT_TRUE(ensure_schema(*db, error));
  constexpr int64_t day = 86400000;
  ASSERT_TRUE(insert_diagnostic(*db, {day, "vm", Topic::kMemory, "host", "ok", 60000, "{}"}));
  ASSERT_TRUE(insert_diagnostic(*db, {20 * day, "vm", Topic::kMemory, "host", "ok", 60000, "{}"}));
  EXPECT_TRUE(Retention(*db, 14, 30).run(21 * day).ok);
  auto* statement = db->prepare("SELECT COUNT(*) FROM diagnostic_samples");
  ASSERT_EQ(statement->step(), StepResult::kRow);
  EXPECT_EQ(statement->column_int64(0), 1);
}

TEST(DiagnosticStorage, WriterAndRouterPersistDiagnosticRecords) {
  TempTree tree;
  testing::FakeClock clock;
  RecordQueue queue(100);
  WriterOptions options;
  options.db_path = tree.path("history.db");
  WriterThread writer(options, queue, clock);
  std::string error;
  ASSERT_TRUE(writer.start(error)) << error;
  Config config;
  RecordRouter router(config, queue, clock);
  MetricSample sample;
  sample.ts_ms = clock.wall;
  sample.diagnostics.push_back(
      {clock.wall, "vm", Topic::kMemory, "host", "ok", 60000, R"({"pgmajfault":2})"});
  router.on_sample(std::move(sample));
  queue.close();
  writer.join();
  EXPECT_EQ(writer.write_failures(), 0U);
  auto db = SqliteDb::open(options.db_path, error);
  ASSERT_TRUE(db);
  auto* statement = db->prepare("SELECT category,values_json FROM diagnostic_samples");
  ASSERT_EQ(statement->step(), StepResult::kRow);
  EXPECT_EQ(statement->column_text(0), "vm");
  EXPECT_EQ(Json::parse(statement->column_text(1))["pgmajfault"], 2);
}
}  // namespace
}  // namespace syssage
