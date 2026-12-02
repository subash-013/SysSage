#pragma once

#include <chrono>
#include <memory>
#include <optional>
#include <set>
#include <string>
#include <string_view>
#include <vector>

#include "syssage/collectors/collector.hpp"

namespace syssage {

struct FailedUnit {
  std::string name;
  std::string sub_state;
};

// Source of the currently failed systemd units (injectable for tests).
class IUnitSource {
 public:
  virtual ~IUnitSource() = default;
  // nullopt when the units cannot be listed at all.
  [[nodiscard]] virtual std::optional<std::vector<FailedUnit>> list_failed() = 0;
};

// Parses `systemctl --failed --no-legend --plain` output.
[[nodiscard]] std::vector<FailedUnit> parse_systemctl_failed(std::string_view output);

// sd-bus `ListUnitsFiltered(["failed"])` (falling back to ListUnits), and, only when no bus
// connection is possible, the documented `systemctl --failed` fallback (spec 7.7).
class SystemdUnitSource final : public IUnitSource {
 public:
  SystemdUnitSource();
  ~SystemdUnitSource() override;
  SystemdUnitSource(const SystemdUnitSource&) = delete;
  SystemdUnitSource& operator=(const SystemdUnitSource&) = delete;

  [[nodiscard]] std::optional<std::vector<FailedUnit>> list_failed() override;

 private:
  struct Impl;
  [[nodiscard]] std::optional<std::vector<FailedUnit>> list_via_bus();
  [[nodiscard]] std::optional<std::vector<FailedUnit>> list_via_systemctl() const;

  std::unique_ptr<Impl> impl_;
};

// Emits `service_failed` (source systemd) only when a unit newly enters the failed state.
// The first poll only primes the set of already-failed units.
class FailedUnitsCollector final : public ICollector {
 public:
  FailedUnitsCollector(std::chrono::milliseconds interval, std::unique_ptr<IUnitSource> units)
      : interval_(interval), units_(std::move(units)) {}

  [[nodiscard]] std::string_view name() const override { return "failed_units"; }
  [[nodiscard]] std::chrono::milliseconds interval() const override { return interval_; }
  void collect(CollectorContext& ctx) override;

 private:
  std::chrono::milliseconds interval_;
  std::unique_ptr<IUnitSource> units_;
  std::set<std::string> known_failed_;
  bool primed_ = false;
  bool error_reported_ = false;
};

}  // namespace syssage
