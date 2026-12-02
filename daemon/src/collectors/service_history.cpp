#include <systemd/sd-bus.h>

#include <chrono>
#include <cstring>

#include "syssage/collectors/diagnostics.hpp"
#include "syssage/util/json.hpp"

namespace syssage {

nlohmann::json read_service_history(std::size_t offset) {
  using Json = nlohmann::json;
  sd_bus* bus = nullptr;
  if (sd_bus_open_system(&bus) < 0) return {{"error", "Cannot connect to systemd D-Bus"}};
  (void)sd_bus_set_method_call_timeout(bus, 100000);
  sd_bus_message* reply = nullptr;
  sd_bus_error error{};
  const int rc =
      sd_bus_call_method(bus, "org.freedesktop.systemd1", "/org/freedesktop/systemd1",
                         "org.freedesktop.systemd1.Manager", "ListUnits", &error, &reply, "");
  if (rc < 0) {
    const std::string message = error.message ? error.message : "Cannot list systemd units";
    sd_bus_error_free(&error);
    sd_bus_unref(bus);
    return {{"error", message}};
  }
  Json result = {{"services", Json::array()}, {"next_offset", 0}, {"truncated", offset > 0}};
  std::size_t index = 0;
  int parsed = sd_bus_message_enter_container(reply, SD_BUS_TYPE_ARRAY, "(ssssssouso)");
  const auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(250);
  while (parsed >= 0) {
    const char *name = nullptr, *description = nullptr, *load = nullptr, *active = nullptr,
               *sub = nullptr, *followed = nullptr, *path = nullptr, *job_type = nullptr,
               *job_path = nullptr;
    uint32_t job = 0;
    parsed = sd_bus_message_read(reply, "(ssssssouso)", &name, &description, &load, &active, &sub,
                                 &followed, &path, &job, &job_type, &job_path);
    if (parsed <= 0) break;
    const std::string unit(name);
    if (unit.size() < 8 || unit.substr(unit.size() - 8) != ".service") continue;
    const std::size_t position = index++;
    if (position < offset) continue;
    if (result["services"].size() >= 256 || std::chrono::steady_clock::now() >= deadline) {
      result["truncated"] = true;
      result["next_offset"] = position;
      break;
    }
    Json row = {{"unit", sanitize_text(unit)}, {"load", load}, {"active", active}, {"sub", sub}};
    sd_bus_message* properties = nullptr;
    sd_bus_error prop_error{};
    const int code = sd_bus_call_method(bus, "org.freedesktop.systemd1", path,
                                        "org.freedesktop.DBus.Properties", "GetAll", &prop_error,
                                        &properties, "s", "org.freedesktop.systemd1.Service");
    bool ok = code >= 0;
    if (ok) {
      int entered = sd_bus_message_enter_container(properties, SD_BUS_TYPE_ARRAY, "{sv}");
      if (entered < 0) ok = false;
      while (entered >= 0) {
        entered = sd_bus_message_enter_container(properties, SD_BUS_TYPE_DICT_ENTRY, "sv");
        if (entered <= 0) break;
        const char* key = nullptr;
        if (sd_bus_message_read(properties, "s", &key) < 0) {
          ok = false;
          break;
        }
        if (std::strcmp(key, "NRestarts") == 0 || std::strcmp(key, "MainPID") == 0) {
          uint32_t value = 0;
          if (sd_bus_message_enter_container(properties, SD_BUS_TYPE_VARIANT, "u") < 0 ||
              sd_bus_message_read(properties, "u", &value) < 0) {
            ok = false;
            break;
          }
          row[key] = value;
          (void)sd_bus_message_exit_container(properties);
        } else if (std::strcmp(key, "ExecMainStatus") == 0 ||
                   std::strcmp(key, "ExecMainCode") == 0) {
          int32_t value = 0;
          if (sd_bus_message_enter_container(properties, SD_BUS_TYPE_VARIANT, "i") < 0 ||
              sd_bus_message_read(properties, "i", &value) < 0) {
            ok = false;
            break;
          }
          row[key] = value;
          (void)sd_bus_message_exit_container(properties);
        } else if (std::strcmp(key, "ExecMainStartTimestampMonotonic") == 0) {
          uint64_t value = 0;
          if (sd_bus_message_enter_container(properties, SD_BUS_TYPE_VARIANT, "t") < 0 ||
              sd_bus_message_read(properties, "t", &value) < 0) {
            ok = false;
            break;
          }
          row[key] = value;
          (void)sd_bus_message_exit_container(properties);
        } else if (std::strcmp(key, "Result") == 0) {
          const char* value = nullptr;
          if (sd_bus_message_enter_container(properties, SD_BUS_TYPE_VARIANT, "s") < 0 ||
              sd_bus_message_read(properties, "s", &value) < 0) {
            ok = false;
            break;
          }
          row[key] = value;
          (void)sd_bus_message_exit_container(properties);
        } else if (sd_bus_message_skip(properties, "v") < 0) {
          ok = false;
          break;
        }
        if (sd_bus_message_exit_container(properties) < 0) {
          ok = false;
          break;
        }
      }
      if (entered < 0) ok = false;
    }
    if (!ok) row["error"] = "Some service properties unavailable";
    sd_bus_error_free(&prop_error);
    sd_bus_message_unref(properties);
    result["services"].push_back(row);
  }
  if (parsed < 0) result["error"] = "Cannot parse systemd unit list";
  sd_bus_message_unref(reply);
  sd_bus_error_free(&error);
  sd_bus_unref(bus);
  return result;
}

}  // namespace syssage
