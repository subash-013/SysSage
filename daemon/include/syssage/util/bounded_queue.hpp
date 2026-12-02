#pragma once

#include <chrono>
#include <condition_variable>
#include <cstddef>
#include <cstdint>
#include <deque>
#include <mutex>
#include <utility>
#include <vector>

namespace syssage {

// Multi-producer / single-consumer bounded queue. Producers never block.
// Overflow policy: drop the oldest *droppable* record; if none is droppable, drop the incoming
// record when it is droppable, otherwise the oldest record. Every drop increments a counter.
template <typename T>
class BoundedQueue {
 public:
  explicit BoundedQueue(std::size_t capacity) : capacity_(capacity == 0 ? 1 : capacity) {}

  // Returns false only when the queue is closed (the item is discarded).
  bool push(T item, bool droppable) {
    {
      std::lock_guard<std::mutex> lock(mutex_);
      if (closed_) return false;
      if (items_.size() >= capacity_) {
        if (!make_room(droppable)) {
          ++dropped_pending_;
          ++dropped_total_;
          return true;
        }
      }
      items_.push_back(Entry{std::move(item), droppable});
    }
    cv_.notify_one();
    return true;
  }

  // Waits until `max_items` are queued, the queue is closed, or `max_wait` elapsed; then moves up
  // to `max_items` into `out`. Returns the number moved (0 + closed => consumer should finish).
  std::size_t pop_batch(std::vector<T>& out, std::size_t max_items,
                        std::chrono::milliseconds max_wait) {
    std::unique_lock<std::mutex> lock(mutex_);
    cv_.wait_for(lock, max_wait, [&] { return closed_ || items_.size() >= max_items; });
    std::size_t moved = 0;
    while (!items_.empty() && moved < max_items) {
      out.push_back(std::move(items_.front().item));
      items_.pop_front();
      ++moved;
    }
    return moved;
  }

  void close() {
    {
      std::lock_guard<std::mutex> lock(mutex_);
      closed_ = true;
    }
    cv_.notify_all();
  }

  // Number of records dropped since the previous call.
  uint64_t take_dropped() {
    std::lock_guard<std::mutex> lock(mutex_);
    const uint64_t dropped_count = dropped_pending_;
    dropped_pending_ = 0;
    return dropped_count;
  }

  [[nodiscard]] uint64_t total_dropped() const {
    std::lock_guard<std::mutex> lock(mutex_);
    return dropped_total_;
  }

  [[nodiscard]] std::size_t size() const {
    std::lock_guard<std::mutex> lock(mutex_);
    return items_.size();
  }

  [[nodiscard]] bool closed() const {
    std::lock_guard<std::mutex> lock(mutex_);
    return closed_;
  }

  [[nodiscard]] bool finished() const {
    std::lock_guard<std::mutex> lock(mutex_);
    return closed_ && items_.empty();
  }

 private:
  struct Entry {
    T item;
    bool droppable;
  };

  // Frees one slot. Returns false if the incoming item itself must be dropped.
  bool make_room(bool incoming_droppable) {
    for (auto it = items_.begin(); it != items_.end(); ++it) {
      if (it->droppable) {
        items_.erase(it);
        ++dropped_pending_;
        ++dropped_total_;
        return true;
      }
    }
    if (incoming_droppable) return false;
    items_.pop_front();
    ++dropped_pending_;
    ++dropped_total_;
    return true;
  }

  const std::size_t capacity_;
  mutable std::mutex mutex_;
  std::condition_variable cv_;
  std::deque<Entry> items_;
  bool closed_ = false;
  uint64_t dropped_pending_ = 0;
  uint64_t dropped_total_ = 0;
};

}  // namespace syssage
