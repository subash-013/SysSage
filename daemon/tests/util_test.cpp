#include <gtest/gtest.h>

#include <chrono>
#include <csignal>
#include <thread>

#include "syssage/reactor.hpp"
#include "syssage/util/bounded_queue.hpp"
#include "syssage/util/fd.hpp"
#include "syssage/util/json.hpp"
#include "syssage/util/ring_buffer.hpp"
#include "syssage/util/time.hpp"
#include "test_support.hpp"

namespace syssage {
namespace {

TEST(RingBuffer, OverwritesOldestAndKeepsOrder) {
  RingBuffer<int> ring(3);
  EXPECT_TRUE(ring.empty());
  for (int i = 1; i <= 5; ++i) ring.push(i);
  EXPECT_EQ(ring.size(), 3U);
  EXPECT_EQ(ring.to_vector(), (std::vector<int>{3, 4, 5}));
  ring.clear();
  EXPECT_TRUE(ring.to_vector().empty());
  ring.push(9);
  EXPECT_EQ(ring.to_vector(), (std::vector<int>{9}));
}

TEST(BoundedQueue, PopBatchReturnsInOrder) {
  BoundedQueue<int> queue(10);
  for (int i = 0; i < 5; ++i) ASSERT_TRUE(queue.push(i, false));
  std::vector<int> out;
  EXPECT_EQ(queue.pop_batch(out, 3, std::chrono::milliseconds(10)), 3U);
  EXPECT_EQ(queue.pop_batch(out, 3, std::chrono::milliseconds(10)), 2U);
  EXPECT_EQ(out, (std::vector<int>{0, 1, 2, 3, 4}));
  EXPECT_EQ(queue.take_dropped(), 0U);
}

TEST(BoundedQueue, OverflowDropsOldestDroppableFirst) {
  BoundedQueue<int> queue(3);
  ASSERT_TRUE(queue.push(1, false));  // important
  ASSERT_TRUE(queue.push(2, true));   // droppable (info)
  ASSERT_TRUE(queue.push(3, true));
  ASSERT_TRUE(queue.push(4, false));  // overflow -> drops 2 (oldest droppable)
  ASSERT_TRUE(queue.push(5, false));  // overflow -> drops 3
  std::vector<int> out;
  (void)queue.pop_batch(out, 10, std::chrono::milliseconds(1));
  EXPECT_EQ(out, (std::vector<int>{1, 4, 5}));
  EXPECT_EQ(queue.take_dropped(), 2U);
  EXPECT_EQ(queue.take_dropped(), 0U);  // counter reset after reading
  EXPECT_EQ(queue.total_dropped(), 2U);
}

TEST(BoundedQueue, IncomingDroppableIsDroppedWhenQueueHoldsOnlyImportant) {
  BoundedQueue<int> queue(2);
  ASSERT_TRUE(queue.push(1, false));
  ASSERT_TRUE(queue.push(2, false));
  ASSERT_TRUE(queue.push(3, true));  // dropped itself
  std::vector<int> out;
  (void)queue.pop_batch(out, 10, std::chrono::milliseconds(1));
  EXPECT_EQ(out, (std::vector<int>{1, 2}));
  EXPECT_EQ(queue.take_dropped(), 1U);
}

TEST(BoundedQueue, ImportantRecordEvictsOldestWhenNothingDroppable) {
  BoundedQueue<int> queue(2);
  ASSERT_TRUE(queue.push(1, false));
  ASSERT_TRUE(queue.push(2, false));
  ASSERT_TRUE(queue.push(3, false));
  std::vector<int> out;
  (void)queue.pop_batch(out, 10, std::chrono::milliseconds(1));
  EXPECT_EQ(out, (std::vector<int>{2, 3}));
  EXPECT_EQ(queue.take_dropped(), 1U);
}

TEST(BoundedQueue, CloseWakesConsumerAndRejectsProducers) {
  BoundedQueue<int> queue(4);
  ASSERT_TRUE(queue.push(1, false));
  queue.close();
  EXPECT_FALSE(queue.push(2, false));
  EXPECT_FALSE(queue.finished());
  std::vector<int> out;
  EXPECT_EQ(queue.pop_batch(out, 10, std::chrono::seconds(5)), 1U);  // returns immediately
  EXPECT_TRUE(queue.finished());
}

TEST(BoundedQueue, ConsumerWokenByFullBatch) {
  BoundedQueue<int> queue(100);
  std::vector<int> out;
  std::thread producer([&] {
    for (int i = 0; i < 5; ++i) ASSERT_TRUE(queue.push(i, false));
  });
  EXPECT_EQ(queue.pop_batch(out, 5, std::chrono::seconds(5)), 5U);
  producer.join();
}

TEST(Json, SanitizeReplacesInvalidUtf8AndControlChars) {
  EXPECT_EQ(sanitize_text("ok text"), "ok text");
  EXPECT_EQ(sanitize_text("a\nb\tc"), "a b c");
  EXPECT_EQ(sanitize_text("bad\xFF"
                          "byte"),
            "bad\xEF\xBF\xBD"
            "byte");
  EXPECT_EQ(sanitize_text("caf\xC3\xA9"), "caf\xC3\xA9");  // valid 2-byte sequence kept
  EXPECT_EQ(sanitize_text("trunc\xE2\x82"), "trunc\xEF\xBF\xBD\xEF\xBF\xBD");
}

TEST(Json, TruncateKeepsCharacterBoundaries) {
  EXPECT_EQ(truncate_text("abcdef", 3), "abc");
  EXPECT_EQ(truncate_text("abc", 10), "abc");
  const std::string text =
      "ab\xC3\xA9"
      "cd";  // 'é' occupies bytes 2-3
  EXPECT_EQ(truncate_text(text, 3), "ab");
  EXPECT_EQ(truncate_text(text, 4), "ab\xC3\xA9");
}

TEST(Json, DumpNeverThrowsOnInvalidUtf8AndRoundsOneDecimal) {
  const auto json = nlohmann::json{{"name", std::string("x\xFFy")}};
  EXPECT_NO_THROW({ (void)dump_json(json); });
  EXPECT_DOUBLE_EQ(round1(87.249), 87.2);
  EXPECT_DOUBLE_EQ(round1(87.25), 87.3);
  ProcInfo proc;
  proc.pid = 4211;
  proc.name = "java";
  proc.cpu_pct = 87.24;
  proc.rss_mb = 6120.44;
  proc.threads = 42;
  proc.state = 'R';
  EXPECT_EQ(
      dump_json(proc_to_json(proc)),
      R"({"cpu_pct":87.2,"name":"java","pid":4211,"rss_mb":6120.4,"state":"R","threads":42})");
  EXPECT_EQ(proc_list_to_json({proc, proc, proc}, 2).size(), 2U);
}

TEST(Time, MinuteFlooringAndFormatting) {
  EXPECT_EQ(floor_to_minute_s(1'761'882'000'123), 1'761'882'000 / 60 * 60);
  EXPECT_EQ(floor_to_minute_s(60'000), 60);
  EXPECT_EQ(floor_to_minute_s(59'999), 0);
  EXPECT_EQ(floor_to_minute_s(-1), -60);
  EXPECT_EQ(format_hms_utc(1'761'882'000'000), "03:40:00");
  EXPECT_EQ(format_iso8601_utc(1'761'882'000'000), "2025-10-31T03:40:00Z");
  SystemClock clock;
  EXPECT_GT(clock.wall_ms(), 1'700'000'000'000);
  const int64_t a = clock.mono_ms();
  EXPECT_GE(clock.mono_ms(), a);
}

TEST(Fd, ReadFileAndUniqueFd) {
  testing::TempTree tree;
  tree.write("a.txt", "hello");
  EXPECT_EQ(read_file(tree.path("a.txt")), "hello");
  EXPECT_FALSE(read_file(tree.path("missing")));
  EXPECT_FALSE(read_file(tree.path("a.txt"), 2));  // larger than max_bytes
  UniqueFd fd;
  EXPECT_FALSE(fd.valid());
  UniqueFd moved(::dup(0));
  EXPECT_TRUE(moved.valid());
  UniqueFd target = std::move(moved);
  EXPECT_FALSE(moved.valid());  // NOLINT(bugprone-use-after-move)
  EXPECT_TRUE(target.valid());
}

TEST(Reactor, TimersFireAndStopEndsLoop) {
  Reactor reactor;
  int ticks = 0;
  int immediate = 0;
  ASSERT_TRUE(reactor.add_timer(std::chrono::milliseconds(10), [&] {
    if (++ticks == 3) reactor.stop();
  }));
  ASSERT_TRUE(reactor.add_timer(
      std::chrono::hours(1), [&] { ++immediate; }, true));
  EXPECT_FALSE(reactor.add_timer(std::chrono::milliseconds(0), [] {}));
  EXPECT_TRUE(reactor.run());
  EXPECT_EQ(ticks, 3);
  EXPECT_EQ(immediate, 1);
}

TEST(Reactor, ExceptionsInCallbacksDoNotEscapeTheLoop) {
  Reactor reactor;
  int calls = 0;
  ASSERT_TRUE(reactor.add_timer(std::chrono::milliseconds(5), [&] {
    if (++calls == 2) reactor.stop();
    throw std::runtime_error("boom");
  }));
  EXPECT_TRUE(reactor.run());
  EXPECT_EQ(calls, 2);
}

TEST(Reactor, SigtermIsDeliveredThroughSignalfd) {
  Reactor reactor;
  int received = 0;
  reactor.set_signal_handler([&](int signo) { received = signo; });
  ASSERT_TRUE(reactor.add_timer(std::chrono::milliseconds(5), [] { ::raise(SIGTERM); }));
  EXPECT_TRUE(reactor.run());
  EXPECT_EQ(received, SIGTERM);
}

TEST(Reactor, WatchesFileDescriptors) {
  int pipe_fds[2];
  ASSERT_EQ(::pipe(pipe_fds), 0);
  UniqueFd read_end(pipe_fds[0]);
  UniqueFd write_end(pipe_fds[1]);
  Reactor reactor;
  char received = 0;
  ASSERT_TRUE(reactor.add_fd(read_end.get(), EPOLLIN, [&](uint32_t) {
    EXPECT_EQ(::read(read_end.get(), &received, 1), 1);
    reactor.stop();
  }));
  ASSERT_TRUE(reactor.add_timer(std::chrono::milliseconds(5),
                                [&] { EXPECT_EQ(::write(write_end.get(), "x", 1), 1); }));
  EXPECT_TRUE(reactor.run());
  EXPECT_EQ(received, 'x');
}

}  // namespace
}  // namespace syssage
