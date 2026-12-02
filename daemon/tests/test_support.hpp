#pragma once

#include <unistd.h>

#include <atomic>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <string>
#include <utility>
#include <vector>

#include "syssage/collectors/collector.hpp"
#include "syssage/util/time.hpp"

namespace syssage::testing {

inline std::string fixture_dir() {
  return SYSSAGE_FIXTURE_DIR;
}

// Scratch directory under the build tree (never /tmp). Removed on destruction.
class TempTree {
 public:
  TempTree() {
    static std::atomic<int> counter{0};
    root_ = std::filesystem::path(SYSSAGE_TEST_SCRATCH_DIR) /
            ("t" + std::to_string(::getpid()) + "_" + std::to_string(counter++));
    std::filesystem::create_directories(root_);
  }
  ~TempTree() {
    std::error_code ec;
    std::filesystem::remove_all(root_, ec);
  }
  TempTree(const TempTree&) = delete;
  TempTree& operator=(const TempTree&) = delete;

  [[nodiscard]] std::string path() const { return root_.string(); }
  [[nodiscard]] std::string path(const std::string& rel) const { return (root_ / rel).string(); }

  void copy_from(const std::string& dir) {
    std::filesystem::copy(dir, root_,
                          std::filesystem::copy_options::recursive |
                              std::filesystem::copy_options::overwrite_existing);
  }
  void write(const std::string& rel, const std::string& content) {
    const auto target = root_ / rel;
    std::filesystem::create_directories(target.parent_path());
    std::ofstream out(target, std::ios::trunc);
    out << content;
  }
  void remove(const std::string& rel) {
    std::error_code ec;
    std::filesystem::remove_all(root_ / rel, ec);
  }

 private:
  std::filesystem::path root_;
};

inline std::string read_fixture(const std::string& rel) {
  std::ifstream in(fixture_dir() + "/" + rel);
  return std::string(std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>());
}

class FakeClock final : public IClock {
 public:
  [[nodiscard]] int64_t wall_ms() const override { return wall; }
  [[nodiscard]] int64_t mono_ms() const override { return mono; }
  void advance(int64_t ms) {
    wall += ms;
    mono += ms;
  }
  int64_t wall = 1'761'882'000'000;  // 2025-10-31 03:40:00 UTC (a minute boundary)
  int64_t mono = 1'000;
};

class CapturingSink final : public RecordSink {
 public:
  void on_sample(MetricSample sample) override { samples.push_back(std::move(sample)); }
  void on_event(Event event) override { events.push_back(std::move(event)); }
  void attach_context(Event& event) override {
    if (event.type == event_type::kOomKill || event.type == event_type::kServiceFailed) {
      event.context_json = "{\"ctx\":true}";
    }
  }
  std::vector<MetricSample> samples;
  std::vector<Event> events;
};

}  // namespace syssage::testing
