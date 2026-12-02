#include "syssage/util/proc_parser.hpp"

#include <gtest/gtest.h>

#include "test_support.hpp"

namespace syssage::proc {
namespace {

using testing::read_fixture;

TEST(ProcParser, NumberParsing) {
  EXPECT_EQ(parse_u64("123"), 123U);
  EXPECT_FALSE(parse_u64("12x"));
  EXPECT_FALSE(parse_u64(""));
  EXPECT_FALSE(parse_u64("-1"));
  EXPECT_DOUBLE_EQ(*parse_double("1.25"), 1.25);
  EXPECT_FALSE(parse_double("abc"));
  EXPECT_FALSE(parse_double("nan"));
}

TEST(ProcParser, CpuStat) {
  const auto times = parse_cpu_stat(read_fixture("proc/stat"));
  ASSERT_TRUE(times);
  EXPECT_EQ(times->idle_all, 850U);  // idle 800 + iowait 50
  EXPECT_EQ(times->total, 1000U);
}

TEST(ProcParser, CpuStatIgnoresPerCpuLinesAndRejectsGarbage) {
  EXPECT_FALSE(parse_cpu_stat("cpu0 1 2 3 4 5 6 7 8\n"));
  EXPECT_FALSE(parse_cpu_stat(""));
  EXPECT_FALSE(parse_cpu_stat("cpu  1 2\n"));                      // too few fields
  EXPECT_FALSE(parse_cpu_stat("cpu  a b c d e\n"));                // not numbers
  const auto older_kernel = parse_cpu_stat("cpu  10 0 5 80 5\n");  // no irq/softirq/steal
  ASSERT_TRUE(older_kernel);
  EXPECT_EQ(older_kernel->total, 100U);
}

TEST(ProcParser, CpuPercentDeltaMath) {
  const CpuTimes prev{850, 1000};
  const CpuTimes cur{900, 1300};  // 300 ticks, 50 idle
  EXPECT_NEAR(*cpu_percent(prev, cur), 100.0 * (1.0 - 50.0 / 300.0), 1e-9);
  EXPECT_FALSE(cpu_percent(cur, cur));                       // no progress
  EXPECT_FALSE(cpu_percent(cur, prev));                      // counter went backwards
  EXPECT_DOUBLE_EQ(*cpu_percent(prev, {850, 1100}), 100.0);  // fully busy
  EXPECT_DOUBLE_EQ(*cpu_percent(prev, {950, 1100}), 0.0);    // fully idle
}

TEST(ProcParser, Meminfo) {
  const auto info = parse_meminfo(read_fixture("proc/meminfo"));
  ASSERT_TRUE(info);
  EXPECT_EQ(info->total_kb, 8192000U);
  EXPECT_EQ(info->available_kb, 4096000U);
  EXPECT_EQ(info->swap_total_kb, 2097152U);
  EXPECT_EQ(info->swap_free_kb, 1048576U);
}

TEST(ProcParser, MeminfoFallbackWithoutMemAvailable) {
  const auto info =
      parse_meminfo("MemTotal: 1000 kB\nMemFree: 100 kB\nBuffers: 10 kB\nCached: 40 kB\n");
  ASSERT_TRUE(info);
  EXPECT_EQ(info->available_kb, 150U);
  EXPECT_EQ(info->swap_total_kb, 0U);
}

TEST(ProcParser, MeminfoMalformed) {
  EXPECT_FALSE(parse_meminfo(""));
  EXPECT_FALSE(parse_meminfo("MemAvailable: 5 kB\n"));
  EXPECT_FALSE(parse_meminfo("MemTotal: abc kB\nMemAvailable: 5 kB\n"));
  EXPECT_FALSE(parse_meminfo("MemTotal: 0 kB\nMemAvailable: 0 kB\n"));
  const auto clamped =
      parse_meminfo("MemTotal: 10 kB\nMemAvailable: 50 kB\nSwapTotal: 5 kB\nSwapFree: 9 kB\n");
  ASSERT_TRUE(clamped);
  EXPECT_EQ(clamped->available_kb, 10U);
  EXPECT_EQ(clamped->swap_free_kb, 5U);
}

TEST(ProcParser, Loadavg) {
  const auto load = parse_loadavg(read_fixture("proc/loadavg"));
  ASSERT_TRUE(load);
  EXPECT_DOUBLE_EQ(load->l1, 0.52);
  EXPECT_DOUBLE_EQ(load->l5, 0.58);
  EXPECT_DOUBLE_EQ(load->l15, 0.59);
  EXPECT_FALSE(parse_loadavg("garbage"));
  EXPECT_FALSE(parse_loadavg(""));
}

TEST(ProcParser, Psi) {
  const auto mem = parse_psi(read_fixture("proc/pressure/memory"));
  ASSERT_TRUE(mem);
  EXPECT_DOUBLE_EQ(*mem->some_avg10, 2.25);
  EXPECT_DOUBLE_EQ(*mem->full_avg10, 0.75);
}

TEST(ProcParser, PsiWithoutFullLineAndMalformed) {
  const auto cpu = parse_psi("some avg10=12.50 avg60=1 avg300=1 total=1\n");
  ASSERT_TRUE(cpu);
  EXPECT_DOUBLE_EQ(*cpu->some_avg10, 12.5);
  EXPECT_FALSE(cpu->full_avg10);
  EXPECT_FALSE(parse_psi(""));
  EXPECT_FALSE(parse_psi("nonsense line\n"));
  EXPECT_FALSE(parse_psi("some avg60=1.0\n"));
}

TEST(ProcParser, DiskstatsParsesAllDevicesAndSkipsMalformed) {
  const std::string content = read_fixture("proc/diskstats") + "garbage line\n 8 1 sdb 1 2 3\n";
  const auto stats = parse_diskstats(content);
  ASSERT_EQ(stats.size(), 6U);
  EXPECT_EQ(stats[1].name, "nvme0n1");
  EXPECT_EQ(stats[1].sectors_read, 20000U);
  EXPECT_EQ(stats[1].sectors_written, 40000U);
  EXPECT_EQ(stats[1].io_ticks_ms, 600U);
  EXPECT_EQ(stats[3].name, "sda");
}

TEST(ProcParser, NetDev) {
  const auto stats = parse_net_dev(read_fixture("proc/net/dev"));
  ASSERT_EQ(stats.size(), 4U);
  EXPECT_EQ(stats[1].name, "eth0");
  EXPECT_EQ(stats[1].rx_bytes, 1048576U);
  EXPECT_EQ(stats[1].rx_errs, 1U);
  EXPECT_EQ(stats[1].rx_drop, 2U);
  EXPECT_EQ(stats[1].tx_bytes, 524288U);
  EXPECT_EQ(stats[1].tx_errs, 3U);
  EXPECT_EQ(stats[1].tx_drop, 4U);
  EXPECT_EQ(stats[3].name, "wlan0");  // no space after the colon
  EXPECT_EQ(stats[3].rx_bytes, 2048U);
}

TEST(ProcParser, NetDevMalformedLinesSkipped) {
  EXPECT_TRUE(parse_net_dev("").empty());
  EXPECT_TRUE(parse_net_dev("eth0: 1 2 3\n").empty());
  EXPECT_TRUE(parse_net_dev("eth0: a b c d e f g h i j k l\n").empty());
}

TEST(ProcParser, PidStatSimple) {
  const auto stat = parse_pid_stat(read_fixture("proc/1/stat"));
  ASSERT_TRUE(stat);
  EXPECT_EQ(stat->pid, 1);
  EXPECT_EQ(stat->comm, "systemd");
  EXPECT_EQ(stat->state, 'S');
  EXPECT_EQ(stat->utime, 150U);
  EXPECT_EQ(stat->stime, 50U);
  EXPECT_EQ(stat->num_threads, 1);
  EXPECT_EQ(stat->starttime, 100U);
  EXPECT_EQ(stat->rss_pages, 2500);
}

TEST(ProcParser, PidStatCommWithSpacesAndParentheses) {
  const auto stat = parse_pid_stat(read_fixture("proc/42/stat"));
  ASSERT_TRUE(stat);
  EXPECT_EQ(stat->pid, 42);
  EXPECT_EQ(stat->comm, "my (weird) app");
  EXPECT_EQ(stat->state, 'R');
  EXPECT_EQ(stat->utime, 1000U);
  EXPECT_EQ(stat->stime, 500U);
  EXPECT_EQ(stat->num_threads, 8);
  EXPECT_EQ(stat->starttime, 2000U);
  EXPECT_EQ(stat->rss_pages, 51200);
}

TEST(ProcParser, PidStatCommEndingWithParenthesis) {
  const std::string line =
      "5 (a)b) Z 1 5 5 0 -1 0 0 0 0 0 7 8 0 0 20 0 3 0 99 0 11 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 "
      "0 0 0 0\n";
  const auto stat = parse_pid_stat(line);
  ASSERT_TRUE(stat);
  EXPECT_EQ(stat->comm, "a)b");
  EXPECT_EQ(stat->utime, 7U);
  EXPECT_EQ(stat->stime, 8U);
  EXPECT_EQ(stat->rss_pages, 11);
}

TEST(ProcParser, PidStatMalformed) {
  EXPECT_FALSE(parse_pid_stat(""));
  EXPECT_FALSE(parse_pid_stat("1 systemd S 0\n"));        // no parentheses
  EXPECT_FALSE(parse_pid_stat("1 (systemd) S 0 1 1\n"));  // too few fields
  EXPECT_FALSE(parse_pid_stat("abc (x) S 0 1 1 0 -1 0 0 0 0 0 1 1 0 0 20 0 1 0 1 0 0\n"));
  EXPECT_FALSE(parse_pid_stat(") (x\n"));
}

TEST(ProcParser, MountsDecodeOctalEscapes) {
  const auto mounts = parse_mounts(read_fixture("proc/mounts") + "bad\n");
  ASSERT_EQ(mounts.size(), 7U);
  EXPECT_EQ(mounts[2].device, "/dev/nvme0n1p2");
  EXPECT_EQ(mounts[2].mount_point, "/");
  EXPECT_EQ(mounts[2].fs_type, "ext4");
  EXPECT_EQ(mounts[4].mount_point, "/mnt/my data");
  EXPECT_EQ(mounts[4].fs_type, "xfs");
}

TEST(ProcParser, OsReleaseUptimeCpuinfo) {
  EXPECT_EQ(parse_os_release_pretty_name(read_fixture("etc/os-release")),
            "Fake Linux 1.0 (Testing)");
  EXPECT_EQ(parse_os_release_pretty_name("PRETTY_NAME='Single Quoted'\n"), "Single Quoted");
  EXPECT_FALSE(parse_os_release_pretty_name("ID=x\n"));
  EXPECT_DOUBLE_EQ(*parse_uptime(read_fixture("proc/uptime")), 3600.5);
  EXPECT_FALSE(parse_uptime("x"));
  EXPECT_EQ(count_cpuinfo_processors(read_fixture("proc/cpuinfo")), 4);
  EXPECT_EQ(count_cpuinfo_processors(""), 0);
}

TEST(ProcParser, RateHelpers) {
  EXPECT_EQ(counter_delta(5, 9), 4U);
  EXPECT_FALSE(counter_delta(9, 5));
  EXPECT_DOUBLE_EQ(kbps_from_bytes(1024 * 500, 5000), 100.0);
  EXPECT_DOUBLE_EQ(kbps_from_bytes(100, 0), 0.0);
  EXPECT_DOUBLE_EQ(util_pct_from_ticks(1000, 5000), 20.0);
  EXPECT_DOUBLE_EQ(util_pct_from_ticks(9000, 5000), 100.0);  // capped
}

}  // namespace
}  // namespace syssage::proc
