#include "syssage/pipeline/minute_aggregator.hpp"

#include <gtest/gtest.h>

namespace syssage {
namespace {

constexpr int64_t kMinute0 = 1'761'882'000'000;  // a minute boundary (ms)

MetricSample cpumem(int64_t ts, double cpu, double load1, double used_pct, double avail_mb,
                    double swap_mb) {
  MetricSample s;
  s.ts_ms = ts;
  s.cpu_pct = cpu;
  s.load = LoadSample{load1, 0, 0};
  s.mem = MemSample{1000, avail_mb, used_pct, swap_mb};
  return s;
}

TEST(MinuteAggregator, AveragesAndMaximaOverAMinute) {
  MinuteAggregator agg;
  EXPECT_FALSE(agg.on_sample(cpumem(kMinute0 + 5000, 10, 1.0, 50, 500, 10)));
  EXPECT_FALSE(agg.on_sample(cpumem(kMinute0 + 10000, 30, 3.0, 70, 300, 40)));
  EXPECT_FALSE(agg.on_sample(cpumem(kMinute0 + 15000, 20, 2.0, 60, 400, 20)));

  const auto row = agg.on_sample(cpumem(kMinute0 + 60000, 99, 9, 99, 1, 99));  // next minute
  ASSERT_TRUE(row);
  EXPECT_EQ(row->ts_minute, kMinute0 / 1000);
  EXPECT_EQ(row->samples, 3);
  EXPECT_DOUBLE_EQ(*row->cpu_pct_avg, 20.0);
  EXPECT_DOUBLE_EQ(*row->cpu_pct_max, 30.0);
  EXPECT_DOUBLE_EQ(*row->load1_avg, 2.0);
  EXPECT_DOUBLE_EQ(*row->load1_max, 3.0);
  EXPECT_DOUBLE_EQ(*row->mem_used_pct_avg, 60.0);
  EXPECT_DOUBLE_EQ(*row->mem_used_pct_max, 70.0);
  EXPECT_DOUBLE_EQ(*row->mem_avail_mb_min, 300.0);
  EXPECT_DOUBLE_EQ(*row->swap_used_mb_max, 40.0);
  // Nothing from the other collectors: everything else is NULL.
  EXPECT_FALSE(row->psi_cpu_some_max);
  EXPECT_FALSE(row->disk_read_kbps_avg);
  EXPECT_FALSE(row->net_rx_kbps_avg);
  EXPECT_FALSE(row->net_errdrop_total);
  EXPECT_FALSE(row->top_cpu_json);
  EXPECT_FALSE(row->disk_used_pct_max);
}

TEST(MinuteAggregator, FirstCpuSampleWithoutPercentageStillCountsAsSample) {
  MinuteAggregator agg;
  MetricSample primer;
  primer.ts_ms = kMinute0 + 1000;
  primer.mem = MemSample{1000, 500, 50, 0};
  (void)agg.on_sample(primer);
  const auto row = agg.flush();
  ASSERT_TRUE(row);
  EXPECT_EQ(row->samples, 1);
  EXPECT_FALSE(row->cpu_pct_avg);
  EXPECT_TRUE(row->mem_used_pct_avg);
}

TEST(MinuteAggregator, PsiDiskNetworkAndUsage) {
  MinuteAggregator agg;
  MetricSample a = cpumem(kMinute0 + 5000, 1, 1, 1, 1, 1);
  a.psi = PsiSample{5.0, 2.0, 1.0, 7.0, std::nullopt};
  a.disk_io = DiskIoSample{100, 200, 30};
  a.net = NetSample{10, 20, 2};
  a.disk_usage = DiskUsageSample{{{"/", 71.5}}, 71.5, "/"};
  MetricSample b = cpumem(kMinute0 + 10000, 1, 1, 1, 1, 1);
  b.psi = PsiSample{9.0, 1.0, 4.0, 3.0, std::nullopt};
  b.disk_io = DiskIoSample{300, 100, 90};
  b.net = NetSample{30, 40, 3};
  (void)agg.on_sample(a);
  (void)agg.on_sample(b);
  const auto row = agg.flush();
  ASSERT_TRUE(row);
  EXPECT_DOUBLE_EQ(*row->psi_cpu_some_max, 9.0);
  EXPECT_DOUBLE_EQ(*row->psi_mem_some_max, 2.0);
  EXPECT_DOUBLE_EQ(*row->psi_mem_full_max, 4.0);
  EXPECT_DOUBLE_EQ(*row->psi_io_some_max, 7.0);
  EXPECT_FALSE(row->psi_io_full_max);  // never reported -> NULL
  EXPECT_DOUBLE_EQ(*row->disk_read_kbps_avg, 200.0);
  EXPECT_DOUBLE_EQ(*row->disk_read_kbps_max, 300.0);
  EXPECT_DOUBLE_EQ(*row->disk_write_kbps_avg, 150.0);
  EXPECT_DOUBLE_EQ(*row->disk_write_kbps_max, 200.0);
  EXPECT_DOUBLE_EQ(*row->disk_util_pct_max, 90.0);
  EXPECT_DOUBLE_EQ(*row->net_rx_kbps_avg, 20.0);
  EXPECT_DOUBLE_EQ(*row->net_rx_kbps_max, 30.0);
  EXPECT_DOUBLE_EQ(*row->net_tx_kbps_avg, 30.0);
  EXPECT_DOUBLE_EQ(*row->net_tx_kbps_max, 40.0);
  EXPECT_EQ(*row->net_errdrop_total, 5);
  EXPECT_DOUBLE_EQ(*row->disk_used_pct_max, 71.5);
}

TEST(MinuteAggregator, DiskUsageIsCarriedAcrossMinutes) {
  MinuteAggregator agg;
  MetricSample a = cpumem(kMinute0 + 5000, 1, 1, 1, 1, 1);
  a.disk_usage = DiskUsageSample{{{"/", 42.0}}, 42.0, "/"};
  (void)agg.on_sample(a);
  (void)agg.on_sample(cpumem(kMinute0 + 65000, 1, 1, 1, 1, 1));
  const auto row = agg.flush();
  ASSERT_TRUE(row);
  EXPECT_EQ(row->ts_minute, kMinute0 / 1000 + 60);
  EXPECT_DOUBLE_EQ(*row->disk_used_pct_max, 42.0);
}

ProcessSample procs(double total, const char* top_name, double rss) {
  ProcessSample p;
  p.total_cpu_pct = total;
  p.top_cpu = {ProcInfo{1, top_name, total, 1.0, 1, 'R'}};
  p.top_mem = {ProcInfo{2, "mem", 0.0, rss, 1, 'S'}};
  return p;
}

TEST(MinuteAggregator, TopCpuFromPeakSampleTopMemFromLatest) {
  MinuteAggregator agg;
  MetricSample a = cpumem(kMinute0 + 10000, 1, 1, 1, 1, 1);
  a.procs = procs(50, "calm", 100);
  MetricSample b = cpumem(kMinute0 + 20000, 1, 1, 1, 1, 1);
  b.procs = procs(300, "hog", 200);
  MetricSample c = cpumem(kMinute0 + 30000, 1, 1, 1, 1, 1);
  c.procs = procs(80, "later", 300);
  (void)agg.on_sample(a);
  (void)agg.on_sample(b);
  (void)agg.on_sample(c);
  const auto row = agg.flush();
  ASSERT_TRUE(row);
  EXPECT_NE(row->top_cpu_json->find("\"hog\""), std::string::npos);
  EXPECT_EQ(row->top_cpu_json->find("calm"), std::string::npos);
  EXPECT_NE(row->top_mem_json->find("\"rss_mb\":300.0"), std::string::npos);
}

TEST(MinuteAggregator, PartialMinuteFlushedAndNotDuplicated) {
  MinuteAggregator agg;
  EXPECT_FALSE(agg.flush());  // nothing yet
  (void)agg.on_sample(cpumem(kMinute0 + 5000, 10, 1, 1, 1, 1));
  const auto row = agg.flush();
  ASSERT_TRUE(row);
  EXPECT_EQ(row->samples, 1);
  EXPECT_FALSE(agg.flush());  // already flushed
}

TEST(MinuteAggregator, FlushIfElapsedWritesFinishedMinuteWithoutNewSample) {
  MinuteAggregator agg;
  (void)agg.on_sample(cpumem(kMinute0 + 5000, 10, 1, 1, 1, 1));
  EXPECT_FALSE(agg.flush_if_elapsed(kMinute0 + 59'000));
  const auto row = agg.flush_if_elapsed(kMinute0 + 60'000);
  ASSERT_TRUE(row);
  EXPECT_EQ(row->ts_minute, kMinute0 / 1000);
  EXPECT_FALSE(agg.flush_if_elapsed(kMinute0 + 61'000));
  EXPECT_FALSE(agg.on_sample(cpumem(kMinute0 + 65'000, 10, 1, 1, 1, 1)));  // starts a fresh minute
}

TEST(MinuteAggregator, EmptyMinuteProducesNoRow) {
  MinuteAggregator agg;
  MetricSample failed_only;
  failed_only.ts_ms = kMinute0 + 1000;
  failed_only.failed_units = std::vector<std::string>{};
  (void)agg.on_sample(failed_only);
  const auto row = agg.on_sample(cpumem(kMinute0 + 61'000, 1, 1, 1, 1, 1));
  EXPECT_FALSE(row);  // a sample carrying no aggregated metric does not create a row
}

}  // namespace
}  // namespace syssage
