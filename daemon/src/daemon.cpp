#include "syssage/daemon.hpp"

#include <spdlog/pattern_formatter.h>
#include <spdlog/sinks/rotating_file_sink.h>
#include <spdlog/sinks/stdout_sinks.h>
#include <spdlog/spdlog.h>
#include <sys/stat.h>
#include <systemd/sd-daemon.h>
#include <unistd.h>

#include <array>
#include <filesystem>
#include <iostream>
#include <memory>
#include <vector>

#include "syssage/collectors/cpu_mem.hpp"
#include "syssage/collectors/diagnostics.hpp"
#include "syssage/collectors/disk.hpp"
#include "syssage/collectors/failed_units.hpp"
#include "syssage/collectors/inventory.hpp"
#include "syssage/collectors/journal.hpp"
#include "syssage/collectors/network.hpp"
#include "syssage/collectors/processes.hpp"
#include "syssage/collectors/psi.hpp"
#include "syssage/reactor.hpp"
#include "syssage/storage/schema.hpp"
#include "syssage/util/json.hpp"

namespace syssage {
namespace {

constexpr std::chrono::seconds kWatchdogInterval{10};
constexpr std::chrono::hours kInventoryInterval{24};
constexpr std::chrono::seconds kJournalHousekeeping{1};

// Prints the severity names used by every SysSage component: WARN and FATAL, not warning/critical.
class SeverityNameFlag final : public spdlog::custom_flag_formatter {
 public:
  void format(const spdlog::details::log_msg& message, const std::tm&,
              spdlog::memory_buf_t& destination) override {
    static constexpr std::array<std::string_view, 7> kNames = {"TRACE", "DEBUG", "INFO", "WARN",
                                                               "ERROR", "FATAL", "OFF"};
    const auto name = kNames[static_cast<std::size_t>(message.level)];
    destination.append(name.data(), name.data() + name.size());
  }
  [[nodiscard]] std::unique_ptr<custom_flag_formatter> clone() const override {
    return std::make_unique<SeverityNameFlag>();
  }
};

spdlog::level::level_enum to_spdlog_level(const std::string& level) {
  if (level == "DEBUG") return spdlog::level::debug;
  if (level == "WARN") return spdlog::level::warn;
  if (level == "ERROR") return spdlog::level::err;
  if (level == "FATAL") return spdlog::level::critical;
  return spdlog::level::info;
}

// Console plus a size-rotated daemon.log. Returns false and fills `error` if the file cannot be
// opened, so the daemon refuses to run without its persistent log instead of logging nowhere.
bool init_logging(const LoggingConfig& config, std::string& error) {
  try {
    std::filesystem::create_directories(config.directory);
    auto console = std::make_shared<spdlog::sinks::stdout_sink_mt>();
    auto file = std::make_shared<spdlog::sinks::rotating_file_sink_mt>(
        (std::filesystem::path(config.directory) / "daemon.log").string(),
        static_cast<std::size_t>(config.max_file_size_bytes),
        static_cast<std::size_t>(config.max_backup_files));
    auto logger =
        std::make_shared<spdlog::logger>("daemon", spdlog::sinks_init_list{console, file});
    auto formatter = std::make_unique<spdlog::pattern_formatter>();
    formatter->add_flag<SeverityNameFlag>('*').set_pattern("%Y-%m-%dT%H:%M:%S.%e%z [%*] [%n] %v");
    logger->set_formatter(std::move(formatter));
    logger->set_level(to_spdlog_level(config.level));
    logger->flush_on(spdlog::level::info);
    spdlog::set_default_logger(std::move(logger));
    return true;
  } catch (const std::exception& exception) {
    error = "cannot set up logging in '" + config.directory + "': " + exception.what();
    return false;
  }
}

uintmax_t file_size_or_zero(const std::string& path) {
  std::error_code ec;
  const auto size = std::filesystem::file_size(path, ec);
  return ec ? 0 : size;
}

Event lifecycle_event(const IClock& clock, std::string_view type, std::string message) {
  Event event;
  event.ts = clock.wall_ms();
  event.topic = Topic::kServices;
  event.severity = Severity::kInfo;
  event.source = std::string(source::kDaemon);
  event.type = std::string(type);
  event.message = std::move(message);
  event.pid = static_cast<int64_t>(::getpid());
  event.process_name = "syssage-daemon";
  return event;
}

}  // namespace

RecordRouter::RecordRouter(const Config& config, RecordQueue& queue, const IClock& clock)
    : queue_(queue),
      clock_(clock),
      triggers_(config.triggers, config.intervals.sample_s, snapshot_) {}

void RecordRouter::push(Record record) {
  bool droppable = false;
  if (const auto* event = std::get_if<Event>(&record)) {
    droppable = event->severity == Severity::kInfo;
  }
  (void)queue_.push(std::move(record), droppable);
}

void RecordRouter::attach_context(Event& event) {
  if (!event.context_json) triggers_.enrich(event, clock_.wall_ms());
}

void RecordRouter::on_event(Event event) {
  attach_context(event);
  snapshot_.push_log(event);
  push(std::move(event));
}

void RecordRouter::on_sample(MetricSample sample) {
  for (const auto& diagnostic : sample.diagnostics) push(diagnostic);
  snapshot_.on_sample(sample);
  if (auto row = aggregator_.on_sample(sample)) push(std::move(*row));
  for (Event& event : triggers_.on_sample(sample)) on_event(std::move(event));
}

void RecordRouter::flush_aggregator() {
  if (auto row = aggregator_.flush()) push(std::move(*row));
}

int initialise_database(const Config& config) {
  std::string error;
  if (!init_logging(config.logging, error)) {
    std::cerr << "syssage-daemon: " << error << "\n";
    return 1;
  }
  const std::string& path = config.database.events_db_path;
  std::error_code directory_error;
  const auto parent = std::filesystem::path(path).parent_path();
  if (!parent.empty()) std::filesystem::create_directories(parent, directory_error);
  if (directory_error) {
    spdlog::critical("cannot create the directory {} for the events database: {}", parent.string(),
                     directory_error.message());
    return 1;
  }
  auto database = SqliteDb::open(path, error);
  if (!database || !apply_pragmas(*database) || !ensure_schema(*database, error)) {
    spdlog::critical("cannot initialise the events database {}: {}", path, error);
    return 1;
  }
  spdlog::info("events database {} is ready", path);
  return 0;
}

int run_daemon(const Config& config) {
  std::string logging_error;
  if (!init_logging(config.logging, logging_error)) {
    std::cerr << "syssage-daemon: " << logging_error << "\n";
    return 1;
  }
  spdlog::info("syssage-daemon {} starting (db={}, proc_root={})", SYSSAGE_VERSION,
               config.database.events_db_path, config.daemon.proc_root);

  // Group-readable database files so the backend (different user, shared group) can read them.
  ::umask(0002);
  {
    std::error_code ec;
    const auto parent = std::filesystem::path(config.database.events_db_path).parent_path();
    if (!parent.empty()) std::filesystem::create_directories(parent, ec);
    if (ec) spdlog::warn("cannot create {}: {}", parent.string(), ec.message());
  }

  // Constructed first: blocks SIGINT/SIGTERM so every thread started later inherits the mask.
  Reactor reactor;
  SystemClock clock;
  RecordQueue queue(config.daemon.queue_capacity);

  WriterOptions writer_options;
  writer_options.db_path = config.database.events_db_path;
  writer_options.events_retention_days = config.retention.events_days;
  writer_options.metrics_retention_days = config.retention.metrics_days;
  WriterThread writer(writer_options, queue, clock);
  std::string error;
  if (!writer.start(error)) {
    spdlog::critical("cannot initialise the database: {}", error);
    return 1;
  }

  RecordRouter router(config, queue, clock);
  CollectorContext ctx{clock, config.daemon.proc_root, config.daemon.sys_root, router};

  const auto sample_interval = std::chrono::seconds(config.intervals.sample_s);
  std::vector<std::unique_ptr<ICollector>> collectors;
  collectors.push_back(std::make_unique<CpuMemCollector>(sample_interval));
  collectors.push_back(std::make_unique<PsiCollector>(sample_interval));
  collectors.push_back(
      std::make_unique<DiagnosticsCollector>(std::chrono::seconds(config.intervals.diagnostics_s)));
  collectors.push_back(std::make_unique<DiskCollector>(
      sample_interval, std::chrono::seconds(config.intervals.disk_usage_s),
      config.disk.include_dm));
  collectors.push_back(
      std::make_unique<NetworkCollector>(sample_interval, config.network.exclude_prefixes));
  collectors.push_back(
      std::make_unique<ProcessesCollector>(std::chrono::seconds(config.intervals.processes_s),
                                           ::sysconf(_SC_CLK_TCK), ::sysconf(_SC_PAGESIZE)));
  collectors.push_back(
      std::make_unique<FailedUnitsCollector>(std::chrono::seconds(config.intervals.failed_units_s),
                                             std::make_unique<SystemdUnitSource>()));
  collectors.push_back(std::make_unique<InventoryCollector>(
      kInventoryInterval, "/etc/os-release", SYSSAGE_VERSION,
      [&router](Record record) { router.push(std::move(record)); }));

  bool ok = true;
  for (const auto& collector : collectors) {
    ICollector* raw = collector.get();
    ok = reactor.add_timer(
             raw->interval(), [raw, &ctx] { raw->collect(ctx); }, true) &&
         ok;
  }

  // Journal: optional; without access the daemon keeps running and records one collector_error.
  JournalCollector journal(config.journal,
                           [&router](Record record) { router.push(std::move(record)); });
  std::string journal_error;
  if (journal.open(writer.startup_journal_cursor(), journal_error)) {
    ok = reactor.add_fd(journal.fd(), journal.poll_events(), [&journal, &ctx](uint32_t) {
      journal.collect(ctx);
    }) && ok;
    ok = reactor.add_timer(kJournalHousekeeping, [&journal, &ctx] { journal.housekeeping(ctx); }) &&
         ok;
    spdlog::info("journal collector started");
  } else {
    emit_collector_error(ctx, journal.name(), journal_error);
  }

  ok = reactor.add_timer(kWatchdogInterval, [] { (void)sd_notify(0, "WATCHDOG=1"); }) && ok;
  ok = reactor.add_timer(std::chrono::seconds(config.daemon.heartbeat_interval_s), [&] {
    spdlog::info(
        "daemon heartbeat records_written={} write_failures={} records_dropped={} "
        "queue_depth={} db_size_bytes={}",
        writer.records_written(), writer.write_failures(), queue.total_dropped(), queue.size(),
        file_size_or_zero(config.database.events_db_path) +
            file_size_or_zero(config.database.events_db_path + "-wal"));
  }) && ok;
  if (!ok) {
    spdlog::critical("cannot set up the event loop");
    queue.close();
    writer.join();
    return 1;
  }

  const int64_t started_ms = clock.wall_ms();
  router.push(MetaUpdate{"daemon_started_at", format_iso8601_utc(started_ms)});
  router.push(MetaUpdate{"daemon_version", SYSSAGE_VERSION});
  router.on_event(lifecycle_event(clock, event_type::kDaemonStarted,
                                  std::string("SysSage daemon ") + SYSSAGE_VERSION +
                                      " started (pid " + std::to_string(::getpid()) + ")"));

  (void)sd_notify(0, "READY=1\nSTATUS=collecting");
  spdlog::info("ready");
  const bool loop_ok = reactor.run();

  (void)sd_notify(0, "STOPPING=1\nSTATUS=stopping");
  spdlog::info("shutting down");
  journal.shutdown(ctx);
  router.flush_aggregator();
  router.on_event(lifecycle_event(clock, event_type::kDaemonStopped, "SysSage daemon stopped"));
  queue.close();
  writer.join();
  (void)sd_notify(0, loop_ok ? "STATUS=stopped" : "STATUS=stopped after event loop failure");
  spdlog::info("stopped");
  return loop_ok ? 0 : 1;
}

}  // namespace syssage
