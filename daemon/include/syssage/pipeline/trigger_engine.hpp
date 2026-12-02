#pragma once

#include <cstdint>
#include <optional>
#include <string>
#include <unordered_map>
#include <vector>

#include "syssage/config.hpp"
#include "syssage/pipeline/snapshot_builder.hpp"
#include "syssage/types.hpp"

namespace syssage {

// Turns metric samples into trigger events carrying a context snapshot (spec 8.2).
//  - a condition must hold for N consecutive samples,
//  - hysteresis: after firing, the condition must clear once before the trigger re-arms,
//  - cooldown: minimum time between two firings of the same trigger.
class TriggerEngine {
 public:
  TriggerEngine(const TriggersConfig& config, int sample_interval_s,
                const SnapshotBuilder& snapshot);

  // The SnapshotBuilder must already include `sample`. Returns events to store (may be empty).
  [[nodiscard]] std::vector<Event> on_sample(const MetricSample& sample);

  // Attaches a context snapshot to journal / systemd driven trigger events (OOM kill, service
  // failed). These are not subject to cooldown: every distinct failure is worth recording.
  void enrich(Event& event, int64_t now_ms) const;

 private:
  struct State {
    int streak = 0;
    int64_t streak_start_ms = 0;
    bool armed = true;
    std::optional<int64_t> last_fired_ms;
  };

  // Returns true if the trigger fires now.
  bool evaluate(const std::string& key, bool condition, int required_samples, int64_t cooldown_s,
                int64_t now_ms, int64_t* streak_ms = nullptr);
  [[nodiscard]] Event make_event(int64_t now_ms, Topic topic, Severity severity,
                                 std::string_view type, std::string message,
                                 std::string fields_json) const;

  void check_cpu(const MetricSample& sample, std::vector<Event>& out);
  void check_memory(const MetricSample& sample, std::vector<Event>& out);
  void check_pressure(const MetricSample& sample, std::vector<Event>& out);
  void check_disk(const MetricSample& sample, std::vector<Event>& out);

  TriggersConfig config_;
  int sample_interval_s_;
  const SnapshotBuilder& snapshot_;
  std::unordered_map<std::string, State> states_;
};

}  // namespace syssage
