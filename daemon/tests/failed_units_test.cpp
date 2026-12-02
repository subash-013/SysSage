#include "syssage/collectors/failed_units.hpp"

#include <gtest/gtest.h>

#include <deque>

#include "test_support.hpp"

namespace syssage {
namespace {

using testing::CapturingSink;
using testing::FakeClock;

TEST(FailedUnitsParser, ParsesSystemctlOutputVariants) {
  const std::string output =
      "● nginx.service      loaded failed failed Nginx web server\n"
      "  cron.service       loaded failed failed Regular background processing\n"
      "* old.timer          loaded failed failed with bullet ascii\n"
      "  sshd.service       loaded active running OpenBSD Secure Shell server\n"
      "\n"
      "garbage line\n";
  const auto units = parse_systemctl_failed(output);
  ASSERT_EQ(units.size(), 3U);
  EXPECT_EQ(units[0].name, "nginx.service");
  EXPECT_EQ(units[0].sub_state, "failed");
  EXPECT_EQ(units[1].name, "cron.service");
  EXPECT_EQ(units[2].name, "old.timer");
  EXPECT_TRUE(parse_systemctl_failed("").empty());
}

class FakeUnitSource final : public IUnitSource {
 public:
  std::optional<std::vector<FailedUnit>> list_failed() override {
    if (responses.empty()) return std::nullopt;
    auto next = responses.front();
    responses.pop_front();
    return next;
  }
  std::deque<std::optional<std::vector<FailedUnit>>> responses;
};

TEST(FailedUnitsCollector, EmitsOnlyOnTransitionAndRearmsAfterRecovery) {
  auto source = std::make_unique<FakeUnitSource>();
  FakeUnitSource* fake = source.get();
  FailedUnitsCollector collector(std::chrono::seconds(30), std::move(source));
  FakeClock clock;
  CapturingSink sink;
  const std::string root = "/unused";
  CollectorContext ctx{clock, root, root, sink};

  fake->responses = {
      std::vector<FailedUnit>{{"old.service", "failed"}},                               // priming
      std::vector<FailedUnit>{{"old.service", "failed"}},                               // unchanged
      std::vector<FailedUnit>{{"old.service", "failed"}, {"nginx.service", "failed"}},  // new
      std::vector<FailedUnit>{{"nginx.service", "failed"}},     // old cleared
      std::vector<FailedUnit>{},                                // all cleared
      std::vector<FailedUnit>{{"nginx.service", "exit-code"}},  // fails again
  };
  for (int i = 0; i < 6; ++i) collector.collect(ctx);

  ASSERT_EQ(sink.samples.size(), 6U);
  EXPECT_EQ(*sink.samples[2].failed_units,
            (std::vector<std::string>{"nginx.service", "old.service"}));
  ASSERT_EQ(sink.events.size(), 2U);
  const Event& first = sink.events[0];
  EXPECT_EQ(first.type, event_type::kServiceFailed);
  EXPECT_EQ(first.source, source::kSystemd);
  EXPECT_EQ(first.topic, Topic::kServices);
  EXPECT_EQ(first.severity, Severity::kError);
  EXPECT_EQ(first.unit, "nginx.service");
  EXPECT_EQ(first.fields_json, R"({"active_state":"failed","sub_state":"failed"})");
  EXPECT_EQ(sink.events[1].unit, "nginx.service");
  EXPECT_EQ(sink.events[1].fields_json, R"({"active_state":"failed","sub_state":"exit-code"})");
}

TEST(FailedUnitsCollector, ListingFailureEmitsSingleCollectorError) {
  auto source = std::make_unique<FakeUnitSource>();
  FailedUnitsCollector collector(std::chrono::seconds(30), std::move(source));
  FakeClock clock;
  CapturingSink sink;
  const std::string root = "/unused";
  CollectorContext ctx{clock, root, root, sink};
  collector.collect(ctx);
  collector.collect(ctx);
  ASSERT_EQ(sink.events.size(), 1U);
  EXPECT_EQ(sink.events[0].type, event_type::kCollectorError);
  EXPECT_TRUE(sink.samples.empty());
}

TEST(FailedUnitsCollector, SystemdUnitSourceDoesNotCrashWithoutBus) {
  SystemdUnitSource source;  // works (or degrades) depending on the host; must not throw
  const auto units = source.list_failed();
  if (units) {
    for (const auto& unit : *units) EXPECT_FALSE(unit.name.empty());
  }
}

}  // namespace
}  // namespace syssage
