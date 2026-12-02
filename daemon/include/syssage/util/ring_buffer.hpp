#pragma once

#include <cstddef>
#include <utility>
#include <vector>

namespace syssage {

// Fixed-capacity ring buffer: pushing into a full buffer overwrites the oldest element.
template <typename T>
class RingBuffer {
 public:
  explicit RingBuffer(std::size_t capacity) : items_(capacity == 0 ? 1 : capacity) {}

  void push(T value) {
    items_[(head_ + size_) % items_.size()] = std::move(value);
    if (size_ < items_.size()) {
      ++size_;
    } else {
      head_ = (head_ + 1) % items_.size();
    }
  }

  [[nodiscard]] std::size_t size() const { return size_; }
  [[nodiscard]] std::size_t capacity() const { return items_.size(); }
  [[nodiscard]] bool empty() const { return size_ == 0; }

  void clear() {
    head_ = 0;
    size_ = 0;
  }

  // Oldest first.
  [[nodiscard]] std::vector<T> to_vector() const {
    std::vector<T> out;
    out.reserve(size_);
    for (std::size_t i = 0; i < size_; ++i) out.push_back(items_[(head_ + i) % items_.size()]);
    return out;
  }

 private:
  std::vector<T> items_;
  std::size_t head_ = 0;
  std::size_t size_ = 0;
};

}  // namespace syssage
