#include "syssage/types.hpp"

#include <array>
#include <utility>

namespace syssage {
namespace {

constexpr std::array<std::pair<Topic, std::string_view>, 8> kTopics = {{
    {Topic::kCpu, "cpu"},
    {Topic::kMemory, "memory"},
    {Topic::kDisk, "disk"},
    {Topic::kNetwork, "network"},
    {Topic::kServices, "services"},
    {Topic::kKernel, "kernel"},
    {Topic::kProcess, "process"},
    {Topic::kSecurity, "security"},
}};

constexpr std::array<std::pair<Severity, std::string_view>, 4> kSeverities = {{
    {Severity::kInfo, "info"},
    {Severity::kWarning, "warning"},
    {Severity::kError, "error"},
    {Severity::kCritical, "critical"},
}};

}  // namespace

std::string_view to_string(Topic topic) {
  for (const auto& [value, name] : kTopics) {
    if (value == topic) return name;
  }
  return "services";
}

std::string_view to_string(Severity severity) {
  for (const auto& [value, name] : kSeverities) {
    if (value == severity) return name;
  }
  return "info";
}

std::optional<Topic> topic_from_string(std::string_view text) {
  for (const auto& [value, name] : kTopics) {
    if (name == text) return value;
  }
  return std::nullopt;
}

std::optional<Severity> severity_from_string(std::string_view text) {
  for (const auto& [value, name] : kSeverities) {
    if (name == text) return value;
  }
  return std::nullopt;
}

Severity severity_from_priority(int priority) {
  if (priority <= 2) return Severity::kCritical;
  if (priority == 3) return Severity::kError;
  if (priority == 4) return Severity::kWarning;
  return Severity::kInfo;
}

}  // namespace syssage
