#include "syssage/collectors/cpu_mem.hpp"

#include "syssage/util/fd.hpp"

namespace syssage {

void CpuMemCollector::collect(CollectorContext& ctx) {
  MetricSample sample;
  sample.ts_ms = ctx.clock.wall_ms();
  std::string problem;

  if (read_file_into(ctx.proc_root + "/stat", buffer_)) {
    if (const auto times = proc::parse_cpu_stat(buffer_)) {
      if (prev_cpu_) sample.cpu_pct = proc::cpu_percent(*prev_cpu_, *times);
      prev_cpu_ = times;
    } else {
      problem = "cannot parse /proc/stat";
    }
  } else {
    problem = "cannot read /proc/stat";
  }

  if (read_file_into(ctx.proc_root + "/meminfo", buffer_)) {
    if (const auto memory_info = proc::parse_meminfo(buffer_)) {
      MemSample mem;
      constexpr double kKbPerMb = 1024.0;
      mem.total_mb = static_cast<double>(memory_info->total_kb) / kKbPerMb;
      mem.avail_mb = static_cast<double>(memory_info->available_kb) / kKbPerMb;
      mem.used_pct = 100.0 * (1.0 - static_cast<double>(memory_info->available_kb) /
                                        static_cast<double>(memory_info->total_kb));
      mem.swap_used_mb =
          static_cast<double>(memory_info->swap_total_kb - memory_info->swap_free_kb) / kKbPerMb;
      sample.mem = mem;
    } else {
      problem = "cannot parse /proc/meminfo";
    }
  } else {
    problem = "cannot read /proc/meminfo";
  }

  if (read_file_into(ctx.proc_root + "/loadavg", buffer_)) {
    if (const auto load = proc::parse_loadavg(buffer_)) {
      sample.load = LoadSample{load->l1, load->l5, load->l15};
    } else {
      problem = "cannot parse /proc/loadavg";
    }
  } else {
    problem = "cannot read /proc/loadavg";
  }

  if (!problem.empty()) {
    if (!error_reported_) emit_collector_error(ctx, name(), problem);
    error_reported_ = true;
  } else {
    error_reported_ = false;
  }
  ctx.sink.on_sample(std::move(sample));
}

}  // namespace syssage
