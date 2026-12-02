#pragma once

#include <chrono>
#include <string>

#include "syssage/collectors/collector.hpp"

namespace syssage {

// /proc/pressure/{cpu,memory,io} avg10 values (spec 7.2).
class PsiCollector final : public ICollector {
 public:
  explicit PsiCollector(std::chrono::milliseconds interval) : interval_(interval) {}

  [[nodiscard]] std::string_view name() const override { return "psi"; }
  [[nodiscard]] std::chrono::milliseconds interval() const override { return interval_; }
  void collect(CollectorContext& ctx) override;

 private:
  std::chrono::milliseconds interval_;
  std::string buffer_;
  bool unavailable_reported_ = false;
};

}  // namespace syssage
