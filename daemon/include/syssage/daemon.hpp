#pragma once

#include "syssage/collectors/collector.hpp"
#include "syssage/config.hpp"
#include "syssage/pipeline/minute_aggregator.hpp"
#include "syssage/pipeline/snapshot_builder.hpp"
#include "syssage/pipeline/trigger_engine.hpp"
#include "syssage/storage/writer_thread.hpp"

namespace syssage {

// Fans collector output out to the pipeline and the writer queue:
//   sample -> SnapshotBuilder, MinuteAggregator (-> metrics_1m row), TriggerEngine (-> events)
//   event  -> trigger context enrichment, recent-log ring buffer, writer queue
class RecordRouter final : public RecordSink {
 public:
  RecordRouter(const Config& config, RecordQueue& queue, const IClock& clock);

  void on_sample(MetricSample sample) override;
  void on_event(Event event) override;
  void attach_context(Event& event) override;

  // Queues a record for the writer thread. Only info events may be dropped on overflow.
  void push(Record record);
  // Writes the partial minute in progress (shutdown).
  void flush_aggregator();

 private:
  RecordQueue& queue_;
  const IClock& clock_;
  SnapshotBuilder snapshot_;
  MinuteAggregator aggregator_;
  TriggerEngine triggers_;
};

// Creates the events database and its schema (idempotent, never drops data), then returns the
// process exit code. Used by `syssage-daemon --init-db` so setup can finish before startup.
[[nodiscard]] int initialise_database(const Config& config);

// Runs the daemon until SIGINT/SIGTERM. Returns the process exit code.
[[nodiscard]] int run_daemon(const Config& config);

}  // namespace syssage
