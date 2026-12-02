#pragma once

#include <chrono>
#include <cstdint>
#include <functional>
#include <memory>
#include <optional>
#include <regex>
#include <string>
#include <vector>

#include "syssage/collectors/collector.hpp"
#include "syssage/config.hpp"
#include "syssage/pipeline/deduper.hpp"
#include "syssage/pipeline/rate_limiter.hpp"
#include "syssage/storage/writer_thread.hpp"

namespace syssage {

// The fields of one journal entry that the daemon cares about.
struct JournalEntry {
  int64_t realtime_ms = 0;
  int priority = 6;
  std::string message;
  std::string unit;  // resolved _SYSTEMD_UNIT / UNIT
  std::string syslog_identifier;
  std::string comm;
  std::string transport;
  std::optional<int64_t> pid;
};

struct Classification {
  Topic topic = Topic::kServices;
  Severity severity = Severity::kInfo;
  std::string type;
  std::string message;  // readable one-sentence message (not yet truncated)
  std::optional<int64_t> pid;
  std::optional<std::string> process_name;
};

// Pure classification of a journal entry (spec 7.6, first match wins).
// Returns nullopt for entries that are not worth storing (low-priority kernel chatter).
class JournalClassifier {
 public:
  explicit JournalClassifier(std::vector<std::string> security_identifiers);
  [[nodiscard]] std::optional<Classification> classify(const JournalEntry& entry) const;

 private:
  [[nodiscard]] bool is_security_identifier(const std::string& identifier) const;

  std::vector<std::string> security_identifiers_;
  std::regex oom_killed_;
  std::regex oom_kill_task_;
  std::regex disk_io_;
  std::regex segfault_;
  std::regex segfault_who_;
  std::regex link_state_;
  std::regex ssh_failure_;
  std::regex ssh_accepted_;
  std::regex sudo_user_;
  std::regex sudo_target_;
  std::regex sudo_session_;
  std::regex sudo_auth_failure_;
  std::regex service_failed_;
};

// Builds the event stored for a classified entry (message truncated to 500 chars).
[[nodiscard]] Event make_journal_event(const JournalEntry& entry, const Classification& cls);

// Reads journald through sd_journal (event-driven), classifies, rate-limits and dedups entries.
// The journal is optional: if it cannot be opened the daemon keeps running without it.
class JournalCollector final : public ICollector {
 public:
  using RecordFn = std::function<void(Record)>;

  JournalCollector(const JournalConfig& config, RecordFn emit_record);
  ~JournalCollector() override;
  JournalCollector(const JournalCollector&) = delete;
  JournalCollector& operator=(const JournalCollector&) = delete;

  // Opens the journal and seeks to `cursor` (or the tail). Returns false with `error` on failure.
  [[nodiscard]] bool open(const std::optional<std::string>& cursor, std::string& error);
  [[nodiscard]] bool is_open() const;
  // File descriptor / epoll events to watch (valid after a successful open()).
  [[nodiscard]] int fd() const;
  [[nodiscard]] uint32_t poll_events() const;

  [[nodiscard]] std::string_view name() const override { return "journal"; }
  [[nodiscard]] std::chrono::milliseconds interval() const override {
    return std::chrono::milliseconds(0);
  }
  // Called when the journal fd is readable: processes and drains new entries.
  void collect(CollectorContext& ctx) override;
  // ~1 s: releases deduped events, emits rate-limit summaries, persists the cursor every ~5 s.
  void housekeeping(CollectorContext& ctx);
  // Flushes everything pending and persists the cursor (shutdown).
  void shutdown(CollectorContext& ctx);

  // classify -> rate limit -> dedup. Public so it can be tested without a real journal.
  void handle_entry(const JournalEntry& entry, CollectorContext& ctx);

 private:
  struct Impl;

  void flush_cursor();

  JournalConfig config_;
  RecordFn emit_record_;
  JournalClassifier classifier_;
  Deduper deduper_;
  RateLimiter limiter_;
  std::unique_ptr<Impl> impl_;
  std::optional<std::string> pending_cursor_;
  std::optional<int64_t> last_cursor_save_mono_ms_;
};

}  // namespace syssage
