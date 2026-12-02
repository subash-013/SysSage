#include "syssage/config.hpp"

#include <gtest/gtest.h>

#include "test_support.hpp"

namespace syssage {
namespace {

TEST(Config, EmptyDocumentYieldsSpecDefaults) {
  std::string error;
  const auto cfg = parse_config("", error);
  ASSERT_TRUE(cfg) << error;
  EXPECT_EQ(cfg->database.events_db_path, "/var/lib/syssage/events.db");
  EXPECT_EQ(cfg->logging.level, "INFO");
  EXPECT_EQ(cfg->logging.max_file_size_bytes, 10ULL * 1024 * 1024);
  EXPECT_EQ(cfg->logging.max_backup_files, 5);
  EXPECT_EQ(cfg->daemon.proc_root, "/proc");
  EXPECT_EQ(cfg->intervals.sample_s, 5);
  EXPECT_EQ(cfg->intervals.processes_s, 10);
  EXPECT_EQ(cfg->intervals.disk_usage_s, 60);
  EXPECT_EQ(cfg->intervals.failed_units_s, 30);
  EXPECT_EQ(cfg->retention.events_days, 14);
  EXPECT_EQ(cfg->retention.metrics_days, 30);
  EXPECT_EQ(cfg->triggers.cooldown_s, 300);
  EXPECT_DOUBLE_EQ(cfg->triggers.cpu_high_pct, 90);
  EXPECT_EQ(cfg->triggers.cpu_high_samples, 6);
  EXPECT_EQ(cfg->triggers.disk_cooldown_s, 3600);
  EXPECT_EQ(cfg->journal.dedup_window_s, 10);
  EXPECT_EQ(cfg->journal.rate_limit_per_unit_per_min, 50);
  EXPECT_EQ(cfg->journal.security_identifiers.size(), 4U);
  EXPECT_EQ(cfg->network.exclude_prefixes.size(), 5U);
}

TEST(Config, ParsesAllSections) {
  const std::string text = R"(
[database]
events_db_path = "/tmp/x.db"
[logging]
level = "debug"
directory = "/tmp/logs"
max_file_size = "2mb"
max_backup_files = 3
[daemon]
proc_root = "/fake/proc"
sys_root = "/fake/sys"
queue_capacity = 500
heartbeat_interval_s = 60
[intervals_s]
sample = 2
processes = 4
disk_usage = 30
failed_units = 15
[retention_days]
events = 3
metrics = 7
[triggers]
cooldown_s = 30
cpu_high_pct = 20
cpu_high_samples = 2
mem_avail_low_pct = 15.5
psi_cpu_some = 50
disk_used_pct = 80
[network]
exclude_prefixes = ["lo", "tun"]
[disk]
include_dm = true
[journal]
dedup_window_s = 3
rate_limit_per_unit_per_min = 7
security_identifiers = ["sshd"]
)";
  std::string error;
  const auto cfg = parse_config(text, error);
  ASSERT_TRUE(cfg) << error;
  EXPECT_EQ(cfg->database.events_db_path, "/tmp/x.db");
  EXPECT_EQ(cfg->logging.level, "DEBUG");
  EXPECT_EQ(cfg->logging.directory, "/tmp/logs");
  EXPECT_EQ(cfg->logging.max_file_size_bytes, 2ULL * 1024 * 1024);
  EXPECT_EQ(cfg->logging.max_backup_files, 3);
  EXPECT_EQ(cfg->daemon.proc_root, "/fake/proc");
  EXPECT_EQ(cfg->daemon.queue_capacity, 500U);
  EXPECT_EQ(cfg->daemon.heartbeat_interval_s, 60);
  EXPECT_EQ(cfg->intervals.sample_s, 2);
  EXPECT_EQ(cfg->retention.metrics_days, 7);
  EXPECT_DOUBLE_EQ(cfg->triggers.cpu_high_pct, 20);
  EXPECT_DOUBLE_EQ(cfg->triggers.mem_avail_low_pct, 15.5);
  EXPECT_EQ(cfg->network.exclude_prefixes, (std::vector<std::string>{"lo", "tun"}));
  EXPECT_TRUE(cfg->disk.include_dm);
  EXPECT_EQ(cfg->journal.rate_limit_per_unit_per_min, 7);
  EXPECT_EQ(cfg->journal.security_identifiers, (std::vector<std::string>{"sshd"}));
}

TEST(Config, RejectsInvalidInput) {
  std::string error;
  EXPECT_FALSE(parse_config("[daemon\n", error));
  EXPECT_FALSE(error.empty());
  EXPECT_FALSE(parse_config("[intervals_s]\nsample = 0\n", error));
  EXPECT_NE(error.find("sample"), std::string::npos);
  EXPECT_FALSE(parse_config("[intervals_s]\nsample = \"fast\"\n", error));
  EXPECT_FALSE(parse_config("[triggers]\ncpu_high_pct = 150\n", error));
  EXPECT_FALSE(parse_config("[triggers]\ncpu_high_pct = nan\n", error));
  EXPECT_FALSE(parse_config("[logging]\nlevel = \"loud\"\n", error));
  EXPECT_NE(error.find("[logging] level"), std::string::npos);
  EXPECT_FALSE(parse_config("[logging]\nmax_file_size = \"ten\"\n", error));
  EXPECT_NE(error.find("max_file_size"), std::string::npos);
  EXPECT_FALSE(parse_config("[logging]\nmax_backup_files = 0\n", error));
  EXPECT_FALSE(parse_config("[database]\nevents_db_path = \"\"\n", error));
  EXPECT_FALSE(parse_config("[network]\nexclude_prefixes = [1, 2]\n", error));
  EXPECT_FALSE(parse_config("[disk]\ninclude_dm = \"yes\"\n", error));
  EXPECT_FALSE(parse_config("daemon = []\n", error));
  EXPECT_NE(error.find("[daemon] must be a table"), std::string::npos);
  EXPECT_FALSE(parse_config("[intervals_s]\nsmaple = 10\n", error));
  EXPECT_NE(error.find("unknown key 'smaple'"), std::string::npos);
}

TEST(Config, LoadFromFileAndMissingFile) {
  testing::TempTree tree;
  tree.write("c.toml", "[retention_days]\nevents = 2\n");
  std::string error;
  const auto cfg = load_config(tree.path("c.toml"), error);
  ASSERT_TRUE(cfg) << error;
  EXPECT_EQ(cfg->retention.events_days, 2);
  EXPECT_FALSE(load_config(tree.path("nope.toml"), error));
  EXPECT_NE(error.find("cannot open"), std::string::npos);
}

TEST(Config, RelativePathsResolveAgainstTheConfigFileDirectory) {
  std::string error;
  const auto cfg = parse_config(
      "[database]\nevents_db_path = \"run/events.db\"\n[logging]\ndirectory = \"logs\"\n", error,
      "/opt/syssage");
  ASSERT_TRUE(cfg) << error;
  EXPECT_EQ(cfg->database.events_db_path, "/opt/syssage/run/events.db");
  EXPECT_EQ(cfg->logging.directory, "/opt/syssage/logs");
  const auto absolute =
      parse_config("[database]\nevents_db_path = \"/data/e.db\"\n", error, "/opt");
  ASSERT_TRUE(absolute) << error;
  EXPECT_EQ(absolute->database.events_db_path, "/data/e.db");
}

TEST(Config, ShippedUnifiedConfigIsValid) {
  std::string error;
  const auto cfg = load_config(std::string(SYSSAGE_FIXTURE_DIR) + "/../../../config.toml", error);
  ASSERT_TRUE(cfg) << error;
  EXPECT_EQ(cfg->logging.level, "INFO");
  EXPECT_EQ(cfg->database.events_db_path, "/var/lib/syssage/events.db");
}

}  // namespace
}  // namespace syssage
