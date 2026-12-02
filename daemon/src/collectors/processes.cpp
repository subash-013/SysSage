#include "syssage/collectors/processes.hpp"

#include <dirent.h>

#include <algorithm>
#include <memory>

#include "syssage/util/fd.hpp"
#include "syssage/util/json.hpp"
#include "syssage/util/proc_parser.hpp"

namespace syssage {
namespace {

struct DirCloser {
  void operator()(DIR* dir) const { ::closedir(dir); }
};

bool is_pid_dir(const char* name) {
  if (name[0] == '\0') return false;
  for (const char* p = name; *p != '\0'; ++p) {
    if (*p < '0' || *p > '9') return false;
  }
  return true;
}

template <typename Less>
std::vector<ProcInfo> top_n(const std::vector<ProcInfo>& all, std::size_t count, Less less) {
  std::vector<ProcInfo> top(std::min(count, all.size()));
  std::partial_sort_copy(all.begin(), all.end(), top.begin(), top.end(), less);
  return top;
}

}  // namespace

void ProcessesCollector::collect(CollectorContext& ctx) {
  const std::unique_ptr<DIR, DirCloser> dir(::opendir(ctx.proc_root.c_str()));
  if (!dir) {
    if (!error_reported_) emit_collector_error(ctx, name(), "cannot open " + ctx.proc_root);
    error_reported_ = true;
    return;
  }
  error_reported_ = false;

  const int64_t now_mono = ctx.clock.mono_ms();
  const bool primed = prev_mono_ms_.has_value();
  const int64_t dt_ms = primed ? now_mono - *prev_mono_ms_ : 0;
  const double dt_s = static_cast<double>(dt_ms) / 1000.0;

  std::unordered_map<int64_t, Prev> current;
  std::vector<ProcInfo> all;
  double total_cpu = 0;

  while (const dirent* entry = ::readdir(dir.get())) {
    if (!is_pid_dir(entry->d_name)) continue;
    const std::string path = ctx.proc_root + "/" + entry->d_name + "/stat";
    if (!read_file_into(path, buffer_)) continue;  // the process exited meanwhile
    const auto stat = proc::parse_pid_stat(buffer_);
    if (!stat) continue;

    const uint64_t ticks = stat->utime + stat->stime;
    current[stat->pid] = Prev{stat->starttime, ticks};

    double cpu_pct = 0;
    if (primed && dt_s > 0) {
      const auto it = prev_.find(stat->pid);
      uint64_t delta = ticks;  // unseen (or reused) pid: it started during this interval
      if (it != prev_.end() && it->second.starttime == stat->starttime) {
        delta = proc::counter_delta(it->second.ticks, ticks).value_or(0);
      }
      cpu_pct = static_cast<double>(delta) / (static_cast<double>(clk_tck_) * dt_s) * 100.0;
    }
    total_cpu += cpu_pct;

    ProcInfo info;
    info.pid = stat->pid;
    info.name = sanitize_text(stat->comm);
    info.cpu_pct = cpu_pct;
    info.rss_mb =
        static_cast<double>(stat->rss_pages) * static_cast<double>(page_size_) / (1024.0 * 1024.0);
    info.threads = stat->num_threads;
    info.state = stat->state;
    all.push_back(std::move(info));
  }
  prev_ = std::move(current);
  prev_mono_ms_ = now_mono;

  ProcessSample procs;
  procs.total_cpu_pct = total_cpu;
  procs.top_cpu = top_n(all, kTopN, [](const ProcInfo& a, const ProcInfo& b) {
    return a.cpu_pct != b.cpu_pct ? a.cpu_pct > b.cpu_pct : a.pid < b.pid;
  });
  procs.top_cpu.erase(std::remove_if(procs.top_cpu.begin(), procs.top_cpu.end(),
                                     [](const ProcInfo& p) { return p.cpu_pct <= 0.0; }),
                      procs.top_cpu.end());
  procs.top_mem = top_n(all, kTopN, [](const ProcInfo& a, const ProcInfo& b) {
    return a.rss_mb != b.rss_mb ? a.rss_mb > b.rss_mb : a.pid < b.pid;
  });

  MetricSample sample;
  sample.ts_ms = ctx.clock.wall_ms();
  sample.procs = std::move(procs);
  ctx.sink.on_sample(std::move(sample));
}

}  // namespace syssage
