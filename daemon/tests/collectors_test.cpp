#include <gtest/gtest.h>

#include <map>

#include "syssage/collectors/cpu_mem.hpp"
#include "syssage/collectors/disk.hpp"
#include "syssage/collectors/inventory.hpp"
#include "syssage/collectors/network.hpp"
#include "syssage/collectors/processes.hpp"
#include "syssage/collectors/psi.hpp"
#include "test_support.hpp"

namespace syssage {
namespace {

using std::chrono::milliseconds;
using testing::CapturingSink;
using testing::FakeClock;
using testing::TempTree;

class CollectorTest : public ::testing::Test {
 protected:
  void SetUp() override {
    tree.copy_from(testing::fixture_dir());
    proc_root = tree.path("proc");
    sys_root = tree.path("sys");
  }
  CollectorContext ctx() { return CollectorContext{clock, proc_root, sys_root, sink}; }
  [[nodiscard]] size_t error_count() const {
    size_t n = 0;
    for (const Event& e : sink.events) n += e.type == event_type::kCollectorError ? 1 : 0;
    return n;
  }

  TempTree tree;
  FakeClock clock;
  CapturingSink sink;
  std::string proc_root;
  std::string sys_root;
};

// ---- CpuMem -------------------------------------------------------------------------------------

TEST_F(CollectorTest, CpuMemFirstSampleOnlyPrimesCpuCounters) {
  CpuMemCollector collector(milliseconds(5000));
  auto c = ctx();
  collector.collect(c);
  ASSERT_EQ(sink.samples.size(), 1U);
  const MetricSample& s = sink.samples[0];
  EXPECT_EQ(s.ts_ms, clock.wall);
  EXPECT_FALSE(s.cpu_pct);
  ASSERT_TRUE(s.mem);
  EXPECT_DOUBLE_EQ(s.mem->total_mb, 8000.0);
  EXPECT_DOUBLE_EQ(s.mem->avail_mb, 4000.0);
  EXPECT_DOUBLE_EQ(s.mem->used_pct, 50.0);
  EXPECT_DOUBLE_EQ(s.mem->swap_used_mb, 1024.0);
  ASSERT_TRUE(s.load);
  EXPECT_DOUBLE_EQ(s.load->l1, 0.52);
  EXPECT_EQ(collector.name(), "cpu_mem");
  EXPECT_EQ(collector.interval(), milliseconds(5000));
}

TEST_F(CollectorTest, CpuMemComputesDeltaOnSecondSample) {
  CpuMemCollector collector(milliseconds(5000));
  auto c = ctx();
  collector.collect(c);
  tree.write("proc/stat", "cpu  250 0 100 850 50 0 0 0 0 0\n");
  clock.advance(5000);
  collector.collect(c);
  ASSERT_EQ(sink.samples.size(), 2U);
  ASSERT_TRUE(sink.samples[1].cpu_pct);
  EXPECT_NEAR(*sink.samples[1].cpu_pct, 80.0, 1e-9);  // 250 total ticks, 50 idle
}

TEST_F(CollectorTest, CpuMemReportsUnreadableFileOnce) {
  CpuMemCollector collector(milliseconds(5000));
  auto c = ctx();
  tree.remove("proc/meminfo");
  collector.collect(c);
  collector.collect(c);
  EXPECT_EQ(error_count(), 1U);
  EXPECT_FALSE(sink.samples.back().mem);
  EXPECT_TRUE(sink.samples.back().load);   // other parts still reported
  tree.copy_from(testing::fixture_dir());  // file is back: error state resets
  collector.collect(c);
  tree.remove("proc/meminfo");
  collector.collect(c);
  EXPECT_EQ(error_count(), 2U);
}

// ---- Psi ----------------------------------------------------------------------------------------

TEST_F(CollectorTest, PsiReadsAvg10Values) {
  PsiCollector collector(milliseconds(5000));
  auto c = ctx();
  collector.collect(c);
  ASSERT_EQ(sink.samples.size(), 1U);
  const PsiSample& psi = *sink.samples[0].psi;
  EXPECT_DOUBLE_EQ(*psi.cpu_some, 1.5);
  EXPECT_DOUBLE_EQ(*psi.mem_some, 2.25);
  EXPECT_DOUBLE_EQ(*psi.mem_full, 0.75);
  EXPECT_DOUBLE_EQ(*psi.io_some, 3.1);
  EXPECT_DOUBLE_EQ(*psi.io_full, 1.2);
}

TEST_F(CollectorTest, PsiMissingKernelSupportEmitsSingleCollectorError) {
  tree.remove("proc/pressure");
  PsiCollector collector(milliseconds(5000));
  auto c = ctx();
  collector.collect(c);
  collector.collect(c);
  collector.collect(c);
  EXPECT_TRUE(sink.samples.empty());  // values stay NULL in metrics_1m
  ASSERT_EQ(sink.events.size(), 1U);
  EXPECT_EQ(sink.events[0].type, event_type::kCollectorError);
  EXPECT_NE(sink.events[0].message.find("psi"), std::string::npos);
}

TEST_F(CollectorTest, PsiPartialFilesStillReported) {
  tree.remove("proc/pressure/io");
  PsiCollector collector(milliseconds(5000));
  auto c = ctx();
  collector.collect(c);
  ASSERT_EQ(sink.samples.size(), 1U);
  EXPECT_TRUE(sink.samples[0].psi->cpu_some);
  EXPECT_FALSE(sink.samples[0].psi->io_some);
}

// ---- Disk ---------------------------------------------------------------------------------------

StatvfsFn fake_statvfs() {
  return [](const std::string& path) -> std::optional<FsUsage> {
    if (path == "/") return FsUsage{1000, 250};
    if (path == "/boot/efi") return FsUsage{100, 90};
    if (path == "/mnt/my data") return FsUsage{1000, 50};
    if (path == "/var/lib/snap/bind") return FsUsage{1000, 250};
    return std::nullopt;
  };
}

constexpr const char* kDiskstatsT2 =
    "   7       0 loop0 10 0 100 5 0 0 0 0 0 4 5 0 0 0 0 0 0\n"
    " 259       0 nvme0n1 1000 0 22000 500 2000 0 44000 900 0 1600 1400 0 0 0 0 0 0\n"
    " 259       1 nvme0n1p1 900 0 99000 450 1900 0 99000 850 0 5000 1300 0 0 0 0 0 0\n"
    "   8       0 sda 100 0 3072 50 200 0 4096 80 0 4100 130 0 0 0 0 0 0\n"
    " 252       0 dm-0 50 0 2000 10 60 0 3000 20 0 530 30 0 0 0 0 0 0\n";

TEST_F(CollectorTest, DiskIoDeltaMathUsesWholeDevicesOnly) {
  DiskCollector collector(milliseconds(5000), milliseconds(60000), false, fake_statvfs());
  auto c = ctx();
  collector.collect(c);
  ASSERT_EQ(sink.samples.size(), 1U);
  EXPECT_FALSE(sink.samples[0].disk_io);  // priming
  ASSERT_TRUE(sink.samples[0].disk_usage);

  tree.write("proc/diskstats", kDiskstatsT2);
  clock.advance(5000);
  collector.collect(c);
  ASSERT_EQ(sink.samples.size(), 2U);
  const auto& io = sink.samples[1].disk_io;
  ASSERT_TRUE(io);
  // nvme0n1: +2000 sectors read = 1000 KiB, +4000 written = 2000 KiB; sda: +1024 read = 512 KiB.
  EXPECT_NEAR(io->read_kbps, (1000.0 + 512.0) / 5.0, 1e-9);
  EXPECT_NEAR(io->write_kbps, 2000.0 / 5.0, 1e-9);
  // io_ticks: nvme0n1 +1000 ms (20 %), sda +4000 ms (80 %) -> max over devices.
  EXPECT_NEAR(io->util_pct, 80.0, 1e-9);
  EXPECT_FALSE(sink.samples[1].disk_usage);  // usage only every 60 s
}

TEST_F(CollectorTest, DiskIncludesDmDevicesWhenConfigured) {
  DiskCollector collector(milliseconds(5000), milliseconds(60000), true, fake_statvfs());
  auto c = ctx();
  collector.collect(c);
  tree.write("proc/diskstats", kDiskstatsT2);
  clock.advance(5000);
  collector.collect(c);
  // dm-0: +1000 sectors read (500 KiB) added to the 1512 KiB from the other devices.
  EXPECT_NEAR(sink.samples[1].disk_io->read_kbps, (1000.0 + 512.0 + 500.0) / 5.0, 1e-9);
}

TEST_F(CollectorTest, DiskCounterResetIsIgnored) {
  DiskCollector collector(milliseconds(5000), milliseconds(60000), false, fake_statvfs());
  auto c = ctx();
  collector.collect(c);
  tree.write("proc/diskstats",
             " 259       0 nvme0n1 1 0 5 5 1 0 5 5 0 5 5 0 0 0 0 0 0\n"
             "   8       0 sda 100 0 2048 50 200 0 4096 80 0 100 130 0 0 0 0 0 0\n");
  clock.advance(5000);
  collector.collect(c);
  ASSERT_TRUE(sink.samples[1].disk_io);
  EXPECT_DOUBLE_EQ(sink.samples[1].disk_io->read_kbps, 0.0);
  EXPECT_DOUBLE_EQ(sink.samples[1].disk_io->util_pct, 0.0);
}

TEST_F(CollectorTest, DiskUsageKeepsRealFilesystemsAndFindsFullestMount) {
  DiskCollector collector(milliseconds(5000), milliseconds(60000), false, fake_statvfs());
  auto c = ctx();
  collector.collect(c);
  const DiskUsageSample& usage = *sink.samples[0].disk_usage;
  ASSERT_EQ(usage.mounts.size(), 4U);  // ext4 /, vfat /boot/efi, xfs /mnt/my data, ext4 bind
  EXPECT_EQ(usage.mounts[0].mount, "/");
  EXPECT_NEAR(usage.mounts[0].used_pct, 75.0, 1e-9);
  EXPECT_NEAR(usage.mounts[1].used_pct, 10.0, 1e-9);
  EXPECT_EQ(usage.fullest_mount, "/mnt/my data");
  EXPECT_NEAR(usage.max_used_pct, 95.0, 1e-9);

  clock.advance(60000);
  collector.collect(c);
  EXPECT_TRUE(sink.samples.back().disk_usage);  // refreshed after the usage interval
  EXPECT_TRUE(DiskCollector::is_real_filesystem("btrfs"));
  EXPECT_FALSE(DiskCollector::is_real_filesystem("tmpfs"));
}

TEST_F(CollectorTest, DiskMissingStatsReportedOnce) {
  tree.remove("proc/diskstats");
  DiskCollector collector(milliseconds(5000), milliseconds(60000), false, fake_statvfs());
  auto c = ctx();
  collector.collect(c);
  clock.advance(5000);
  collector.collect(c);
  EXPECT_EQ(error_count(), 1U);
}

TEST(DiskCollectorReal, RealStatvfsWorksOnRoot) {
  const auto usage = real_statvfs("/");
  ASSERT_TRUE(usage);
  EXPECT_GT(usage->blocks, 0U);
  EXPECT_FALSE(real_statvfs("/definitely/not/here"));
}

// ---- Network ------------------------------------------------------------------------------------

constexpr const char* kNetDevT2 =
    "Inter-|   Receive |  Transmit\n"
    " face |bytes packets errs drop fifo frame compressed multicast|bytes packets errs drop fifo "
    "colls carrier compressed\n"
    "    lo: 99999999 10 0 0 0 0 0 0 99999999 10 0 0 0 0 0 0\n"
    "  eth0: 1560576 1000 2 3 0 0 0 0 780288 500 3 5 0 0 0 0\n"
    "docker0: 99999999 50 7 7 0 0 0 0 99999999 60 7 7 0 0 0 0\n"
    " wlan0:12288 20 0 0 0 0 0 0 3072 10 0 0 0 0 0 0\n";

TEST_F(CollectorTest, NetworkRatesAndErrdropSkipExcludedInterfaces) {
  NetworkCollector collector(milliseconds(5000), {"lo", "veth", "docker", "br-", "virbr"});
  auto c = ctx();
  collector.collect(c);
  EXPECT_TRUE(sink.samples.empty());  // first sample primes counters
  tree.write("proc/net/dev", kNetDevT2);
  clock.advance(5000);
  collector.collect(c);
  ASSERT_EQ(sink.samples.size(), 1U);
  const NetSample& net = *sink.samples[0].net;
  // eth0 rx +512000 B (500 KiB), wlan0 rx +10240 B (10 KiB) over 5 s.
  EXPECT_NEAR(net.rx_kbps, 510.0 / 5.0, 1e-9);
  // eth0 tx +256000 B (250 KiB), wlan0 tx +2048 B (2 KiB).
  EXPECT_NEAR(net.tx_kbps, 252.0 / 5.0, 1e-9);
  // eth0: errs 1->2, drop 2->3, tx errs 3->3, tx drop 4->5 = 3
  EXPECT_EQ(net.errdrop, 3);
}

TEST_F(CollectorTest, NetworkCounterResetAndNewInterfaceDoNotProduceSpikes) {
  NetworkCollector collector(milliseconds(5000), {"lo"});
  auto c = ctx();
  collector.collect(c);
  tree.write("proc/net/dev",
             "h1\nh2\n"
             "  eth0: 10 1 0 0 0 0 0 0 10 1 0 0 0 0 0 0\n"
             "  tun0: 999999999 1 0 0 0 0 0 0 999999999 1 0 0 0 0 0 0\n");
  clock.advance(5000);
  collector.collect(c);
  ASSERT_EQ(sink.samples.size(), 1U);
  EXPECT_DOUBLE_EQ(sink.samples[0].net->rx_kbps, 0.0);  // eth0 reset ignored, tun0 is new
  EXPECT_DOUBLE_EQ(sink.samples[0].net->tx_kbps, 0.0);
}

TEST_F(CollectorTest, NetworkMissingFileReportedOnce) {
  tree.remove("proc/net");
  NetworkCollector collector(milliseconds(5000), {});
  auto c = ctx();
  collector.collect(c);
  collector.collect(c);
  EXPECT_EQ(error_count(), 1U);
}

// ---- Processes ----------------------------------------------------------------------------------

TEST_F(CollectorTest, ProcessesFirstScanReportsMemoryAndNoCpu) {
  ProcessesCollector collector(milliseconds(10000), 100, 4096);
  auto c = ctx();
  collector.collect(c);
  ASSERT_EQ(sink.samples.size(), 1U);
  const ProcessSample& procs = *sink.samples[0].procs;
  EXPECT_TRUE(procs.top_cpu.empty());
  ASSERT_EQ(procs.top_mem.size(), 3U);
  EXPECT_EQ(procs.top_mem[0].pid, 42);
  EXPECT_EQ(procs.top_mem[0].name, "my (weird) app");  // comm with spaces and parentheses
  EXPECT_DOUBLE_EQ(procs.top_mem[0].rss_mb, 200.0);
  EXPECT_EQ(procs.top_mem[0].threads, 8);
  EXPECT_EQ(procs.top_mem[0].state, 'R');
  EXPECT_EQ(procs.top_mem[1].name, "systemd");
}

TEST_F(CollectorTest, ProcessesCpuDeltaPidReuseAndNewProcesses) {
  ProcessesCollector collector(milliseconds(10000), 100, 4096);
  auto c = ctx();
  collector.collect(c);

  tree.write("proc/42/stat",
             "42 (my (weird) app) R 1 42 42 0 -1 4194304 500 0 0 0 1500 750 0 0 20 0 8 0 2000 "
             "900000000 51200 0 0 0 0 0 0 0 0 0 0 0 0 17 3 0 0 0 0 0\n");
  tree.write("proc/1/stat",
             "1 (systemd) S 0 1 1 0 -1 4194560 100 200 0 0 160 50 0 0 20 0 1 0 100 10000000 2500 "
             "0 1 1 0 0 0 0 0 0 0 0 0 0 17 0 0 0 0 0 0\n");
  tree.write("proc/99/stat",
             "99 (newcomer) R 1 99 99 0 -1 0 0 0 0 0 200 0 0 0 20 0 2 0 5000 0 100 0 0 0 0 0 0 0 0 "
             "0 0 0 0 0 0 0 0 0 0 0 0\n");
  // pid 77 was reused by a different process (new starttime): its ticks are not diffed.
  tree.write("proc/77/stat",
             "77 (reused) S 2 0 0 0 -1 0 0 0 0 0 5 0 0 0 20 0 1 0 999 0 0 0 0 0 0 0 0 0 0 0 0 0 17 "
             "0 0 0 0 0 0\n");
  tree.write("proc/not_a_pid/stat", "garbage");
  clock.advance(10000);
  collector.collect(c);

  const ProcessSample& procs = *sink.samples[1].procs;
  ASSERT_EQ(procs.top_cpu.size(), 4U);
  EXPECT_EQ(procs.top_cpu[0].pid, 42);
  EXPECT_NEAR(procs.top_cpu[0].cpu_pct, 75.0, 1e-9);  // 750 ticks / (100 Hz * 10 s)
  EXPECT_EQ(procs.top_cpu[1].pid, 99);
  EXPECT_NEAR(procs.top_cpu[1].cpu_pct, 20.0, 1e-9);  // new process: all 200 ticks in the interval
  EXPECT_EQ(procs.top_cpu[2].pid, 1);
  EXPECT_NEAR(procs.top_cpu[2].cpu_pct, 1.0, 1e-9);
  EXPECT_EQ(procs.top_cpu[3].pid, 77);
  EXPECT_NEAR(procs.top_cpu[3].cpu_pct, 0.5, 1e-9);
  EXPECT_NEAR(procs.total_cpu_pct, 96.5, 1e-9);
}

TEST_F(CollectorTest, ProcessesKeepsOnlyTopFiveAndSurvivesVanishingProcesses) {
  for (int pid = 100; pid < 110; ++pid) {
    tree.write("proc/" + std::to_string(pid) + "/stat",
               std::to_string(pid) + " (p" + std::to_string(pid) +
                   ") S 1 1 1 0 -1 0 0 0 0 0 1 1 0 0 20 0 1 0 5 0 " + std::to_string(pid) +
                   " 0 0 0 0 0 0 0 0 0 0 0 0 0 17 0 0 0 0 0 0\n");
  }
  tree.write("proc/200/stat", "");  // process exited while being read
  ProcessesCollector collector(milliseconds(10000), 100, 4096);
  auto c = ctx();
  collector.collect(c);
  const ProcessSample& procs = *sink.samples[0].procs;
  ASSERT_EQ(procs.top_mem.size(), 5U);
  EXPECT_EQ(procs.top_mem[0].pid, 42);   // 51200 pages
  EXPECT_EQ(procs.top_mem[1].pid, 1);    // 2500 pages
  EXPECT_EQ(procs.top_mem[2].pid, 109);  // rss pages == pid for the generated processes
  EXPECT_EQ(procs.top_mem[3].pid, 108);
  EXPECT_EQ(procs.top_mem[4].pid, 107);
}

TEST_F(CollectorTest, ProcessesMissingProcRootReportedOnce) {
  proc_root = tree.path("nonexistent");
  ProcessesCollector collector(milliseconds(10000), 100, 4096);
  auto c = ctx();
  collector.collect(c);
  collector.collect(c);
  EXPECT_EQ(error_count(), 1U);
  EXPECT_TRUE(sink.samples.empty());
}

// ---- Inventory ----------------------------------------------------------------------------------

TEST_F(CollectorTest, InventoryWritesHostFacts) {
  std::vector<Record> records;
  InventoryCollector collector(std::chrono::hours(24), tree.path("etc/os-release"), "9.9.9",
                               [&](Record r) { records.push_back(std::move(r)); });
  auto c = ctx();
  collector.collect(c);
  ASSERT_EQ(records.size(), 3U);
  const auto& items = std::get<InventoryUpdate>(records[0]).items;
  std::map<std::string, std::string> kv(items.begin(), items.end());
  EXPECT_EQ(kv["os_pretty_name"], "Fake Linux 1.0 (Testing)");
  EXPECT_EQ(kv["cpu_count"], "4");
  EXPECT_EQ(kv["mem_total_mb"], "8000");
  EXPECT_EQ(kv["boot_id"], "0a1b2c3d-1111-2222-3333-444455556666");
  EXPECT_EQ(kv["boot_time"], "2025-10-31T02:39:59Z");  // now - 3600.5 s uptime
  EXPECT_EQ(kv["updated_at"], "2025-10-31T03:40:00Z");
  EXPECT_FALSE(kv["hostname"].empty());
  EXPECT_FALSE(kv["kernel"].empty());
  EXPECT_EQ(std::get<MetaUpdate>(records[1]).key, "boot_id");
  EXPECT_EQ(std::get<MetaUpdate>(records[2]).value, "9.9.9");
}

TEST_F(CollectorTest, InventoryToleratesMissingFiles) {
  tree.remove("proc/uptime");
  tree.remove("proc/cpuinfo");
  std::vector<Record> records;
  InventoryCollector collector(std::chrono::hours(24), tree.path("etc/missing"), "1",
                               [&](Record r) { records.push_back(std::move(r)); });
  auto c = ctx();
  collector.collect(c);
  const auto& items = std::get<InventoryUpdate>(records[0]).items;
  std::map<std::string, std::string> kv(items.begin(), items.end());
  EXPECT_EQ(kv["os_pretty_name"], "unknown");
  EXPECT_GT(std::stoi(kv["cpu_count"]), 0);  // falls back to sysconf
  EXPECT_EQ(kv.count("boot_time"), 0U);
}

}  // namespace
}  // namespace syssage
