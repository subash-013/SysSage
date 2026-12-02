#include "syssage/util/proc_parser.hpp"

#include <algorithm>
#include <charconv>
#include <cmath>

namespace syssage::proc {
namespace {

bool is_blank(char c) {
  return c == ' ' || c == '\t';
}

std::string_view next_token(std::string_view& rest) {
  std::size_t begin = 0;
  while (begin < rest.size() && is_blank(rest[begin])) ++begin;
  std::size_t end = begin;
  while (end < rest.size() && !is_blank(rest[end])) ++end;
  const std::string_view token = rest.substr(begin, end - begin);
  rest.remove_prefix(end);
  return token;
}

// Splits `content` into lines; returns false from `fn` to stop early.
template <typename Fn>
void for_each_line(std::string_view content, Fn&& fn) {
  while (!content.empty()) {
    const std::size_t nl = content.find('\n');
    std::string_view line = content.substr(0, nl);
    if (!line.empty() && line.back() == '\r') line.remove_suffix(1);
    if (!fn(line)) return;
    if (nl == std::string_view::npos) return;
    content.remove_prefix(nl + 1);
  }
}

std::string_view trim(std::string_view text) {
  while (!text.empty() && (is_blank(text.front()) || text.front() == '\n')) text.remove_prefix(1);
  while (!text.empty() && (is_blank(text.back()) || text.back() == '\n' || text.back() == '\r')) {
    text.remove_suffix(1);
  }
  return text;
}

}  // namespace

std::optional<uint64_t> parse_u64(std::string_view text) {
  if (text.empty()) return std::nullopt;
  uint64_t value = 0;
  const auto [ptr, ec] = std::from_chars(text.data(), text.data() + text.size(), value);
  if (ec != std::errc() || ptr != text.data() + text.size()) return std::nullopt;
  return value;
}

std::optional<double> parse_double(std::string_view text) {
  if (text.empty()) return std::nullopt;
  double value = 0;
  const auto [ptr, ec] = std::from_chars(text.data(), text.data() + text.size(), value);
  if (ec != std::errc() || ptr != text.data() + text.size() || !std::isfinite(value)) {
    return std::nullopt;
  }
  return value;
}

std::optional<CpuTimes> parse_cpu_stat(std::string_view content) {
  std::optional<CpuTimes> result;
  for_each_line(content, [&](std::string_view line) {
    std::string_view rest = line;
    if (next_token(rest) != "cpu") return true;
    // user nice system idle iowait irq softirq steal (guest/guest_nice are already in user/nice)
    uint64_t fields[8] = {0};
    std::size_t count = 0;
    while (count < 8) {
      const std::string_view token = next_token(rest);
      if (token.empty()) break;
      const auto value = parse_u64(token);
      if (!value) return false;
      fields[count++] = *value;
    }
    if (count < 4) return false;
    CpuTimes times;
    times.idle_all = fields[3] + fields[4];
    for (const uint64_t field_ticks : fields) times.total += field_ticks;
    result = times;
    return false;
  });
  return result;
}

std::optional<MemInfo> parse_meminfo(std::string_view content) {
  std::optional<uint64_t> total;
  std::optional<uint64_t> available;
  std::optional<uint64_t> swap_total;
  std::optional<uint64_t> swap_free;
  std::optional<uint64_t> free_kb;
  std::optional<uint64_t> buffers;
  std::optional<uint64_t> cached;
  for_each_line(content, [&](std::string_view line) {
    const std::size_t colon = line.find(':');
    if (colon == std::string_view::npos) return true;
    const std::string_view key = line.substr(0, colon);
    std::string_view rest = line.substr(colon + 1);
    const auto value = parse_u64(next_token(rest));
    if (!value) return true;
    if (key == "MemTotal") {
      total = value;
    } else if (key == "MemAvailable") {
      available = value;
    } else if (key == "MemFree") {
      free_kb = value;
    } else if (key == "Buffers") {
      buffers = value;
    } else if (key == "Cached") {
      cached = value;
    } else if (key == "SwapTotal") {
      swap_total = value;
    } else if (key == "SwapFree") {
      swap_free = value;
    }
    return true;
  });
  if (!total || *total == 0) return std::nullopt;
  MemInfo info;
  info.total_kb = *total;
  if (available) {
    info.available_kb = *available;
  } else if (free_kb) {  // pre-3.14 kernels
    info.available_kb = *free_kb + buffers.value_or(0) + cached.value_or(0);
  } else {
    return std::nullopt;
  }
  info.available_kb = std::min(info.available_kb, info.total_kb);
  info.swap_total_kb = swap_total.value_or(0);
  info.swap_free_kb = std::min(swap_free.value_or(0), info.swap_total_kb);
  return info;
}

std::optional<LoadAvg> parse_loadavg(std::string_view content) {
  std::string_view rest = content;
  const auto l1 = parse_double(next_token(rest));
  const auto l5 = parse_double(next_token(rest));
  const auto l15 = parse_double(next_token(rest));
  if (!l1 || !l5 || !l15) return std::nullopt;
  return LoadAvg{*l1, *l5, *l15};
}

std::optional<PsiValues> parse_psi(std::string_view content) {
  PsiValues values;
  for_each_line(content, [&](std::string_view line) {
    std::string_view rest = line;
    const std::string_view kind = next_token(rest);
    if (kind != "some" && kind != "full") return true;
    for (std::string_view token = next_token(rest); !token.empty(); token = next_token(rest)) {
      constexpr std::string_view kPrefix = "avg10=";
      if (token.substr(0, kPrefix.size()) != kPrefix) continue;
      const auto value = parse_double(token.substr(kPrefix.size()));
      if (!value) return true;
      (kind == "some" ? values.some_avg10 : values.full_avg10) = value;
    }
    return true;
  });
  if (!values.some_avg10 && !values.full_avg10) return std::nullopt;
  return values;
}

std::vector<DiskStat> parse_diskstats(std::string_view content) {
  std::vector<DiskStat> stats;
  for_each_line(content, [&](std::string_view line) {
    std::string_view rest = line;
    std::string_view tokens[13];
    for (auto& token : tokens) token = next_token(rest);
    if (tokens[12].empty()) return true;  // too few fields -> malformed
    const auto sectors_read = parse_u64(tokens[5]);
    const auto sectors_written = parse_u64(tokens[9]);
    const auto io_ticks = parse_u64(tokens[12]);
    if (!parse_u64(tokens[0]) || !sectors_read || !sectors_written || !io_ticks) return true;
    stats.push_back(DiskStat{std::string(tokens[2]), *sectors_read, *sectors_written, *io_ticks});
    return true;
  });
  return stats;
}

std::vector<NetDevStat> parse_net_dev(std::string_view content) {
  std::vector<NetDevStat> stats;
  for_each_line(content, [&](std::string_view line) {
    const std::size_t colon = line.find(':');
    if (colon == std::string_view::npos) return true;  // header lines
    const std::string_view name = trim(line.substr(0, colon));
    if (name.empty()) return true;
    std::string_view rest = line.substr(colon + 1);
    uint64_t f[12] = {0};
    for (auto& field : f) {
      const auto value = parse_u64(next_token(rest));
      if (!value) return true;
      field = *value;
    }
    // rx: bytes packets errs drop fifo frame compressed multicast | tx: bytes packets errs drop
    stats.push_back(NetDevStat{std::string(name), f[0], f[2], f[3], f[8], f[10], f[11]});
    return true;
  });
  return stats;
}

std::optional<PidStat> parse_pid_stat(std::string_view content) {
  const std::size_t open = content.find('(');
  const std::size_t close = content.rfind(')');
  if (open == std::string_view::npos || close == std::string_view::npos || close < open) {
    return std::nullopt;
  }
  PidStat stat;
  const auto pid = parse_u64(trim(content.substr(0, open)));
  if (!pid) return std::nullopt;
  stat.pid = static_cast<int64_t>(*pid);
  stat.comm = std::string(content.substr(open + 1, close - open - 1));

  // Fields after the comm start at field 3 (state); token index = field number - 3.
  std::string_view rest = content.substr(close + 1);
  std::string_view tokens[22];
  for (auto& token : tokens) token = next_token(rest);
  if (tokens[21].empty() || tokens[0].size() != 1) return std::nullopt;
  const auto utime = parse_u64(tokens[11]);
  const auto stime = parse_u64(tokens[12]);
  const auto threads = parse_u64(tokens[17]);
  const auto starttime = parse_u64(tokens[19]);
  if (!utime || !stime || !threads || !starttime) return std::nullopt;
  // rss may be reported as -1 for some kernel threads in odd cases; treat unparsable as 0.
  int64_t rss = 0;
  if (const auto value = parse_u64(tokens[21])) rss = static_cast<int64_t>(*value);
  stat.state = tokens[0][0];
  stat.utime = *utime;
  stat.stime = *stime;
  stat.starttime = *starttime;
  stat.num_threads = static_cast<int64_t>(*threads);
  stat.rss_pages = rss;
  stat.minor_faults = parse_u64(tokens[7]).value_or(0);
  stat.major_faults = parse_u64(tokens[9]).value_or(0);
  return stat;
}

std::vector<MountEntry> parse_mounts(std::string_view content) {
  const auto unescape = [](std::string_view text) {
    std::string out;
    out.reserve(text.size());
    for (std::size_t i = 0; i < text.size(); ++i) {
      if (text[i] == '\\' && i + 3 < text.size()) {
        const char a = text[i + 1];
        const char b = text[i + 2];
        const char c = text[i + 3];
        if (a >= '0' && a <= '3' && b >= '0' && b <= '7' && c >= '0' && c <= '7') {
          const unsigned value = (static_cast<unsigned>(a - '0') << 6U) |
                                 (static_cast<unsigned>(b - '0') << 3U) |
                                 static_cast<unsigned>(c - '0');
          out.push_back(static_cast<char>(value));
          i += 3;
          continue;
        }
      }
      out.push_back(text[i]);
    }
    return out;
  };
  std::vector<MountEntry> mounts;
  for_each_line(content, [&](std::string_view line) {
    std::string_view rest = line;
    const std::string_view device = next_token(rest);
    const std::string_view mount_point = next_token(rest);
    const std::string_view fs_type = next_token(rest);
    if (device.empty() || mount_point.empty() || fs_type.empty()) return true;
    mounts.push_back(MountEntry{unescape(device), unescape(mount_point), std::string(fs_type)});
    return true;
  });
  return mounts;
}

std::optional<std::string> parse_os_release_pretty_name(std::string_view content) {
  std::optional<std::string> result;
  for_each_line(content, [&](std::string_view line) {
    constexpr std::string_view kKey = "PRETTY_NAME=";
    if (line.substr(0, kKey.size()) != kKey) return true;
    std::string_view value = trim(line.substr(kKey.size()));
    if (value.size() >= 2 && (value.front() == '"' || value.front() == '\'') &&
        value.back() == value.front()) {
      value = value.substr(1, value.size() - 2);
    }
    result = std::string(value);
    return false;
  });
  return result;
}

std::optional<double> parse_uptime(std::string_view content) {
  std::string_view rest = content;
  return parse_double(next_token(rest));
}

int count_cpuinfo_processors(std::string_view content) {
  int count = 0;
  for_each_line(content, [&](std::string_view line) {
    constexpr std::string_view kKey = "processor";
    if (line.substr(0, kKey.size()) == kKey) {
      const std::string_view rest = trim(line.substr(kKey.size()));
      if (!rest.empty() && rest.front() == ':') ++count;
    }
    return true;
  });
  return count;
}

std::optional<double> cpu_percent(const CpuTimes& prev, const CpuTimes& cur) {
  if (cur.total <= prev.total || cur.idle_all < prev.idle_all) return std::nullopt;
  const double total = static_cast<double>(cur.total - prev.total);
  const double idle = static_cast<double>(cur.idle_all - prev.idle_all);
  return std::clamp(100.0 * (1.0 - idle / total), 0.0, 100.0);
}

std::optional<uint64_t> counter_delta(uint64_t prev, uint64_t cur) {
  if (cur < prev) return std::nullopt;
  return cur - prev;
}

double kbps_from_bytes(uint64_t delta_bytes, int64_t dt_ms) {
  if (dt_ms <= 0) return 0.0;
  return static_cast<double>(delta_bytes) / 1024.0 / (static_cast<double>(dt_ms) / 1000.0);
}

double util_pct_from_ticks(uint64_t delta_ticks_ms, int64_t dt_ms) {
  if (dt_ms <= 0) return 0.0;
  return std::min(100.0, static_cast<double>(delta_ticks_ms) / static_cast<double>(dt_ms) * 100.0);
}

}  // namespace syssage::proc
