#include "syssage/collectors/failed_units.hpp"

#include <spdlog/spdlog.h>
#include <systemd/sd-bus.h>

#include <algorithm>
#include <cstdio>
#include <cstring>
#include <map>

#include "syssage/util/json.hpp"

namespace syssage {
namespace {

constexpr uint64_t kBusTimeoutUsec = 3'000'000;
constexpr std::size_t kMaxSystemctlOutput = 256U * 1024U;

}  // namespace

std::vector<FailedUnit> parse_systemctl_failed(std::string_view output) {
  std::vector<FailedUnit> units;
  while (!output.empty()) {
    const std::size_t nl = output.find('\n');
    const std::string_view line = output.substr(0, nl);
    output = nl == std::string_view::npos ? std::string_view() : output.substr(nl + 1);

    std::vector<std::string_view> tokens;
    std::size_t pos = 0;
    while (pos < line.size()) {
      while (pos < line.size() && (line[pos] == ' ' || line[pos] == '\t')) ++pos;
      const std::size_t start = pos;
      while (pos < line.size() && line[pos] != ' ' && line[pos] != '\t') ++pos;
      if (pos > start) tokens.push_back(line.substr(start, pos - start));
    }
    // Optional leading status marker (a bullet or '*') depending on systemd version / flags.
    if (!tokens.empty() && tokens.front().find('.') == std::string_view::npos) {
      tokens.erase(tokens.begin());
    }
    if (tokens.size() < 4 || tokens[2] != "failed") continue;
    units.push_back(FailedUnit{std::string(tokens[0]), std::string(tokens[3])});
  }
  return units;
}

struct SystemdUnitSource::Impl {
  sd_bus* bus = nullptr;
  bool bus_error_logged = false;
  ~Impl() { close(); }
  void close() {
    if (bus != nullptr) {
      sd_bus_flush_close_unref(bus);
      bus = nullptr;
    }
  }
};

SystemdUnitSource::SystemdUnitSource() : impl_(std::make_unique<Impl>()) {}
SystemdUnitSource::~SystemdUnitSource() = default;

std::optional<std::vector<FailedUnit>> SystemdUnitSource::list_via_bus() {
  if (impl_->bus == nullptr) {
    const int rc = sd_bus_open_system(&impl_->bus);
    if (rc < 0) {
      impl_->bus = nullptr;
      if (!impl_->bus_error_logged) {
        spdlog::warn("sd-bus: cannot connect to the system bus ({}); using systemctl fallback",
                     std::strerror(-rc));
        impl_->bus_error_logged = true;
      }
      return std::nullopt;
    }
    (void)sd_bus_set_method_call_timeout(impl_->bus, kBusTimeoutUsec);
  }

  const auto call = [&](const char* method, bool filtered, sd_bus_message** reply,
                        sd_bus_error* error) {
    if (filtered) {
      return sd_bus_call_method(impl_->bus, "org.freedesktop.systemd1", "/org/freedesktop/systemd1",
                                "org.freedesktop.systemd1.Manager", method, error, reply, "as", 1,
                                "failed");
    }
    return sd_bus_call_method(impl_->bus, "org.freedesktop.systemd1", "/org/freedesktop/systemd1",
                              "org.freedesktop.systemd1.Manager", method, error, reply, "");
  };

  sd_bus_error error{};
  sd_bus_message* reply = nullptr;
  int rc = call("ListUnitsFiltered", true, &reply, &error);
  if (rc < 0 && sd_bus_error_has_name(&error, SD_BUS_ERROR_UNKNOWN_METHOD)) {
    sd_bus_error_free(&error);
    error = sd_bus_error{};
    rc = call("ListUnits", false, &reply, &error);  // systemd older than v250
  }
  if (rc < 0) {
    spdlog::warn("sd-bus: listing units failed: {}",
                 error.message != nullptr ? error.message : std::strerror(-rc));
    sd_bus_error_free(&error);
    impl_->close();  // reconnect on the next poll
    return std::nullopt;
  }
  sd_bus_error_free(&error);

  std::vector<FailedUnit> units;
  rc = sd_bus_message_enter_container(reply, SD_BUS_TYPE_ARRAY, "(ssssssouso)");
  while (rc >= 0) {
    const char* name = nullptr;
    const char* description = nullptr;
    const char* load = nullptr;
    const char* active = nullptr;
    const char* sub = nullptr;
    const char* followed = nullptr;
    const char* path = nullptr;
    const char* job_type = nullptr;
    const char* job_path = nullptr;
    uint32_t job_id = 0;
    rc = sd_bus_message_read(reply, "(ssssssouso)", &name, &description, &load, &active, &sub,
                             &followed, &path, &job_id, &job_type, &job_path);
    if (rc <= 0) break;
    if (std::strcmp(active, "failed") == 0) units.push_back(FailedUnit{name, sub});
  }
  const bool parse_ok = rc >= 0;
  sd_bus_message_unref(reply);
  if (!parse_ok) {
    spdlog::warn("sd-bus: cannot parse the unit list: {}", std::strerror(-rc));
    return std::nullopt;
  }
  return units;
}

std::optional<std::vector<FailedUnit>> SystemdUnitSource::list_via_systemctl() const {
  // Constant command line, no user input: the documented fallback when sd-bus is unavailable.
  FILE* pipe = ::popen(  // NOLINT(bugprone-command-processor)
      "systemctl --failed --no-legend --plain 2>/dev/null", "r");
  if (pipe == nullptr) return std::nullopt;
  std::string output;
  char buf[4096];
  while (std::fgets(buf, sizeof(buf), pipe) != nullptr && output.size() < kMaxSystemctlOutput) {
    output += buf;
  }
  const int status = ::pclose(pipe);
  if (status != 0) return std::nullopt;
  return parse_systemctl_failed(output);
}

std::optional<std::vector<FailedUnit>> SystemdUnitSource::list_failed() {
  if (auto units = list_via_bus()) return units;
  return list_via_systemctl();
}

void FailedUnitsCollector::collect(CollectorContext& ctx) {
  const auto listed = units_->list_failed();
  if (!listed) {
    if (!error_reported_) emit_collector_error(ctx, name(), "cannot list failed systemd units");
    error_reported_ = true;
    return;
  }
  error_reported_ = false;

  std::map<std::string, std::string> current;
  for (const FailedUnit& unit : *listed) current[unit.name] = unit.sub_state;

  MetricSample sample;
  sample.ts_ms = ctx.clock.wall_ms();
  std::vector<std::string> names;
  names.reserve(current.size());
  for (const auto& entry : current) names.push_back(entry.first);
  sample.failed_units = std::move(names);
  ctx.sink.on_sample(std::move(sample));  // before the events, so their snapshot lists the unit

  if (primed_) {
    for (const auto& [unit, sub_state] : current) {
      if (known_failed_.count(unit) != 0) continue;
      Event event;
      event.ts = ctx.clock.wall_ms();
      event.topic = Topic::kServices;
      event.severity = Severity::kError;
      event.source = std::string(source::kSystemd);
      event.type = std::string(event_type::kServiceFailed);
      event.unit = truncate_text(unit, 200);
      event.message = "Unit " + truncate_text(unit, 200) +
                      " entered failed state (sub-state: " + truncate_text(sub_state, 50) + ")";
      event.fields_json = dump_json(
          nlohmann::json{{"active_state", "failed"}, {"sub_state", truncate_text(sub_state, 50)}});
      ctx.sink.on_event(std::move(event));
    }
  }
  known_failed_.clear();
  for (const auto& entry : current) known_failed_.insert(entry.first);
  primed_ = true;
}

}  // namespace syssage
