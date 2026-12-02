#include "syssage/collectors/diagnostics.hpp"

#include <dlfcn.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <unistd.h>

#include <algorithm>
#include <array>
#include <chrono>
#include <filesystem>
#include <fstream>
#include <set>
#include <sstream>

#include "syssage/util/fd.hpp"
#include "syssage/util/json.hpp"
#include "syssage/util/proc_parser.hpp"

namespace syssage {
namespace {
using Json = nlohmann::json;
namespace fs = std::filesystem;
constexpr std::size_t kMaxEntities = 128;
constexpr std::size_t kMaxProcesses = 4096;

Json counters(const std::string& text) {
  Json result = Json::object();
  std::istringstream input(text);
  std::string line;
  while (std::getline(input, line)) {
    std::istringstream fields(line);
    std::string key, value;
    if (fields >> key >> value) {
      if (!key.empty() && key.back() == ':') key.pop_back();
      if (const auto number = proc::parse_u64(value)) result[key] = *number;
    }
  }
  return result;
}

std::vector<std::string> words(const std::string& line) {
  std::istringstream input(line);
  return {std::istream_iterator<std::string>(input), std::istream_iterator<std::string>()};
}

std::vector<fs::path> directories(const std::string& root, bool& ok,
                                  std::size_t cap = kMaxEntities) {
  std::vector<fs::path> result;
  std::error_code ec;
  fs::directory_iterator it(root, ec), end;
  ok = !ec;
  while (!ec && it != end && result.size() < cap) {
    result.push_back(it->path());
    it.increment(ec);
  }
  ok = ok && !ec && it == end;
  std::sort(result.begin(), result.end());
  return result;
}

// NVML exposes read-only GPU telemetry without spawning a command or requiring its headers.
Json read_gpu() {
  void* library = ::dlopen("libnvidia-ml.so.1", RTLD_NOW | RTLD_LOCAL);
  if (library == nullptr) return {{"error", "NVIDIA NVML library unavailable"}};
  using Init = int (*)();
  using Count = int (*)(unsigned int*);
  using Handle = int (*)(unsigned int, void**);
  using Name = int (*)(void*, char*, unsigned int);
  struct Util {
    unsigned int gpu, memory;
  };
  struct Memory {
    unsigned long long total, free, used;
  };
  using GetUtil = int (*)(void*, Util*);
  using GetMemory = int (*)(void*, Memory*);
  using Temperature = int (*)(void*, unsigned int, unsigned int*);
  const auto init = reinterpret_cast<Init>(::dlsym(library, "nvmlInit_v2"));
  const auto shutdown = reinterpret_cast<Init>(::dlsym(library, "nvmlShutdown"));
  const auto count = reinterpret_cast<Count>(::dlsym(library, "nvmlDeviceGetCount_v2"));
  const auto handle = reinterpret_cast<Handle>(::dlsym(library, "nvmlDeviceGetHandleByIndex_v2"));
  const auto name = reinterpret_cast<Name>(::dlsym(library, "nvmlDeviceGetName"));
  const auto uuid = reinterpret_cast<Name>(::dlsym(library, "nvmlDeviceGetUUID"));
  const auto util = reinterpret_cast<GetUtil>(::dlsym(library, "nvmlDeviceGetUtilizationRates"));
  const auto memory = reinterpret_cast<GetMemory>(::dlsym(library, "nvmlDeviceGetMemoryInfo"));
  const auto read_temperature =
      reinterpret_cast<Temperature>(::dlsym(library, "nvmlDeviceGetTemperature"));
  if (!init || !shutdown || !count || !handle || !name || !util || !memory || !read_temperature) {
    ::dlclose(library);
    return {{"error", "Required NVML telemetry symbols unavailable"}};
  }
  const int initialized = init();
  if (initialized != 0) {
    ::dlclose(library);
    return {{"error", "NVML initialization failed"}, {"nvml_code", initialized}};
  }
  Json result = {{"devices", Json::array()}};
  unsigned int size = 0;
  const int rc = count(&size);
  if (rc != 0) result["error"] = "Cannot enumerate NVIDIA GPUs";
  if (size > 16) result["truncated"] = true;
  for (unsigned int i = 0; rc == 0 && i < std::min(size, 16U); ++i) {
    void* device = nullptr;
    std::array<char, 128> label{};
    Util utilization{};
    Memory mem{};
    unsigned int temperature = 0;
    Json row = {{"index", i}};
    if (handle(i, &device) != 0) {
      row["error"] = "Cannot access GPU";
    } else {
      if (name(device, label.data(), label.size()) == 0) row["name"] = label.data();
      std::array<char, 128> identifier{};
      if (uuid && uuid(device, identifier.data(), identifier.size()) == 0) {
        row["uuid"] = identifier.data();
      }
      if (util(device, &utilization) == 0) row["utilization_pct"] = utilization.gpu;
      if (memory(device, &mem) == 0) {
        row["memory_used_bytes"] = mem.used;
        row["memory_total_bytes"] = mem.total;
      }
      if (read_temperature(device, 0, &temperature) == 0) row["temperature_c"] = temperature;
      if (!row.contains("name") || !row.contains("utilization_pct") ||
          !row.contains("memory_used_bytes") || !row.contains("temperature_c")) {
        row["error"] = "Some GPU telemetry unavailable";
      }
    }
    result["devices"].push_back(row);
  }
  (void)shutdown();
  ::dlclose(library);
  return result;
}
}  // namespace

DiagnosticsCollector::DiagnosticsCollector(std::chrono::milliseconds interval, GpuReader gpu,
                                           GpuReader services)
    : interval_(interval), gpu_(gpu ? std::move(gpu) : read_gpu), services_(std::move(services)) {}

Json DiagnosticsCollector::rates(const std::string& key, const Json& values) {
  current_[key] = values;
  Json result = Json::object();
  const auto previous = previous_.find(key);
  const int64_t interval = observed_ms_.count(key) ? now_ms_ - observed_ms_[key] : 0;
  rate_intervals_[key] = std::max(int64_t{0}, interval);
  if (interval <= 0 || previous == previous_.end()) return result;
  for (const auto& member : values.items()) {
    if (!member.value().is_number_unsigned() || !previous->second.contains(member.key())) continue;
    const uint64_t before = previous->second[member.key()].get<uint64_t>();
    const uint64_t after = member.value().get<uint64_t>();
    if (after < before) return Json::object();  // reset: re-prime the entire source
    result[member.key() + "_per_s"] =
        static_cast<double>(after - before) * 1000.0 / static_cast<double>(interval);
  }
  return result;
}

void DiagnosticsCollector::add(CollectorContext& ctx, std::string category, Topic topic,
                               std::string entity, Json values, std::string status) {
  const std::string key = category + ":" + entity;
  std::string counter_key = key;
  if (category == "cgroup" && values.contains("inode")) {
    counter_key += ":" + std::to_string(values["inode"].get<uint64_t>());
  }
  const int64_t interval = rate_intervals_.count(counter_key) ? rate_intervals_[counter_key] : dt_;
  if (status == "ok" && values.contains("rates") && values["rates"].empty()) {
    status = "warming_up";
  }
  values["expected_interval_ms"] = interval_.count();
  // Avoid repeating the same optional-source error every minute, but persist availability.
  // Per-process and per-cgroup entities churn constantly and are partial by design; their
  // status stays in diagnostic_samples and only the aggregate coverage record raises an error.
  if ((status == "partial" || status == "unavailable") && availability_[key] != status &&
      ((category != "process_detail" && category != "cgroup") || entity == "coverage")) {
    emit_collector_error(ctx, category, entity + ": " + values.dump());
  }
  availability_[key] = status;
  std::string warning;
  if (category == "filesystem" && values.value("inodes_used_pct", 0.0) >= 90) {
    warning = "Filesystem inode usage is at least 90%";
  } else if (category == "file_handles" && values.value("limit", 0ULL) > 0 &&
             values.value("allocated", 0.0) / values.value("limit", 1.0) >= 0.9) {
    warning = "System file-handle allocation is at least 90% of limit";
  } else if (category == "process_detail" && values.value("fd_used_pct", 0.0) >= 90) {
    warning = "Observed process descriptor usage is at least 90% of its soft limit";
  } else if (category == "temperature" && values.contains("_crit") &&
             values.value("temperature_c", 0.0) >= values["_crit"].get<double>()) {
    warning = "Temperature reached the device critical threshold";
  } else if (category == "cgroup" && values.contains("rates") &&
             values["rates"].value("memory.events:oom_kill_per_s", 0.0) > 0) {
    warning = "Cgroup OOM kill counter increased";
  } else if (category == "hardware_errors" && values.contains("rates") &&
             values["rates"].value("ue_count_per_s", 0.0) > 0) {
    warning = "EDAC uncorrected memory error counter increased";
  }
  if (!warning.empty() &&
      (!warnings_.count(key) || ctx.clock.mono_ms() - warnings_[key] >= 300000)) {
    warnings_[key] = ctx.clock.mono_ms();
    Event event;
    event.ts = ctx.clock.wall_ms();
    event.topic = topic;
    event.severity = Severity::kWarning;
    event.source = "collector";
    event.type = "diagnostic_threshold";
    event.message = warning + ": " + entity;
    event.fields_json = dump_json({{"category", category}, {"entity", entity}, {"values", values}});
    ctx.sink.on_event(std::move(event));
  }
  sample_.diagnostics.push_back({sample_.ts_ms, std::move(category), topic, std::move(entity),
                                 std::move(status), interval, dump_json(values)});
}

void DiagnosticsCollector::missing(CollectorContext& ctx, const std::string& category, Topic topic,
                                   const std::string& reason) {
  add(ctx, category, topic, "coverage", {{"reason", reason}}, "unavailable");
}

void DiagnosticsCollector::cpu_vm(CollectorContext& ctx) {
  if (const auto text = read_file(ctx.proc_root + "/stat")) {
    std::istringstream input(*text);
    std::string label;
    std::array<uint64_t, 8> ticks{};
    input >> label;
    bool ok = label == "cpu";
    for (auto& value : ticks) ok = static_cast<bool>(input >> value) && ok;
    if (ok) {
      static constexpr std::array<const char*, 8> names = {"user",   "nice", "system",  "idle",
                                                           "iowait", "irq",  "softirq", "steal"};
      Json raw = Json::object();
      for (std::size_t i = 0; i < ticks.size(); ++i) raw[names[i]] = ticks[i];
      const Json rate = rates("cpu_modes:host", raw);
      double total = 0;
      for (const auto& member : rate.items()) total += member.value().get<double>();
      Json values = {{"ticks", raw}, {"rates", rate}, {"percentages", Json::object()}};
      if (rate.size() == 8 && total > 0) {
        for (const auto& member : rate.items()) {
          values["percentages"][member.key().substr(0, member.key().size() - 6) + "_pct"] =
              member.value().get<double>() * 100.0 / total;
        }
      }
      add(ctx, "cpu_modes", Topic::kCpu, "host", values,
          values["percentages"].empty() ? "warming_up" : "ok");
    } else {
      missing(ctx, "cpu_modes", Topic::kCpu, "Malformed /proc/stat");
    }
  } else {
    missing(ctx, "cpu_modes", Topic::kCpu, "Cannot read /proc/stat");
  }
  if (const auto text = read_file(ctx.proc_root + "/vmstat")) {
    const Json all = counters(*text);
    Json raw = Json::object();
    for (const char* key : {"pgpgin", "pgpgout", "pswpin", "pswpout", "pgfault", "pgmajfault",
                            "oom_kill", "allocstall_normal", "pgscan_kswapd", "pgscan_direct"}) {
      if (all.contains(key)) raw[key] = all[key];
    }
    if (raw.empty()) {
      missing(ctx, "vm", Topic::kMemory, "Malformed /proc/vmstat");
    } else {
      add(ctx, "vm", Topic::kMemory, "host",
          {{"counters", raw},
           {"rates", rates("vm:host", raw)},
           {"page_size_bytes", ::sysconf(_SC_PAGESIZE)},
           {"units", "pgpgin/pgpgout KiB; pswpin/pswpout pages; faults/oom counts"}},
          raw.size() < 6 ? "partial" : "ok");
    }
  } else {
    missing(ctx, "vm", Topic::kMemory, "Cannot read /proc/vmstat");
  }
  if (const auto text = read_file(ctx.proc_root + "/sys/fs/file-nr")) {
    std::istringstream input(*text);
    uint64_t allocated = 0, unused = 0, limit = 0;
    if (input >> allocated >> unused >> limit) {
      add(ctx, "file_handles", Topic::kKernel, "host",
          {{"allocated", allocated}, {"unused", unused}, {"limit", limit}});
    } else {
      missing(ctx, "file_handles", Topic::kKernel, "Malformed file-nr");
    }
  } else {
    missing(ctx, "file_handles", Topic::kKernel, "Cannot read file-nr");
  }
}

void DiagnosticsCollector::disks(CollectorContext& ctx) {
  const auto text = read_file(ctx.proc_root + "/diskstats");
  if (!text) {
    missing(ctx, "disk_device", Topic::kDisk, "Cannot read diskstats");
  } else {
    std::istringstream input(*text);
    std::string line;
    std::size_t count = 0;
    while (std::getline(input, line)) {
      auto fields = words(line);
      if (fields.size() < 14) continue;
      const std::string& device = fields[2];
      std::error_code ec;
      if (device.rfind("loop", 0) == 0 || device.rfind("ram", 0) == 0 ||
          !fs::exists(ctx.sys_root + "/block/" + device, ec))
        continue;
      if (count++ >= kMaxEntities) break;
      Json raw = Json::object();
      const std::array<std::pair<const char*, std::size_t>, 9> keys = {{{"reads", 3},
                                                                        {"read_sectors", 5},
                                                                        {"read_ms", 6},
                                                                        {"writes", 7},
                                                                        {"write_sectors", 9},
                                                                        {"write_ms", 10},
                                                                        {"in_flight", 11},
                                                                        {"busy_ms", 12},
                                                                        {"weighted_ms", 13}}};
      bool valid = true;
      for (const auto& [key, index] : keys) {
        const auto value = proc::parse_u64(fields[index]);
        if (!value) {
          valid = false;
          break;
        }
        raw[key] = *value;
      }
      if (!valid) {
        add(ctx, "disk_device", Topic::kDisk, device, {{"reason", "Malformed disk counters"}},
            "unavailable");
        continue;
      }
      Json monotonic = raw;
      monotonic.erase("in_flight");
      Json rate = rates("disk_device:" + device, monotonic);
      Json values = {{"counters", raw},
                     {"rates", rate},
                     {"note", "Layered devices may overlap; do not sum physical and dm devices"}};
      if (rate.size() == monotonic.size()) {
        const double ops = rate["reads_per_s"].get<double>() + rate["writes_per_s"].get<double>();
        values["iops"] = ops;
        values["await_ms"] = ops > 0 ? Json((rate["read_ms_per_s"].get<double>() +
                                             rate["write_ms_per_s"].get<double>()) /
                                            ops)
                                     : Json(nullptr);
        values["queue_depth_avg"] = rate["weighted_ms_per_s"].get<double>() / 1000;
        values["read_bytes_per_s"] = rate["read_sectors_per_s"].get<double>() * 512;
        values["write_bytes_per_s"] = rate["write_sectors_per_s"].get<double>() * 512;
      }
      add(ctx, "disk_device", Topic::kDisk, device, values);
    }
    add(ctx, "disk_device", Topic::kDisk, "coverage", {{"devices", std::min(count, kMaxEntities)}},
        count == 0             ? "unavailable"
        : count > kMaxEntities ? "partial"
                               : "ok");
  }
  const auto mounts = read_file(ctx.proc_root + "/mounts");
  if (!mounts) {
    missing(ctx, "filesystem", Topic::kDisk, "Cannot read mounts");
    return;
  }
  std::set<std::string> seen;
  std::size_t count = 0;
  for (const auto& mount : proc::parse_mounts(*mounts)) {
    if (mount.fs_type != "ext4" && mount.fs_type != "ext3" && mount.fs_type != "ext2" &&
        mount.fs_type != "xfs" && mount.fs_type != "btrfs" && mount.fs_type != "vfat" &&
        mount.fs_type != "f2fs" && mount.fs_type != "zfs" && mount.fs_type != "overlay" &&
        mount.fs_type != "tmpfs")
      continue;
    if (!seen.insert(mount.mount_point).second) continue;
    if (count++ >= kMaxEntities) break;
    struct statvfs usage {};
    if (::statvfs(mount.mount_point.c_str(), &usage) != 0) {
      add(ctx, "filesystem", Topic::kDisk, sanitize_text(mount.mount_point),
          {{"reason", "statvfs failed"}}, "unavailable");
      continue;
    }
    Json values = {{"device", sanitize_text(mount.device)},
                   {"fstype", mount.fs_type},
                   {"total_bytes", usage.f_blocks * usage.f_frsize},
                   {"available_bytes", usage.f_bavail * usage.f_frsize},
                   {"free_bytes", usage.f_bfree * usage.f_frsize},
                   {"inodes_total", usage.f_files},
                   {"inodes_free", usage.f_ffree}};
    if (usage.f_files > 0) {
      values["inodes_used_pct"] =
          100.0 * (1.0 - static_cast<double>(usage.f_ffree) / static_cast<double>(usage.f_files));
    }
    add(ctx, "filesystem", Topic::kDisk, sanitize_text(mount.mount_point), values);
  }
  add(ctx, "filesystem", Topic::kDisk, "coverage", {{"mounts", std::min(count, kMaxEntities)}},
      count > kMaxEntities ? "partial" : "ok");
}

void DiagnosticsCollector::network(CollectorContext& ctx) {
  if (const auto text = read_file(ctx.proc_root + "/net/dev")) {
    const auto devices = proc::parse_net_dev(*text);
    std::size_t recorded_devices = 0;
    for (const auto& device : devices) {
      if (recorded_devices++ >= kMaxEntities) break;
      Json raw = {{"rx_bytes", device.rx_bytes}, {"tx_bytes", device.tx_bytes},
                  {"rx_errors", device.rx_errs}, {"tx_errors", device.tx_errs},
                  {"rx_drops", device.rx_drop},  {"tx_drops", device.tx_drop}};
      add(ctx, "interface", Topic::kNetwork, sanitize_text(device.name),
          {{"counters", raw}, {"rates", rates("interface:" + device.name, raw)}});
    }
    add(ctx, "interface", Topic::kNetwork, "coverage", {{"interfaces", devices.size()}},
        devices.empty() || devices.size() > kMaxEntities ? "partial" : "ok");
  } else {
    missing(ctx, "interface", Topic::kNetwork, "Cannot read net/dev");
  }
  for (const char* file : {"snmp", "netstat"}) {
    const auto text = read_file(ctx.proc_root + "/net/" + file);
    if (!text) {
      missing(ctx, std::string("tcp_") + file, Topic::kNetwork, "Cannot read TCP counters");
      continue;
    }
    Json raw = Json::object(), gauges = Json::object();
    std::istringstream input(*text);
    std::string header, line;
    while (std::getline(input, header) && std::getline(input, line)) {
      const auto keys = words(header), vals = words(line);
      if (keys.size() != vals.size() || keys.empty() || keys[0] != vals[0]) continue;
      if (keys[0] != "Tcp:" && keys[0] != "TcpExt:") continue;
      for (std::size_t i = 1; i < keys.size(); ++i) {
        if (const auto number = proc::parse_u64(vals[i])) {
          if (keys[i] == "CurrEstab")
            gauges[keys[i]] = *number;
          else if (keys[i] == "RetransSegs" || keys[i] == "InSegs" || keys[i] == "OutSegs" ||
                   keys[i] == "AttemptFails" || keys[i] == "EstabResets" ||
                   keys[i] == "TCPTimeouts" || keys[i] == "ListenOverflows" ||
                   keys[i] == "ListenDrops")
            raw[keys[i]] = *number;
        }
      }
    }
    if (raw.empty()) {
      missing(ctx, std::string("tcp_") + file, Topic::kNetwork, "Malformed TCP counters");
    } else {
      add(ctx, std::string("tcp_") + file, Topic::kNetwork, "host",
          {{"counters", raw},
           {"rates", rates(std::string("tcp_") + file + ":host", raw)},
           {"gauges", gauges}});
    }
  }
}

void DiagnosticsCollector::processes(CollectorContext& ctx) {
  bool complete = true;
  const auto paths = directories(ctx.proc_root, complete, kMaxProcesses + 512);
  struct Candidate {
    std::string entity;
    Json values;
    double score;
    uint64_t rss;
    double cpu;
  };
  std::vector<Candidate> all;
  std::size_t visible = 0, denied = 0, exited = 0;
  const auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(150);
  for (const auto& path : paths) {
    const auto filename = path.filename().string();
    if (filename.find_first_not_of("0123456789") != std::string::npos) continue;
    if (visible++ >= kMaxProcesses || std::chrono::steady_clock::now() > deadline) {
      complete = false;
      break;
    }
    const auto text = read_file(path.string() + "/stat", 65536);
    const auto stat = text ? proc::parse_pid_stat(*text) : std::nullopt;
    if (!stat) {
      std::error_code ec;
      if (!fs::exists(path, ec) && !ec)
        ++exited;
      else
        ++denied;
      continue;
    }
    const std::string entity = filename + ":" + std::to_string(stat->starttime);
    Json values = {{"pid", stat->pid},
                   {"start_ticks", stat->starttime},
                   {"name", sanitize_text(stat->comm)},
                   {"threads", stat->num_threads},
                   {"state", std::string(1, stat->state)}};
    Json raw = Json::object();
    if (const auto io = read_file(path.string() + "/io", 65536))
      raw = counters(*io);
    else
      values["io_unavailable"] = true;
    raw["cpu_ticks"] = stat->utime + stat->stime;
    raw["minor_faults"] = stat->minor_faults;
    raw["major_faults"] = stat->major_faults;
    const Json rate = rates("process_detail:" + entity, raw);
    values["io_counters"] = raw;
    values["rates"] = rate;
    const long clock_ticks = ::sysconf(_SC_CLK_TCK);
    const double cpu = rate.value("cpu_ticks_per_s", 0.0);
    if (clock_ticks > 0 && rate.contains("cpu_ticks_per_s")) {
      values["cpu_pct"] = cpu * 100.0 / static_cast<double>(clock_ticks);
    }
    double score = 0;
    for (const char* key : {"read_bytes_per_s", "write_bytes_per_s"}) {
      if (rate.contains(key)) score += rate[key].get<double>();
    }
    all.push_back(
        {entity, values, score, static_cast<uint64_t>(std::max(int64_t{0}, stat->rss_pages)), cpu});
  }
  std::set<std::string> selected;
  const auto select = [&](const auto& less) {
    std::sort(all.begin(), all.end(), less);
    for (std::size_t i = 0; i < std::min(std::size_t{5}, all.size()); ++i) {
      selected.insert(all[i].entity);
    }
  };
  select([](const Candidate& a, const Candidate& b) { return a.score > b.score; });
  select([](const Candidate& a, const Candidate& b) { return a.rss > b.rss; });
  select([](const Candidate& a, const Candidate& b) { return a.cpu > b.cpu; });
  for (auto& process : all) {
    if (!selected.count(process.entity)) continue;
    const std::string pid = process.entity.substr(0, process.entity.find(':'));
    const std::string root = ctx.proc_root + "/" + pid;
    const long page = ::sysconf(_SC_PAGESIZE);
    if (page > 0) process.values["rss_bytes"] = process.rss * static_cast<uint64_t>(page);
    bool fds_ok = true;
    const auto fds = directories(root + "/fd", fds_ok, 4096);
    process.values["fd_count_observed"] = fds.size();
    process.values["fd_count_complete"] = fds_ok;
    if (const auto limits = read_file(root + "/limits", 65536)) {
      std::istringstream input(*limits);
      std::string line;
      while (std::getline(input, line)) {
        if (line.rfind("Max open files", 0) != 0) continue;
        const auto fields = words(line);
        if (fields.size() >= 5) {
          process.values["fd_soft_limit"] = fields[3];
          process.values["fd_hard_limit"] = fields[4];
        }
      }
      if (fds_ok && process.values.contains("fd_soft_limit")) {
        const auto limit = proc::parse_u64(process.values["fd_soft_limit"].get<std::string>());
        if (limit && *limit > 0) {
          process.values["fd_used_pct"] =
              static_cast<double>(fds.size()) * 100.0 / static_cast<double>(*limit);
        }
      }
    }
    const auto status = read_file(root + "/status", 65536);
    if (status) {
      const auto parsed = counters(*status);
      for (const char* key : {"VmRSS", "VmSwap", "VmHWM", "Threads", "FDSize"}) {
        if (parsed.contains(key)) process.values[key] = parsed[key];
      }
    }
    const auto verify_text = read_file(root + "/stat", 65536);
    const auto verify = verify_text ? proc::parse_pid_stat(*verify_text) : std::nullopt;
    if (!verify ||
        std::to_string(verify->starttime) != process.entity.substr(process.entity.find(':') + 1))
      continue;
    process.values["status_memory_unit"] = "KiB";
    const bool partial = process.values.contains("io_unavailable") || !fds_ok || !status ||
                         !process.values.contains("fd_soft_limit");
    add(ctx, "process_detail", Topic::kProcess, process.entity, process.values,
        partial ? "partial" : "ok");
  }
  add(ctx, "process_detail", Topic::kProcess, "coverage",
      {{"scanned", visible},
       {"unreadable_or_exited", denied},
       {"selected", selected.size()},
       {"exited_during_scan", exited},
       {"selection", "union of top 5 I/O rate, RSS and interval CPU; not all PID history"}},
      !complete || denied > 0 ? "partial" : "ok");
}

void DiagnosticsCollector::cgroups(CollectorContext& ctx) {
  const std::string root = ctx.sys_root + "/fs/cgroup";
  if (!read_file(root + "/cgroup.controllers")) {
    missing(ctx, "cgroup", Topic::kKernel, "cgroup v2 unavailable or inaccessible");
    return;
  }
  std::vector<fs::path> paths{root};
  std::error_code ec;
  fs::recursive_directory_iterator it(root, fs::directory_options::none, ec), end;
  bool complete = !ec;
  std::size_t walked = 0;
  if (cgroup_offset_ > 0) complete = false;
  const auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(100);
  while (!ec && it != end && paths.size() < kMaxEntities &&
         std::chrono::steady_clock::now() < deadline) {
    if (it->is_directory(ec) && walked++ >= cgroup_offset_) paths.push_back(it->path());
    if (it.depth() >= 6) {
      it.disable_recursion_pending();
      complete = false;
    }
    it.increment(ec);
  }
  complete = complete && !ec && it == end;
  cgroup_offset_ = !ec && it != end ? walked : 0;
  for (std::size_t i = 0; i < std::min(paths.size(), kMaxEntities); ++i) {
    const std::string path = paths[i].string();
    Json values = Json::object(), raw = Json::object();
    for (const char* file : {"cpu.stat", "memory.events", "memory.stat"}) {
      const auto text = read_file(path + "/" + file, 65536);
      if (!text) continue;
      const auto parsed = counters(*text);
      if (std::string(file) == "memory.stat") {
        for (const char* key : {"anon", "file", "pgfault", "pgmajfault"}) {
          if (parsed.contains(key)) values[file][key] = parsed[key];
        }
      } else {
        values[file] = parsed;
        for (const auto& member : parsed.items()) {
          raw[std::string(file) + ":" + member.key()] = member.value();
        }
      }
    }
    for (const char* file :
         {"cpu.max", "memory.current", "memory.max", "pids.current", "pids.max"}) {
      if (const auto text = read_file(path + "/" + file, 1024)) values[file] = *text;
    }
    const std::string entity = path == root ? "/" : path.substr(root.size());
    struct stat identity {};
    const bool identified = ::stat(path.c_str(), &identity) == 0;
    if (identified) values["inode"] = identity.st_ino;
    values["rates"] = identified
                          ? rates("cgroup:" + entity + ":" + std::to_string(identity.st_ino), raw)
                          : Json::object();
    const bool available = values.contains("cpu.stat") && values.contains("memory.current");
    add(ctx, "cgroup", Topic::kKernel, sanitize_text(entity), values, available ? "ok" : "partial");
  }
  add(ctx, "cgroup", Topic::kKernel, "coverage",
      {{"observed", std::min(paths.size(), kMaxEntities)},
       {"max_depth", 6},
       {"next_offset", cgroup_offset_},
       {"note", "Bounded rotating directory sample"}},
      complete ? "ok" : "partial");
}

void DiagnosticsCollector::hardware(CollectorContext& ctx) {
  bool edac_complete = true;
  const auto controllers = directories(ctx.sys_root + "/devices/system/edac/mc", edac_complete);
  std::size_t edac_count = 0;
  for (const auto& controller : controllers) {
    if (controller.filename().string().rfind("mc", 0) != 0) continue;
    Json raw = Json::object();
    for (const char* key : {"ce_count", "ue_count"}) {
      if (const auto text = read_file(controller.string() + "/" + key, 1024)) {
        const auto tokens = words(*text);
        if (tokens.size() == 1) {
          if (const auto value = proc::parse_u64(tokens[0])) raw[key] = *value;
        }
      }
    }
    if (raw.empty()) continue;
    ++edac_count;
    const std::string entity = controller.filename().string();
    add(ctx, "hardware_errors", Topic::kKernel, entity,
        {{"counters", raw}, {"rates", rates("hardware_errors:" + entity, raw)}},
        raw.size() == 2 ? "ok" : "partial");
  }
  add(ctx, "hardware_errors", Topic::kKernel, "coverage",
      {{"controllers", edac_count},
       {"note", "EDAC memory errors only; kernel logs add other errors"}},
      edac_count == 0 ? "unavailable"
      : edac_complete ? "ok"
                      : "partial");
  bool complete = true;
  std::size_t sensors = 0;
  const auto chips = directories(ctx.sys_root + "/class/hwmon", complete);
  for (const auto& chip : chips) {
    bool chip_ok = true;
    const auto files = directories(chip.string(), chip_ok, 4096);
    complete = complete && chip_ok;
    for (const auto& file : files) {
      const std::string name = file.filename().string();
      if (name.rfind("temp", 0) != 0 || file.extension() != "" || name.size() < 7 ||
          name.substr(name.size() - 6) != "_input")
        continue;
      if (++sensors > kMaxEntities) {
        complete = false;
        break;
      }
      const auto text = read_file(file.string(), 1024);
      const auto tokens = text ? words(*text) : std::vector<std::string>{};
      const auto value = tokens.size() == 1 ? proc::parse_double(tokens[0]) : std::nullopt;
      Json values = Json::object();
      if (value) values["temperature_c"] = *value / 1000;
      const std::string prefix = name.substr(0, name.size() - 6);
      for (const char* suffix : {"_crit", "_max", "_crit_alarm", "_max_alarm"}) {
        if (const auto raw = read_file(chip.string() + "/" + prefix + suffix, 1024)) {
          const auto parts = words(*raw);
          if (const auto number = parts.size() == 1 ? proc::parse_double(parts[0]) : std::nullopt) {
            values[suffix] =
                std::string(suffix).find("alarm") != std::string::npos ? *number : *number / 1000;
          }
        }
      }
      for (const auto& [key, path] : std::vector<std::pair<std::string, std::string>>{
               {"chip", chip.string() + "/name"},
               {"label", chip.string() + "/" + prefix + "_label"}}) {
        if (const auto label = read_file(path, 1024)) values[key] = sanitize_text(*label);
      }
      add(ctx, "temperature", Topic::kKernel, chip.filename().string() + "/" + prefix, values,
          value ? "ok" : "unavailable");
    }
    if (sensors > kMaxEntities) break;
  }
  Json thermal_coverage = {{"sensors", std::min(sensors, kMaxEntities)}};
  if (sensors == 0) thermal_coverage["reason"] = "No accessible hwmon temperature sensors";
  add(ctx, "temperature", Topic::kKernel, "coverage", thermal_coverage,
      sensors == 0 ? "unavailable"
      : complete   ? "ok"
                   : "partial");
  Json gpu = gpu_();
  if (gpu.contains("error")) {
    add(ctx, "gpu", Topic::kKernel, "coverage", gpu, "unavailable");
  } else if (!gpu.contains("devices") || !gpu["devices"].is_array()) {
    missing(ctx, "gpu", Topic::kKernel, "Malformed GPU telemetry");
  } else {
    for (const auto& device : gpu["devices"]) {
      const std::string entity = device.value("uuid", std::to_string(device.value("index", 0)));
      add(ctx, "gpu", Topic::kKernel, entity, device, device.contains("error") ? "partial" : "ok");
    }
    add(ctx, "gpu", Topic::kKernel, "coverage", {{"devices", gpu["devices"].size()}},
        gpu.value("truncated", false) ? "partial"
        : gpu["devices"].empty()      ? "unavailable"
                                      : "ok");
  }
}

void DiagnosticsCollector::services(CollectorContext& ctx) {
  const Json result = services_ ? services_() : read_service_history(service_offset_);
  service_offset_ = result.value("next_offset", std::size_t{0});
  if (result.contains("error") || !result.contains("services") || !result["services"].is_array()) {
    missing(ctx, "service", Topic::kServices, result.value("error", "Malformed service telemetry"));
    return;
  }
  for (auto service : result["services"]) {
    service["observed_at"] = sample_.ts_ms;
    const std::string unit = service.value("unit", "");
    if (unit.empty()) continue;
    const auto previous = services_state_.find(unit);
    if (previous != services_state_.end() && !service.contains("error")) {
      bool changed = false;
      for (const char* key :
           {"active", "sub", "NRestarts", "ExecMainStatus", "ExecMainStartTimestampMonotonic"}) {
        if (service.contains(key) && previous->second.contains(key) &&
            service[key] != previous->second[key])
          changed = true;
      }
      if (changed) {
        Event event;
        event.ts = ctx.clock.wall_ms();
        event.topic = Topic::kServices;
        event.severity =
            service.value("active", "") == "failed" ||
                    service.value("NRestarts", 0U) > previous->second.value("NRestarts", 0U)
                ? Severity::kWarning
                : Severity::kInfo;
        event.source = "systemd";
        event.type = "service_state_changed";
        event.unit = unit;
        event.message = "Observed service state/restart/exit change: " + unit;
        event.fields_json = dump_json({{"previous", previous->second}, {"current", service}});
        ctx.sink.on_event(std::move(event));
      }
    }
    if (!service.contains("error")) services_state_[unit] = service;
    add(ctx, "service", Topic::kServices, unit, service,
        service.contains("error") ? "partial" : "ok");
  }
  if (services_state_.size() > 1024) services_state_.clear();
  add(ctx, "service", Topic::kServices, "coverage",
      {{"units", result["services"].size()},
       {"next_offset", service_offset_},
       {"note", "Bounded round-robin polling of loaded services; brief transitions may be missed"}},
      result.value("truncated", false) ? "partial" : "ok");
}

void DiagnosticsCollector::collect(CollectorContext& ctx) {
  const int64_t now = ctx.clock.mono_ms();
  now_ms_ = now;
  dt_ = previous_ms_ && now > *previous_ms_ ? now - *previous_ms_ : 0;
  sample_ = MetricSample{};
  sample_.ts_ms = ctx.clock.wall_ms();
  current_.clear();
  rate_intervals_.clear();
  cpu_vm(ctx);
  disks(ctx);
  network(ctx);
  processes(ctx);
  cgroups(ctx);
  hardware(ctx);
  services(ctx);
  for (auto& [key, values] : current_) {
    previous_[key] = std::move(values);
    observed_ms_[key] = now;
  }
  for (auto it = observed_ms_.begin(); it != observed_ms_.end();) {
    if (now - it->second > 1200000 || previous_.size() > 8192) {
      previous_.erase(it->first);
      it = observed_ms_.erase(it);
    } else {
      ++it;
    }
  }
  previous_ms_ = now;
  std::map<std::string, std::string> seen;
  for (const auto& row : sample_.diagnostics) seen[row.category + ":" + row.entity] = row.status;
  availability_ = std::move(seen);
  if (warnings_.size() > 1024) warnings_.clear();
  ctx.sink.on_sample(std::move(sample_));
}

}  // namespace syssage
