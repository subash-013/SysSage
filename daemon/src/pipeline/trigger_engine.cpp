#include "syssage/pipeline/trigger_engine.hpp"

#include <cstdio>

#include "syssage/util/json.hpp"

namespace syssage {
namespace {

std::string fixed1(double value) {
  char buf[32];
  std::snprintf(buf, sizeof(buf), "%.1f", value);
  return buf;
}

std::string gb(double mb) {
  return fixed1(mb / 1024.0);
}

}  // namespace

TriggerEngine::TriggerEngine(const TriggersConfig& config, int sample_interval_s,
                             const SnapshotBuilder& snapshot)
    : config_(config), sample_interval_s_(sample_interval_s), snapshot_(snapshot) {}

bool TriggerEngine::evaluate(const std::string& key, bool condition, int required_samples,
                             int64_t cooldown_s, int64_t now_ms, int64_t* streak_ms) {
  State& state = states_[key];
  if (!condition) {
    state.streak = 0;
    state.armed = true;  // the condition cleared: re-arm
    return false;
  }
  if (state.streak == 0) state.streak_start_ms = now_ms;
  ++state.streak;
  if (streak_ms != nullptr) {
    *streak_ms = (now_ms - state.streak_start_ms) + static_cast<int64_t>(sample_interval_s_) * 1000;
  }
  if (state.streak < required_samples || !state.armed) return false;
  if (state.last_fired_ms && now_ms - *state.last_fired_ms < cooldown_s * 1000) return false;
  state.armed = false;
  state.last_fired_ms = now_ms;
  return true;
}

Event TriggerEngine::make_event(int64_t now_ms, Topic topic, Severity severity,
                                std::string_view type, std::string message,
                                std::string fields_json) const {
  Event event;
  event.ts = now_ms;
  event.topic = topic;
  event.severity = severity;
  event.source = std::string(source::kTrigger);
  event.type = std::string(type);
  event.message = std::move(message);
  event.fields_json = std::move(fields_json);
  event.context_json = snapshot_.build(now_ms);
  return event;
}

void TriggerEngine::check_cpu(const MetricSample& sample, std::vector<Event>& out) {
  if (!sample.cpu_pct) return;
  int64_t streak_ms = 0;
  const bool cond = *sample.cpu_pct >= config_.cpu_high_pct;
  if (!evaluate("cpu_high", cond, config_.cpu_high_samples, config_.cooldown_s, sample.ts_ms,
                &streak_ms)) {
    return;
  }
  const int64_t secs = streak_ms / 1000;
  nlohmann::json fields = {{"trigger", "cpu_high"},
                           {"value", round1(*sample.cpu_pct)},
                           {"threshold", config_.cpu_high_pct},
                           {"duration_s", secs}};
  out.push_back(make_event(sample.ts_ms, Topic::kCpu, Severity::kWarning, event_type::kCpuHigh,
                           "CPU high: " + fixed1(*sample.cpu_pct) + "% busy (threshold " +
                               fixed1(config_.cpu_high_pct) + "%) for " + std::to_string(secs) +
                               " s",
                           dump_json(fields)));
}

void TriggerEngine::check_memory(const MetricSample& sample, std::vector<Event>& out) {
  if (!sample.mem || sample.mem->total_mb <= 0) return;
  const MemSample& mem = *sample.mem;
  const double avail_pct = 100.0 * mem.avail_mb / mem.total_mb;
  int64_t streak_ms = 0;
  if (!evaluate("memory_low", avail_pct <= config_.mem_avail_low_pct, config_.mem_low_samples,
                config_.cooldown_s, sample.ts_ms, &streak_ms)) {
    return;
  }
  const int64_t secs = streak_ms / 1000;
  nlohmann::json fields = {{"trigger", "memory_low"},
                           {"mem_avail_pct", round1(avail_pct)},
                           {"threshold_pct", config_.mem_avail_low_pct},
                           {"duration_s", secs}};
  out.push_back(make_event(sample.ts_ms, Topic::kMemory, Severity::kError, event_type::kMemoryLow,
                           "Memory pressure: " + gb(mem.total_mb - mem.avail_mb) + " GB of " +
                               gb(mem.total_mb) + " GB used, MemAvailable " + fixed1(avail_pct) +
                               "% for " + std::to_string(secs) + " s",
                           dump_json(fields)));
}

void TriggerEngine::check_pressure(const MetricSample& sample, std::vector<Event>& out) {
  if (!sample.psi) return;
  struct Resource {
    const char* key;
    const char* label;
    Topic topic;
    std::optional<double> value;
    double threshold;
  };
  const Resource resources[] = {
      {"cpu", "CPU", Topic::kCpu, sample.psi->cpu_some, config_.psi_cpu_some},
      {"memory", "Memory", Topic::kMemory, sample.psi->mem_some, config_.psi_mem_some},
      {"io", "I/O", Topic::kDisk, sample.psi->io_some, config_.psi_io_some},
  };
  for (const Resource& res : resources) {
    if (!res.value) continue;
    int64_t streak_ms = 0;
    if (!evaluate(std::string("pressure:") + res.key, *res.value > res.threshold,
                  config_.psi_samples, config_.cooldown_s, sample.ts_ms, &streak_ms)) {
      continue;
    }
    const int64_t secs = streak_ms / 1000;
    nlohmann::json fields = {{"trigger", "pressure_high"},
                             {"resource", res.key},
                             {"some_avg10", round1(*res.value)},
                             {"threshold", res.threshold},
                             {"duration_s", secs}};
    out.push_back(make_event(sample.ts_ms, res.topic, Severity::kWarning, event_type::kPressureHigh,
                             std::string(res.label) + " pressure: PSI some avg10 " +
                                 fixed1(*res.value) + "% (threshold " + fixed1(res.threshold) +
                                 "%) for " + std::to_string(secs) + " s",
                             dump_json(fields)));
  }
}

void TriggerEngine::check_disk(const MetricSample& sample, std::vector<Event>& out) {
  if (!sample.disk_usage) return;
  for (const MountUsage& mount : sample.disk_usage->mounts) {
    if (!evaluate("disk:" + mount.mount, mount.used_pct >= config_.disk_used_pct, 1,
                  config_.disk_cooldown_s, sample.ts_ms)) {
      continue;
    }
    nlohmann::json fields = {{"trigger", "disk_space_high"},
                             {"mount", mount.mount},
                             {"used_pct", round1(mount.used_pct)},
                             {"threshold", config_.disk_used_pct}};
    out.push_back(make_event(sample.ts_ms, Topic::kDisk,
                             mount.used_pct >= 95.0 ? Severity::kError : Severity::kWarning,
                             event_type::kDiskSpaceHigh,
                             "Disk space high: " + mount.mount + " is " + fixed1(mount.used_pct) +
                                 "% full (threshold " + fixed1(config_.disk_used_pct) + "%)",
                             dump_json(fields)));
  }
}

std::vector<Event> TriggerEngine::on_sample(const MetricSample& sample) {
  std::vector<Event> events;
  check_cpu(sample, events);
  check_memory(sample, events);
  check_pressure(sample, events);
  check_disk(sample, events);
  return events;
}

void TriggerEngine::enrich(Event& event, int64_t now_ms) const {
  if (event.type == event_type::kOomKill || event.type == event_type::kServiceFailed) {
    event.context_json = snapshot_.build(now_ms);
  }
}

}  // namespace syssage
