#pragma once

#include <chrono>
#include <optional>
#include <string>
#include <unordered_map>
#include <vector>

#include "syssage/collectors/collector.hpp"

namespace syssage {

// /proc/net/dev throughput and error/drop counters, excluding virtual interfaces (spec 7.4).
class NetworkCollector final : public ICollector {
 public:
  NetworkCollector(std::chrono::milliseconds interval, std::vector<std::string> exclude_prefixes)
      : interval_(interval), exclude_prefixes_(std::move(exclude_prefixes)) {}

  [[nodiscard]] std::string_view name() const override { return "network"; }
  [[nodiscard]] std::chrono::milliseconds interval() const override { return interval_; }
  void collect(CollectorContext& ctx) override;

 private:
  struct Prev {
    uint64_t rx_bytes = 0;
    uint64_t tx_bytes = 0;
    uint64_t errdrop = 0;
  };
  [[nodiscard]] bool excluded(const std::string& iface) const;

  std::chrono::milliseconds interval_;
  std::vector<std::string> exclude_prefixes_;
  std::unordered_map<std::string, Prev> prev_;
  std::optional<int64_t> prev_mono_ms_;
  std::string buffer_;
  bool error_reported_ = false;
};

}  // namespace syssage
