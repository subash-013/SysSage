#pragma once

#include <chrono>
#include <functional>
#include <string>

#include "syssage/collectors/collector.hpp"
#include "syssage/storage/writer_thread.hpp"

namespace syssage {

// Host facts written at startup and refreshed daily (spec 7.8). Writes `inventory` rows through
// the writer queue; also publishes schema_meta keys boot_id / daemon_version.
class InventoryCollector final : public ICollector {
 public:
  using RecordFn = std::function<void(Record)>;

  InventoryCollector(std::chrono::milliseconds interval, std::string os_release_path,
                     std::string daemon_version, RecordFn emit)
      : interval_(interval),
        os_release_path_(std::move(os_release_path)),
        daemon_version_(std::move(daemon_version)),
        emit_(std::move(emit)) {}

  [[nodiscard]] std::string_view name() const override { return "inventory"; }
  [[nodiscard]] std::chrono::milliseconds interval() const override { return interval_; }
  void collect(CollectorContext& ctx) override;

 private:
  std::chrono::milliseconds interval_;
  std::string os_release_path_;
  std::string daemon_version_;
  RecordFn emit_;
};

}  // namespace syssage
