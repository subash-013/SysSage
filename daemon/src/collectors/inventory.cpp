#include "syssage/collectors/inventory.hpp"

#include <sys/utsname.h>
#include <unistd.h>

#include "syssage/util/fd.hpp"
#include "syssage/util/proc_parser.hpp"

namespace syssage {
namespace {

std::string trim_newline(std::string text) {
  while (!text.empty() && (text.back() == '\n' || text.back() == '\r' || text.back() == ' ')) {
    text.pop_back();
  }
  return text;
}

}  // namespace

void InventoryCollector::collect(CollectorContext& ctx) {
  std::vector<std::pair<std::string, std::string>> inventory_entries;
  const int64_t now_ms = ctx.clock.wall_ms();

  utsname uts{};
  if (::uname(&uts) == 0) {
    inventory_entries.emplace_back("hostname", uts.nodename);
    inventory_entries.emplace_back("kernel", uts.release);
  }

  if (const auto os_release = read_file(os_release_path_)) {
    inventory_entries.emplace_back(
        "os_pretty_name", proc::parse_os_release_pretty_name(*os_release).value_or("unknown"));
  } else {
    inventory_entries.emplace_back("os_pretty_name", "unknown");
  }

  int cpus = 0;
  if (const auto cpuinfo = read_file(ctx.proc_root + "/cpuinfo")) {
    cpus = proc::count_cpuinfo_processors(*cpuinfo);
  }
  if (cpus <= 0) cpus = static_cast<int>(::sysconf(_SC_NPROCESSORS_ONLN));
  inventory_entries.emplace_back("cpu_count", std::to_string(cpus));

  if (const auto meminfo = read_file(ctx.proc_root + "/meminfo")) {
    if (const auto memory_info = proc::parse_meminfo(*meminfo)) {
      inventory_entries.emplace_back("mem_total_mb", std::to_string(memory_info->total_kb / 1024));
    }
  }

  std::string boot_id;
  if (const auto raw = read_file(ctx.proc_root + "/sys/kernel/random/boot_id")) {
    boot_id = trim_newline(*raw);
    inventory_entries.emplace_back("boot_id", boot_id);
  }

  if (const auto uptime_raw = read_file(ctx.proc_root + "/uptime")) {
    if (const auto uptime = proc::parse_uptime(*uptime_raw)) {
      inventory_entries.emplace_back(
          "boot_time", format_iso8601_utc(now_ms - static_cast<int64_t>(*uptime * 1000.0)));
    }
  }
  inventory_entries.emplace_back("updated_at", format_iso8601_utc(now_ms));

  emit_(InventoryUpdate{std::move(inventory_entries)});
  if (!boot_id.empty()) emit_(MetaUpdate{"boot_id", boot_id});
  emit_(MetaUpdate{"daemon_version", daemon_version_});
}

}  // namespace syssage
