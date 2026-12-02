#include <gtest/gtest.h>

#include "syssage/collectors/journal.hpp"
#include "syssage/util/json.hpp"
#include "test_support.hpp"

namespace syssage {
namespace {

using testing::CapturingSink;
using testing::FakeClock;

JournalEntry entry(std::string message, int priority = 6, std::string identifier = "",
                   std::string transport = "journal", std::string unit = "",
                   std::string comm = "") {
  JournalEntry e;
  e.realtime_ms = 1'761'882'000'123;
  e.message = std::move(message);
  e.priority = priority;
  e.syslog_identifier = std::move(identifier);
  e.transport = std::move(transport);
  e.unit = std::move(unit);
  e.comm = std::move(comm);
  return e;
}

JournalEntry kernel(std::string message, int priority) {
  return entry(std::move(message), priority, "kernel", "kernel");
}

class ClassifierTest : public ::testing::Test {
 protected:
  JournalClassifier classifier{{"sshd", "sudo", "su", "login"}};
};

// ---- memory -------------------------------------------------------------------------------------

TEST_F(ClassifierTest, KernelOomKill) {
  const auto cls = classifier.classify(
      kernel("Out of memory: Killed process 4242 (python3) total-vm:123456kB, anon-rss:1000kB, "
             "file-rss:0kB, shmem-rss:0kB, UID:1000 pgtables:200kB oom_score_adj:0",
             3));
  ASSERT_TRUE(cls);
  EXPECT_EQ(cls->topic, Topic::kMemory);
  EXPECT_EQ(cls->type, event_type::kOomKill);
  EXPECT_EQ(cls->severity, Severity::kCritical);
  EXPECT_EQ(cls->pid, 4242);
  EXPECT_EQ(cls->process_name, "python3");
  EXPECT_EQ(cls->message, "Kernel OOM killer killed process python3 (pid 4242)");
}

TEST_F(ClassifierTest, CgroupOomKillAndCommWithParentheses) {
  const auto cgroup = classifier.classify(
      kernel("Memory cgroup out of memory: Killed process 77 (stress) total-vm:1kB", 3));
  ASSERT_TRUE(cgroup);
  EXPECT_EQ(cgroup->type, event_type::kOomKill);
  EXPECT_EQ(cgroup->process_name, "stress");

  const auto weird = classifier.classify(
      kernel("Out of memory: Killed process 5 (my (app)) total-vm:1kB, anon-rss:1kB", 3));
  ASSERT_TRUE(weird);
  EXPECT_EQ(weird->process_name, "my (app)");
  EXPECT_EQ(weird->pid, 5);
}

TEST_F(ClassifierTest, OomKillSummaryLine) {
  const auto cls = classifier.classify(kernel(
      "oom-kill:constraint=CONSTRAINT_MEMCG,nodemask=(null),cpuset=/,mems_allowed=0,"
      "oom_memcg=/system.slice/hog.service,task_memcg=/system.slice/hog.service,task=hog,pid=900,"
      "uid=0",
      6));
  ASSERT_TRUE(cls);
  EXPECT_EQ(cls->type, event_type::kOomKill);
  EXPECT_EQ(cls->process_name, "hog");
  EXPECT_EQ(cls->pid, 900);
  const auto bare = classifier.classify(kernel("oom-kill:constraint=CONSTRAINT_NONE", 6));
  ASSERT_TRUE(bare);
  EXPECT_EQ(bare->type, event_type::kOomKill);
  EXPECT_FALSE(bare->pid);
}

TEST_F(ClassifierTest, SystemdOomdKill) {
  const auto cls = classifier.classify(
      entry("Killed /user.slice/user-1000.slice/app.scope due to memory pressure for "
            "/user.slice/user-1000.slice being 80.12% > 50.00% for > 20s with reclaim activity",
            4, "systemd-oomd", "journal", "systemd-oomd.service"));
  ASSERT_TRUE(cls);
  EXPECT_EQ(cls->topic, Topic::kMemory);
  EXPECT_EQ(cls->type, event_type::kOomKill);
  EXPECT_EQ(cls->severity, Severity::kCritical);
  EXPECT_FALSE(classifier.classify(entry("Killed something", 4, "other")).value().type ==
               event_type::kOomKill);
}

// ---- disk / process / network / kernel ----------------------------------------------------------

TEST_F(ClassifierTest, DiskIoErrors) {
  for (const char* message :
       {"blk_update_request: I/O error, dev sda, sector 1234 op 0x0:(READ)",
        "EXT4-fs error (device sda1): ext4_find_entry:1455: inode #2: comm ls: reading directory",
        "XFS (dm-0): Corruption error detected at xfs_btree_check_block",
        "Buffer I/O error on dev sdb1, logical block 5, async page read",
        "ata1.00: I/O error, something"}) {
    const auto cls = classifier.classify(kernel(message, 3));
    ASSERT_TRUE(cls) << message;
    EXPECT_EQ(cls->topic, Topic::kDisk) << message;
    EXPECT_EQ(cls->type, event_type::kDiskIoError) << message;
    EXPECT_EQ(cls->severity, Severity::kError) << message;
  }
}

TEST_F(ClassifierTest, Segfault) {
  const auto cls = classifier.classify(kernel(
      "python3[12345]: segfault at 0 ip 00007f1 sp 00007ffe error 4 in libc.so.6[7f+1a000]", 6));
  ASSERT_TRUE(cls);
  EXPECT_EQ(cls->topic, Topic::kProcess);
  EXPECT_EQ(cls->type, event_type::kSegfault);
  EXPECT_EQ(cls->severity, Severity::kError);
  EXPECT_EQ(cls->pid, 12345);
  EXPECT_EQ(cls->process_name, "python3");
  EXPECT_NE(cls->message.find("python3"), std::string::npos);

  const auto no_name = classifier.classify(kernel("something segfault at 7", 6));
  ASSERT_TRUE(no_name);
  EXPECT_EQ(no_name->type, event_type::kSegfault);
}

TEST_F(ClassifierTest, NetworkLinkChangeOnlyForKernelTransport) {
  const auto down = classifier.classify(kernel("e1000e 0000:00:1f.6 eth0: NIC Link is Down", 6));
  ASSERT_TRUE(down);
  EXPECT_EQ(down->topic, Topic::kNetwork);
  EXPECT_EQ(down->type, event_type::kNetworkLinkChange);
  EXPECT_EQ(down->severity, Severity::kWarning);
  const auto up = classifier.classify(kernel("eth0: Link is Up - 1Gbps/Full", 6));
  ASSERT_TRUE(up);
  EXPECT_EQ(up->type, event_type::kNetworkLinkChange);

  const auto userland = classifier.classify(entry("Link is Down", 4, "myapp"));
  ASSERT_TRUE(userland);
  EXPECT_EQ(userland->type, event_type::kLog);
  EXPECT_EQ(userland->topic, Topic::kServices);
}

TEST_F(ClassifierTest, OtherKernelMessagesDependOnPriority) {
  const auto err = classifier.classify(kernel("something bad happened", 3));
  ASSERT_TRUE(err);
  EXPECT_EQ(err->topic, Topic::kKernel);
  EXPECT_EQ(err->type, event_type::kKernelError);
  EXPECT_EQ(err->severity, Severity::kError);

  const auto crit = classifier.classify(kernel("worse", 2));
  ASSERT_TRUE(crit);
  EXPECT_EQ(crit->type, event_type::kKernelError);
  EXPECT_EQ(crit->severity, Severity::kCritical);

  const auto warn = classifier.classify(kernel("careful", 4));
  ASSERT_TRUE(warn);
  EXPECT_EQ(warn->type, event_type::kLog);
  EXPECT_EQ(warn->severity, Severity::kWarning);

  EXPECT_FALSE(classifier.classify(kernel("boring info line", 6)));  // not worth storing
  EXPECT_FALSE(classifier.classify(kernel("notice line", 5)));
}

// ---- security -----------------------------------------------------------------------------------

TEST_F(ClassifierTest, SshdAuthentication) {
  for (const char* message : {"Failed password for invalid user bob from 10.0.0.1 port 22 ssh2",
                              "Invalid user mallory from 10.0.0.2 port 4000",
                              "pam_unix(sshd:auth): authentication failure; logname= uid=0"}) {
    const auto cls = classifier.classify(entry(message, 6, "sshd"));
    ASSERT_TRUE(cls) << message;
    EXPECT_EQ(cls->topic, Topic::kSecurity);
    EXPECT_EQ(cls->type, event_type::kAuthFailure) << message;
    EXPECT_EQ(cls->severity, Severity::kWarning);
  }
  for (const char* message : {"Accepted password for alice from 10.0.0.3 port 22 ssh2",
                              "Accepted publickey for alice from 10.0.0.3 port 22 ssh2"}) {
    const auto cls = classifier.classify(entry(message, 6, "sshd"));
    ASSERT_TRUE(cls);
    EXPECT_EQ(cls->type, event_type::kAuthSuccess) << message;
    EXPECT_EQ(cls->severity, Severity::kInfo);
  }
  const auto other = classifier.classify(entry("Server listening on 0.0.0.0 port 22.", 6, "sshd"));
  ASSERT_TRUE(other);
  EXPECT_EQ(other->topic, Topic::kSecurity);
  EXPECT_EQ(other->type, event_type::kLog);
}

TEST_F(ClassifierTest, SudoStoresUserButNeverTheCommand) {
  const auto cls = classifier.classify(
      entry("alice : TTY=pts/0 ; PWD=/home/alice ; USER=root ; COMMAND=/usr/bin/cat /etc/shadow", 6,
            "sudo"));
  ASSERT_TRUE(cls);
  EXPECT_EQ(cls->topic, Topic::kSecurity);
  EXPECT_EQ(cls->type, event_type::kSudoUsed);
  EXPECT_EQ(cls->severity, Severity::kInfo);
  EXPECT_EQ(cls->message, "sudo used by user alice to act as root");
  EXPECT_EQ(cls->message.find("shadow"), std::string::npos);
  EXPECT_EQ(cls->message.find("COMMAND"), std::string::npos);
}

TEST_F(ClassifierTest, SudoSessionsAndFailuresAreRedacted) {
  const auto session = classifier.classify(entry(
      "pam_unix(sudo:session): session opened for user root(uid=0) by alice(uid=1000)", 6, "sudo"));
  ASSERT_TRUE(session);
  EXPECT_EQ(session->type, event_type::kSudoUsed);
  EXPECT_EQ(session->message, "sudo session opened for user root by alice");

  const auto failure = classifier.classify(
      entry("alice : 3 incorrect password attempts ; TTY=pts/0 ; PWD=/ ; USER=root ; "
            "COMMAND=/bin/rm -rf /secret",
            5, "sudo"));
  ASSERT_TRUE(failure);
  EXPECT_EQ(failure->type, event_type::kAuthFailure);
  EXPECT_EQ(failure->severity, Severity::kWarning);
  EXPECT_EQ(failure->message.find("secret"), std::string::npos);
  EXPECT_EQ(failure->message.find("rm -rf"), std::string::npos);

  const auto unknown = classifier.classify(entry("weird line COMMAND=/bin/secret-tool", 6, "sudo"));
  ASSERT_TRUE(unknown);
  EXPECT_EQ(unknown->message.find("secret-tool"), std::string::npos);
}

TEST_F(ClassifierTest, ConfiguredSecurityIdentifiersGoToSecurityTopic) {
  const auto su = classifier.classify(entry("(to root) alice on pts/1", 6, "su"));
  ASSERT_TRUE(su);
  EXPECT_EQ(su->topic, Topic::kSecurity);
  EXPECT_EQ(su->type, event_type::kLog);

  const JournalClassifier custom({"doas"});
  const auto doas = custom.classify(entry("doas used", 6, "doas"));
  ASSERT_TRUE(doas);
  EXPECT_EQ(doas->topic, Topic::kSecurity);
  const auto not_listed = custom.classify(entry("login ok", 6, "login"));
  ASSERT_TRUE(not_listed);
  EXPECT_EQ(not_listed->topic, Topic::kServices);
}

// ---- services -----------------------------------------------------------------------------------

TEST_F(ClassifierTest, SystemdServiceFailures) {
  for (const char* message : {"nginx.service: Failed with result 'exit-code'.",
                              "nginx.service: Main process exited, code=exited, status=1/FAILURE",
                              "Unit nginx.service entered failed state."}) {
    const auto cls = classifier.classify(entry(message, 3, "systemd", "journal", "nginx.service"));
    ASSERT_TRUE(cls) << message;
    EXPECT_EQ(cls->topic, Topic::kServices);
    EXPECT_EQ(cls->type, event_type::kServiceFailed) << message;
    EXPECT_EQ(cls->severity, Severity::kError);
  }
  const auto by_comm = classifier.classify(
      entry("x.service: Failed with result 'timeout'.", 3, "", "journal", "", "systemd"));
  ASSERT_TRUE(by_comm);
  EXPECT_EQ(by_comm->type, event_type::kServiceFailed);

  const auto not_systemd =
      classifier.classify(entry("Failed with result 'x'", 3, "myapp", "journal", "myapp.service"));
  ASSERT_TRUE(not_systemd);
  EXPECT_EQ(not_systemd->type, event_type::kLog);
}

TEST_F(ClassifierTest, EverythingElseIsServicesLogWithPrioritySeverity) {
  struct Case {
    int priority;
    Severity severity;
  };
  for (const Case c :
       {Case{0, Severity::kCritical}, Case{1, Severity::kCritical}, Case{2, Severity::kCritical},
        Case{3, Severity::kError}, Case{4, Severity::kWarning}, Case{5, Severity::kInfo},
        Case{6, Severity::kInfo}, Case{7, Severity::kInfo}}) {
    const auto cls = classifier.classify(entry("some message", c.priority, "cron"));
    ASSERT_TRUE(cls);
    EXPECT_EQ(cls->topic, Topic::kServices);
    EXPECT_EQ(cls->type, event_type::kLog);
    EXPECT_EQ(cls->severity, c.severity) << c.priority;
  }
}

// ---- event construction -------------------------------------------------------------------------

TEST_F(ClassifierTest, MakeJournalEventFillsColumns) {
  JournalEntry e =
      entry("worker exited unexpectedly", 3, "myapp", "stdout", "myapp.service", "myapp");
  e.pid = 555;
  const auto cls = classifier.classify(e);
  ASSERT_TRUE(cls);
  const Event event = make_journal_event(e, *cls);
  EXPECT_EQ(event.ts, e.realtime_ms);
  EXPECT_EQ(event.source, "journald");
  EXPECT_EQ(event.unit, "myapp.service");
  EXPECT_EQ(event.pid, 555);
  EXPECT_EQ(event.process_name, "myapp");
  EXPECT_EQ(event.count, 1);
  EXPECT_FALSE(event.context_json);
  ASSERT_TRUE(event.fields_json);
  const auto fields = nlohmann::json::parse(*event.fields_json);
  EXPECT_EQ(fields["priority"], 3);
  EXPECT_EQ(fields["identifier"], "myapp");
  EXPECT_EQ(fields["transport"], "stdout");
}

TEST_F(ClassifierTest, MakeJournalEventTruncatesAndSanitizesMessage) {
  JournalEntry e = entry(std::string(2000, 'x') + "\n\xFF", 3, "myapp");
  const auto cls = classifier.classify(e);
  ASSERT_TRUE(cls);
  const Event event = make_journal_event(e, *cls);
  EXPECT_EQ(event.message.size(), 500U);
  EXPECT_FALSE(event.unit);
  JournalEntry k = kernel("kernel thing", 3);
  k.comm = "kernel";
  const Event kernel_event = make_journal_event(k, *classifier.classify(k));
  EXPECT_FALSE(kernel_event.process_name);
}

// ---- JournalCollector pipeline (no real journal)
// ---------------------------------------------------

class JournalPipelineTest : public ::testing::Test {
 protected:
  void make(int dedup_s, int limit) {
    JournalConfig config;
    config.dedup_window_s = dedup_s;
    config.rate_limit_per_unit_per_min = limit;
    collector = std::make_unique<JournalCollector>(
        config, [this](Record r) { records.push_back(std::move(r)); });
  }
  CollectorContext ctx() { return CollectorContext{clock, root, root, sink}; }
  [[nodiscard]] std::vector<Event> events_of_type(std::string_view type) const {
    std::vector<Event> out;
    for (const Event& e : sink.events) {
      if (e.type == type) out.push_back(e);
    }
    return out;
  }

  std::unique_ptr<JournalCollector> collector;
  FakeClock clock;
  CapturingSink sink;
  std::vector<Record> records;
  std::string root = "/unused";
};

TEST_F(JournalPipelineTest, DuplicatesWithinWindowAreMergedIntoOneEventWithCount) {
  make(10, 50);
  auto c = ctx();
  for (int i = 1; i <= 3; ++i) {
    collector->handle_entry(
        entry("read failed on block " + std::to_string(i), 4, "app", "stdout", "app.service"), c);
  }
  collector->handle_entry(entry("something else entirely", 4, "app", "stdout", "app.service"), c);
  collector->housekeeping(c);
  EXPECT_TRUE(sink.events.empty());  // still held back inside the dedup window
  clock.advance(5000);
  collector->housekeeping(c);
  EXPECT_TRUE(sink.events.empty());
  clock.advance(6000);
  collector->housekeeping(c);
  ASSERT_EQ(sink.events.size(), 2U);
  EXPECT_EQ(sink.events[0].count, 3);
  EXPECT_EQ(sink.events[0].message, "read failed on block 1");
  EXPECT_EQ(sink.events[1].count, 1);
  clock.advance(60000);
  collector->housekeeping(c);
  EXPECT_EQ(sink.events.size(), 2U);  // released events are not emitted twice
}

TEST_F(JournalPipelineTest, SameMessageFromDifferentUnitsIsNotMerged) {
  make(10, 50);
  auto c = ctx();
  collector->handle_entry(entry("failed", 4, "a", "stdout", "a.service"), c);
  collector->handle_entry(entry("failed", 4, "b", "stdout", "b.service"), c);
  clock.advance(11000);
  collector->housekeeping(c);
  EXPECT_EQ(sink.events.size(), 2U);
}

TEST_F(JournalPipelineTest, RateLimitDropsExcessAndEmitsOneSummaryPerUnitPerMinute) {
  make(1, 2);
  auto c = ctx();
  for (int i = 0; i < 5; ++i) {
    collector->handle_entry(entry("distinct message " + std::string(1, static_cast<char>('a' + i)),
                                  4, "noisy", "stdout", "noisy.service"),
                            c);
  }
  collector->handle_entry(entry("quiet message", 4, "quiet", "stdout", "quiet.service"), c);
  clock.advance(2000);
  collector->housekeeping(c);
  EXPECT_EQ(events_of_type(event_type::kLog).size(), 3U);            // 2 noisy + 1 quiet
  EXPECT_TRUE(events_of_type(event_type::kLogRateLimited).empty());  // minute not over yet

  clock.advance(61000);
  collector->housekeeping(c);
  const auto limited = events_of_type(event_type::kLogRateLimited);
  ASSERT_EQ(limited.size(), 1U);
  EXPECT_EQ(limited[0].unit, "noisy.service");
  EXPECT_EQ(limited[0].topic, Topic::kServices);
  EXPECT_EQ(nlohmann::json::parse(*limited[0].fields_json)["dropped"], 3);
  clock.advance(61000);
  collector->housekeeping(c);
  EXPECT_EQ(events_of_type(event_type::kLogRateLimited).size(), 1U);  // reported once
}

TEST_F(JournalPipelineTest, TriggerTypesGetContextAtDetectionTime) {
  make(10, 50);
  auto c = ctx();
  collector->handle_entry(kernel("Out of memory: Killed process 9 (hog) total-vm:1kB", 3), c);
  collector->handle_entry(entry("plain warning", 4, "app", "stdout", "app.service"), c);
  collector->shutdown(c);
  ASSERT_EQ(sink.events.size(), 2U);
  const auto oom = events_of_type(event_type::kOomKill);
  ASSERT_EQ(oom.size(), 1U);
  EXPECT_TRUE(oom[0].context_json);
  EXPECT_FALSE(events_of_type(event_type::kLog)[0].context_json);
}

TEST_F(JournalPipelineTest, ShutdownFlushesPendingEvents) {
  make(10, 50);
  auto c = ctx();
  collector->handle_entry(entry("pending", 4, "app", "stdout", "app.service"), c);
  EXPECT_TRUE(sink.events.empty());
  collector->shutdown(c);
  EXPECT_EQ(sink.events.size(), 1U);
}

TEST_F(JournalPipelineTest, UninterestingKernelLinesProduceNothing) {
  make(10, 50);
  auto c = ctx();
  collector->handle_entry(kernel("usb 1-1: new high-speed USB device", 6), c);
  collector->shutdown(c);
  EXPECT_TRUE(sink.events.empty());
}

TEST_F(JournalPipelineTest, OpeningTheRealJournalNeverCrashes) {
  make(10, 50);
  std::string error;
  const bool opened = collector->open(std::nullopt, error);
  EXPECT_EQ(opened, collector->is_open());
  if (!opened) {
    EXPECT_FALSE(error.empty());
    EXPECT_EQ(collector->fd(), -1);
  }
  auto c = ctx();
  collector->collect(c);  // harmless when closed
  collector->housekeeping(c);
  collector->shutdown(c);
}

}  // namespace
}  // namespace syssage
