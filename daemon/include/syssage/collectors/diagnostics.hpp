#pragma once

#include <functional>
#include <map>
#include <nlohmann/json.hpp>

#include "syssage/collectors/collector.hpp"

namespace syssage {

[[nodiscard]] nlohmann::json read_service_history(std::size_t offset);

// One bounded observation per minute, with entity identity and counter-interval metadata.
class DiagnosticsCollector final : public ICollector {
 public:
  using GpuReader = std::function<nlohmann::json()>;
  explicit DiagnosticsCollector(std::chrono::milliseconds interval, GpuReader gpu = {},
                                GpuReader services = {});
  [[nodiscard]] std::string_view name() const override { return "diagnostics"; }
  [[nodiscard]] std::chrono::milliseconds interval() const override { return interval_; }
  void collect(CollectorContext& ctx) override;

 private:
  using Json = nlohmann::json;
  void add(CollectorContext& ctx, std::string category, Topic topic, std::string entity,
           Json values, std::string status = "ok");
  void missing(CollectorContext& ctx, const std::string& category, Topic topic,
               const std::string& reason);
  void cpu_vm(CollectorContext& ctx);
  void disks(CollectorContext& ctx);
  void network(CollectorContext& ctx);
  void processes(CollectorContext& ctx);
  void cgroups(CollectorContext& ctx);
  void hardware(CollectorContext& ctx);
  void services(CollectorContext& ctx);
  Json rates(const std::string& key, const Json& counters);
  std::chrono::milliseconds interval_;
  GpuReader gpu_;
  GpuReader services_;
  std::map<std::string, Json> previous_, current_;
  std::map<std::string, int64_t> observed_ms_, rate_intervals_;
  std::map<std::string, std::string> availability_;
  std::map<std::string, int64_t> warnings_;
  std::optional<int64_t> previous_ms_;
  int64_t dt_ = 0;
  int64_t now_ms_ = 0;
  MetricSample sample_;
  std::map<std::string, Json> services_state_;
  std::size_t service_offset_ = 0;
  std::size_t cgroup_offset_ = 0;
};

}  // namespace syssage
