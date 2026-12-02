#pragma once

#include <chrono>
#include <string>
#include <string_view>

#include "syssage/types.hpp"
#include "syssage/util/time.hpp"

namespace syssage {

// Receives everything collectors produce.
class RecordSink {
 public:
  virtual ~RecordSink() = default;
  // Metric sample -> SnapshotBuilder / MinuteAggregator / TriggerEngine.
  virtual void on_sample(MetricSample sample) = 0;
  // Event -> writer queue (after trigger enrichment).
  virtual void on_event(Event event) = 0;
  // Attaches a context snapshot to trigger-type events (oom_kill, service_failed) immediately,
  // so that events held back by the deduper still carry the state at detection time.
  virtual void attach_context(Event& event) { (void)event; }
};

// What a collector needs from the outside world. Roots are configurable for test fixtures.
struct CollectorContext {
  const IClock& clock;
  const std::string& proc_root;
  const std::string& sys_root;
  RecordSink& sink;
};

class ICollector {
 public:
  virtual ~ICollector() = default;
  [[nodiscard]] virtual std::string_view name() const = 0;
  // 0 => event-driven (journal).
  [[nodiscard]] virtual std::chrono::milliseconds interval() const = 0;
  // Called on the reactor thread. Must not throw and must not block for long.
  virtual void collect(CollectorContext& ctx) = 0;
};

// Emits a `collector_error` event (topic services, severity warning).
void emit_collector_error(CollectorContext& ctx, std::string_view collector,
                          const std::string& message);

}  // namespace syssage
