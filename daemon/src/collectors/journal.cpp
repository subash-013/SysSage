#include "syssage/collectors/journal.hpp"

#include <poll.h>
#include <spdlog/spdlog.h>
#include <systemd/sd-journal.h>

#include <algorithm>
#include <cstdlib>
#include <cstring>

#include "syssage/util/fd.hpp"
#include "syssage/util/json.hpp"
#include "syssage/util/proc_parser.hpp"

namespace syssage {
namespace {

constexpr std::size_t kMaxMessageChars = 500;
constexpr std::size_t kMaxClassifyChars = 1000;
constexpr int kMaxEntriesPerWake = 500;
constexpr int64_t kCursorSaveIntervalMs = 5000;

constexpr auto kRegexFlags = std::regex::ECMAScript | std::regex::optimize;
constexpr auto kRegexFlagsNoCase =
    std::regex::ECMAScript | std::regex::optimize | std::regex::icase;

Classification make(Topic topic, Severity severity, std::string_view type, std::string message) {
  Classification cls;
  cls.topic = topic;
  cls.severity = severity;
  cls.type = std::string(type);
  cls.message = std::move(message);
  return cls;
}

}  // namespace

JournalClassifier::JournalClassifier(std::vector<std::string> security_identifiers)
    : security_identifiers_(std::move(security_identifiers)),
      oom_killed_(R"(out of memory: Killed process (\d+) \((.+?)\)(?: total-vm|\s|$))",
                  kRegexFlagsNoCase),
      oom_kill_task_(R"(task=([^,]+),pid=(\d+))", kRegexFlags),
      disk_io_(R"(I/O error|blk_update_request|EXT4-fs error|XFS .*error|Buffer I/O)", kRegexFlags),
      segfault_(R"(segfault at)", kRegexFlags),
      segfault_who_(R"(([^\s\[:]+)\[(\d+)\]:? segfault at)", kRegexFlags),
      link_state_(R"(Link is (?:Down|Up))", kRegexFlags),
      ssh_failure_(R"(Failed password|Invalid user|authentication failure)", kRegexFlags),
      ssh_accepted_(R"(Accepted (?:password|publickey))", kRegexFlags),
      sudo_user_(R"(^\s*([^\s:]+)\s*:\s)", kRegexFlags),
      sudo_target_(R"((?:^|[\s;])USER=([^\s;]+))", kRegexFlags),
      sudo_session_(
          R"(session (opened|closed) for user ([^\s(]+)(?:\(uid=\d+\))?(?: by ([^\s(]+))?)",
          kRegexFlags),
      sudo_auth_failure_(R"(authentication failure|incorrect password attempt)", kRegexFlags),
      service_failed_(R"(Failed with result|Main process exited, code=|entered failed state)",
                      kRegexFlags) {}

bool JournalClassifier::is_security_identifier(const std::string& identifier) const {
  return std::find(security_identifiers_.begin(), security_identifiers_.end(), identifier) !=
         security_identifiers_.end();
}

std::optional<Classification> JournalClassifier::classify(const JournalEntry& entry) const {
  const std::string msg = truncate_text(entry.message, kMaxClassifyChars);
  const std::string& id = entry.syslog_identifier;
  const bool kernel = entry.transport == "kernel";
  std::smatch m;

  // 1. OOM kills.
  if (std::regex_search(msg, m, oom_killed_)) {
    Classification cls =
        make(Topic::kMemory, Severity::kCritical, event_type::kOomKill,
             "Kernel OOM killer killed process " + m[2].str() + " (pid " + m[1].str() + ")");
    cls.process_name = m[2].str();
    cls.pid = static_cast<int64_t>(proc::parse_u64(m[1].str()).value_or(0));
    return cls;
  }
  if (msg.find("oom-kill:") != std::string::npos) {
    Classification cls =
        make(Topic::kMemory, Severity::kCritical, event_type::kOomKill, "OOM kill event: " + msg);
    if (std::regex_search(msg, m, oom_kill_task_)) {
      cls.message = "OOM kill event: process " + m[1].str() + " (pid " + m[2].str() +
                    ") was killed (" + msg + ")";
      cls.process_name = m[1].str();
      cls.pid = static_cast<int64_t>(proc::parse_u64(m[2].str()).value_or(0));
    }
    return cls;
  }
  if (id == "systemd-oomd" && msg.rfind("Killed ", 0) == 0) {
    return make(Topic::kMemory, Severity::kCritical, event_type::kOomKill,
                "systemd-oomd killed a cgroup: " + msg);
  }

  // 2. Disk I/O errors.
  if (std::regex_search(msg, disk_io_)) {
    return make(Topic::kDisk, Severity::kError, event_type::kDiskIoError, msg);
  }

  // 3. Segfaults.
  if (std::regex_search(msg, segfault_)) {
    Classification cls = make(Topic::kProcess, Severity::kError, event_type::kSegfault,
                              "Process crashed with a segmentation fault: " + msg);
    if (std::regex_search(msg, m, segfault_who_)) {
      cls.process_name = m[1].str();
      cls.pid = static_cast<int64_t>(proc::parse_u64(m[2].str()).value_or(0));
      cls.message = "Process " + m[1].str() + " (pid " + m[2].str() +
                    ") crashed with a segmentation fault: " + msg;
    }
    return cls;
  }

  // 4. NIC link changes.
  if (kernel && std::regex_search(msg, link_state_)) {
    return make(Topic::kNetwork, Severity::kWarning, event_type::kNetworkLinkChange,
                "Network link change: " + msg);
  }

  // 5. Other kernel messages.
  if (kernel) {
    if (entry.priority <= 3) {
      return make(Topic::kKernel, severity_from_priority(entry.priority), event_type::kKernelError,
                  msg);
    }
    if (entry.priority >= 5) return std::nullopt;  // fetched only to find the specific cases above
    return make(Topic::kKernel, severity_from_priority(entry.priority), event_type::kLog, msg);
  }

  // 6. sshd.
  if (id == "sshd") {
    if (std::regex_search(msg, ssh_failure_)) {
      return make(Topic::kSecurity, Severity::kWarning, event_type::kAuthFailure, msg);
    }
    if (std::regex_search(msg, ssh_accepted_)) {
      return make(Topic::kSecurity, Severity::kInfo, event_type::kAuthSuccess, msg);
    }
  }

  // 7. sudo: store the invoking user only, never the command.
  if (id == "sudo") {
    const std::size_t command_pos = msg.find("COMMAND=");
    const std::string safe = command_pos == std::string::npos ? msg : msg.substr(0, command_pos);
    if (std::regex_search(safe, sudo_auth_failure_)) {
      return make(Topic::kSecurity, Severity::kWarning, event_type::kAuthFailure,
                  "sudo authentication failure: " + safe);
    }
    if (command_pos != std::string::npos && std::regex_search(safe, m, sudo_user_)) {
      std::string text = "sudo used by user " + m[1].str();
      std::smatch target;
      if (std::regex_search(safe, target, sudo_target_)) text += " to act as " + target[1].str();
      return make(Topic::kSecurity, Severity::kInfo, event_type::kSudoUsed, text);
    }
    if (std::regex_search(safe, m, sudo_session_)) {
      std::string text = "sudo session " + m[1].str() + " for user " + m[2].str();
      if (m[3].matched) text += " by " + m[3].str();
      return make(Topic::kSecurity, Severity::kInfo, event_type::kSudoUsed, text);
    }
    return make(Topic::kSecurity, Severity::kInfo, event_type::kSudoUsed,
                "sudo: " + safe.substr(0, std::min<std::size_t>(safe.size(), 120)));
  }

  // 8. systemd service failures.
  if ((id == "systemd" || entry.comm == "systemd") && std::regex_search(msg, service_failed_)) {
    return make(Topic::kServices, Severity::kError, event_type::kServiceFailed, msg);
  }

  // 9. Other configured security identifiers (su, login, ...), then everything else.
  if (is_security_identifier(id)) {
    return make(Topic::kSecurity, severity_from_priority(entry.priority), event_type::kLog, msg);
  }
  return make(Topic::kServices, severity_from_priority(entry.priority), event_type::kLog, msg);
}

Event make_journal_event(const JournalEntry& entry, const Classification& cls) {
  Event event;
  event.ts = entry.realtime_ms;
  event.topic = cls.topic;
  event.severity = cls.severity;
  event.source = std::string(source::kJournald);
  event.type = cls.type;
  if (!entry.unit.empty()) event.unit = truncate_text(entry.unit, 200);
  event.pid = cls.pid ? cls.pid : entry.pid;
  if (cls.process_name) {
    event.process_name = truncate_text(*cls.process_name, 100);
  } else if (!entry.comm.empty() && entry.transport != "kernel") {
    event.process_name = truncate_text(entry.comm, 100);
  }
  event.message = truncate_text(cls.message, kMaxMessageChars);
  nlohmann::json fields = {{"priority", entry.priority}};
  if (!entry.syslog_identifier.empty()) fields["identifier"] = entry.syslog_identifier;
  if (!entry.transport.empty()) fields["transport"] = entry.transport;
  event.fields_json = dump_json(fields);
  return event;
}

// ---- sd_journal plumbing ------------------------------------------------------------------------

struct JournalCollector::Impl {
  sd_journal* journal = nullptr;
  bool have_current = false;  // positioned on an entry that has not been handled yet
  bool read_error_reported = false;

  ~Impl() {
    if (journal != nullptr) sd_journal_close(journal);
  }

  std::optional<std::string> field(const char* name) const {
    const void* data = nullptr;
    std::size_t length = 0;
    if (sd_journal_get_data(journal, name, &data, &length) < 0) return std::nullopt;
    const std::size_t prefix = std::strlen(name) + 1;  // "NAME="
    if (length < prefix) return std::string();
    return std::string(static_cast<const char*>(data) + prefix, length - prefix);
  }

  std::optional<JournalEntry> read_entry() const {
    JournalEntry entry;
    uint64_t usec = 0;
    if (sd_journal_get_realtime_usec(journal, &usec) < 0) return std::nullopt;
    entry.realtime_ms = static_cast<int64_t>(usec / 1000);
    if (const auto priority_text = field("PRIORITY")) {
      entry.priority = static_cast<int>(proc::parse_u64(*priority_text).value_or(6));
    }
    entry.message = field("MESSAGE").value_or("");
    const std::string sys_unit = field("_SYSTEMD_UNIT").value_or("");
    const std::string unit = field("UNIT").value_or("");
    // Messages about a unit are logged by PID 1 (init.scope) with UNIT= naming the subject.
    entry.unit =
        (!unit.empty() && (sys_unit.empty() || sys_unit == "init.scope")) ? unit : sys_unit;
    entry.syslog_identifier = field("SYSLOG_IDENTIFIER").value_or("");
    entry.comm = field("_COMM").value_or("");
    entry.transport = field("_TRANSPORT").value_or("");
    if (const auto pid_text = field("_PID")) {
      if (const auto pid = proc::parse_u64(*pid_text)) entry.pid = static_cast<int64_t>(*pid);
    }
    return entry;
  }

  std::optional<std::string> current_cursor() const {
    char* raw = nullptr;
    if (sd_journal_get_cursor(journal, &raw) < 0 || raw == nullptr) return std::nullopt;
    std::string cursor(raw);
    std::free(raw);
    return cursor;
  }
};

JournalCollector::JournalCollector(const JournalConfig& config, RecordFn emit_record)
    : config_(config),
      emit_record_(std::move(emit_record)),
      classifier_(config.security_identifiers),
      deduper_(static_cast<int64_t>(config.dedup_window_s) * 1000),
      limiter_(config.rate_limit_per_unit_per_min),
      impl_(std::make_unique<Impl>()) {}

JournalCollector::~JournalCollector() = default;

bool JournalCollector::is_open() const {
  return impl_->journal != nullptr;
}
int JournalCollector::fd() const {
  return impl_->journal != nullptr ? sd_journal_get_fd(impl_->journal) : -1;
}
uint32_t JournalCollector::poll_events() const {
  if (impl_->journal == nullptr) return 0;
  const int events = sd_journal_get_events(impl_->journal);
  return events > 0 ? static_cast<uint32_t>(events) : static_cast<uint32_t>(POLLIN);
}

bool JournalCollector::open(const std::optional<std::string>& cursor, std::string& error) {
  sd_journal* journal = nullptr;
  const int rc = sd_journal_open(&journal, SD_JOURNAL_LOCAL_ONLY);
  if (rc < 0) {
    error = std::string("sd_journal_open failed: ") + std::strerror(-rc);
    return false;
  }
  impl_->journal = journal;
  const auto fail = [&](const std::string& message) {
    error = message;
    sd_journal_close(impl_->journal);
    impl_->journal = nullptr;
    return false;
  };

  uint64_t usage = 0;
  if (sd_journal_get_usage(journal, &usage) >= 0 && usage == 0) {
    return fail(
        "no readable journal files (the daemon user needs the systemd-journal or adm group)");
  }
  constexpr std::size_t kDataThresholdBytes = 16U * 1024U;
  sd_journal_set_data_threshold(journal, kDataThresholdBytes);

  // (PRIORITY<=4) OR (SYSLOG_IDENTIFIER in security list) OR (_TRANSPORT=kernel)
  for (int priority = 0; priority <= 4; ++priority) {
    const std::string match = "PRIORITY=" + std::to_string(priority);
    if (sd_journal_add_match(journal, match.c_str(), 0) < 0) return fail("cannot add match");
  }
  if (sd_journal_add_disjunction(journal) < 0) return fail("cannot add disjunction");
  for (const std::string& identifier : config_.security_identifiers) {
    const std::string match = "SYSLOG_IDENTIFIER=" + identifier;
    if (sd_journal_add_match(journal, match.c_str(), 0) < 0) return fail("cannot add match");
  }
  if (sd_journal_add_disjunction(journal) < 0) return fail("cannot add disjunction");
  if (sd_journal_add_match(journal, "_TRANSPORT=kernel", 0) < 0) return fail("cannot add match");

  bool positioned = false;
  if (cursor && !cursor->empty()) {
    if (sd_journal_seek_cursor(journal, cursor->c_str()) >= 0 && sd_journal_next(journal) > 0) {
      // The cursor entry itself was already processed; anything after it is new.
      impl_->have_current = sd_journal_test_cursor(journal, cursor->c_str()) <= 0;
      positioned = true;
    } else {
      spdlog::warn("journal cursor is invalid or gone, starting from the journal tail");
    }
  }
  if (!positioned) {
    sd_journal_seek_tail(journal);
    (void)sd_journal_previous(journal);
    impl_->have_current = false;
  }
  return true;
}

void JournalCollector::collect(CollectorContext& ctx) {
  if (!is_open()) return;
  const int pr = sd_journal_process(impl_->journal);
  if (pr < 0) {
    if (!impl_->read_error_reported) {
      emit_collector_error(ctx, name(),
                           std::string("sd_journal_process failed: ") + std::strerror(-pr));
      impl_->read_error_reported = true;
    }
    return;
  }
  for (int handled = 0; handled < kMaxEntriesPerWake; ++handled) {
    if (!impl_->have_current) {
      const int nr = sd_journal_next(impl_->journal);
      if (nr < 0 && !impl_->read_error_reported) {
        emit_collector_error(ctx, name(),
                             std::string("sd_journal_next failed: ") + std::strerror(-nr));
        impl_->read_error_reported = true;
      }
      if (nr <= 0) break;
    }
    impl_->have_current = false;
    if (const auto entry = impl_->read_entry()) handle_entry(*entry, ctx);
    if (auto cursor = impl_->current_cursor()) pending_cursor_ = std::move(cursor);
  }
}

void JournalCollector::handle_entry(const JournalEntry& entry, CollectorContext& ctx) {
  const auto cls = classifier_.classify(entry);
  if (!cls) return;
  Event event = make_journal_event(entry, *cls);
  const int64_t now = ctx.clock.wall_ms();
  const std::string key = !entry.unit.empty()
                              ? entry.unit
                              : (!entry.syslog_identifier.empty() ? entry.syslog_identifier : "-");
  if (!limiter_.allow(key, now)) return;
  ctx.sink.attach_context(event);
  (void)deduper_.offer(std::move(event), now);
}

void JournalCollector::flush_cursor() {
  if (!pending_cursor_) return;
  emit_record_(MetaUpdate{"journal_cursor", *pending_cursor_});
  pending_cursor_.reset();
}

void JournalCollector::housekeeping(CollectorContext& ctx) {
  if (is_open()) collect(ctx);  // also covers journals whose fd cannot be polled reliably
  const int64_t now = ctx.clock.wall_ms();
  for (Event& event : deduper_.drain_expired(now)) ctx.sink.on_event(std::move(event));

  for (const RateLimitSummary& summary : limiter_.take_summaries(now)) {
    Event event;
    event.ts = now;
    event.topic = Topic::kServices;
    event.severity = Severity::kWarning;
    event.source = std::string(source::kJournald);
    event.type = std::string(event_type::kLogRateLimited);
    if (summary.unit != "-") event.unit = summary.unit;
    event.message = "Log rate limit: dropped " + std::to_string(summary.dropped) +
                    " log lines from " + summary.unit + " in one minute (limit " +
                    std::to_string(config_.rate_limit_per_unit_per_min) + "/min)";
    event.fields_json = dump_json(nlohmann::json{
        {"dropped", summary.dropped}, {"limit_per_min", config_.rate_limit_per_unit_per_min}});
    ctx.sink.on_event(std::move(event));
  }

  const int64_t mono = ctx.clock.mono_ms();
  if (!last_cursor_save_mono_ms_ || mono - *last_cursor_save_mono_ms_ >= kCursorSaveIntervalMs) {
    last_cursor_save_mono_ms_ = mono;
    flush_cursor();
  }
}

void JournalCollector::shutdown(CollectorContext& ctx) {
  if (is_open()) collect(ctx);
  for (Event& event : deduper_.drain_all()) ctx.sink.on_event(std::move(event));
  flush_cursor();
}

}  // namespace syssage
