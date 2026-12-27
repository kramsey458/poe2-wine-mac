// SPDX-License-Identifier: LGPL-2.1-or-later
#pragma once

#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <memory>
#include <mutex>

namespace dxmt {

// One instance per swapchain. All times are in microseconds. A command buffer
// can outlive its swapchain, so the completion only owns this timing object.
template<class Timer>
class FramePacing {
public:
  // Wide mode also accepts a steady 14.8 to 25 ms GPU cadence. Opt-in only.
  explicit FramePacing(bool wide = false) : longest_(wide ? 25000 : 14800) {}

  struct Sample {
    std::shared_ptr<FramePacing> source;
    uint64_t id = 0;
    int64_t requested = 0, previous = 0;
    bool direct_requested = false;
    mutable bool direct_used = false; // Synchronous result, never a pointer into the submitter.
  };

  static Sample begin(const std::shared_ptr<FramePacing>& source, uint64_t id) {
    const auto last = source->last_id_.load(std::memory_order_acquire);
    return {source, id, Timer::now(),
            id > 1 && last == id - 1 ? source->returned_.load(std::memory_order_relaxed) : 0};
  }

  // The CPU and GPU can have different clock epochs. Compare deltas only.
  // A missing timestamp, a skipped ticket or a late worker forces warm-up.
  void complete(uint64_t id, int64_t gpu) {
    const auto host = Timer::now();
    bool notify;
    {
      std::lock_guard<typename Timer::Mutex> lock(mutex_);
      const auto step = gpu - gpu_;
      const auto drift = host - host_ - step;
      // Never sleep on a stale long period. Drop it as soon as one step
      // moves by a quarter. Below 14.8 ms this leaves the estimate alone.
      const bool jump = settled_ && std::max(step, period_) > 14800 &&
          (step * 4 < period_ * 3 || step * 4 > period_ * 5);
      if (!gpu_ || !gpu || id != done_ + 1 || step < 7200 || step > longest_ || jump ||
          drift < -1800 || drift > 1800) {
        settled_ = 0;
      } else {
        period_ = settled_ ? (period_ * 7 + step) / 8 : step;
        if (settled_ < 5) ++settled_;
      }
      host_ = host;
      gpu_ = gpu;
      done_ = id;
      notify = waiting_;
    }
    if (notify) changed_.notify_one();
  }

  // Called only AFTER the queue has committed the frame and dropped its
  // locks. The application might still need to submit a Signal. Never wait
  // for a GPU fence, spin, retry a wake, or hold the queue while sleeping.
  // The adaptive budget applies only after an explicitly timestamped present.
  void finish(const Sample& s, bool timed_pair = false) {
    const auto start = Timer::now();
    const auto cpu = s.requested - s.previous;
    // Keep headroom after a long CPU frame. Recover by 110 us per frame.
    const auto demand = s.previous && cpu > 0
        ? std::max<int64_t>(std::min<int64_t>(cpu, 12500), demand_.load(std::memory_order_relaxed) - 110)
        : 12500;
    demand_.store(demand, std::memory_order_relaxed);
    if (demand < 11500 && s.id > skip_.load(std::memory_order_relaxed))
      pace(s.id, start, demand, timed_pair);
    const auto stop = Timer::now();
    if (stop - start > 8400) skip_.store(s.id + 60, std::memory_order_relaxed);
    returned_.store(stop, std::memory_order_relaxed);
    last_id_.store(s.id, std::memory_order_release);
  }

private:
  void pace(uint64_t id, int64_t start, int64_t demand, bool timed_pair) {
    if (timed_pair && demand >= 8250) return;
    std::unique_lock<typename Timer::Mutex> lock(mutex_, std::try_to_lock);
    if (!lock || waiting_ || settled_ < 5 || id <= done_ || id - done_ > 2) return;
    const auto now = Timer::now();
    const auto elapsed = now - host_;
    if (elapsed < 0 || elapsed >= period_) return;
    // Preserve the high-water CPU demand estimate. Mutable predictions
    // can shorten the budget, never push it beyond this frame's deadline.
    // A long period also misses by more. Only wide mode can exceed 14.8 ms.
    const auto margin = period_ > 14800 ? period_ / 16 : 0;
    const auto reserve = margin + (timed_pair ? std::max<int64_t>(4750, demand)
                                              : std::max<int64_t>(8050, demand + 1650));
    const auto deadline = std::min(host_ + int64_t(id - done_) * period_ - reserve,
                                   start + (timed_pair ? 8000 : 6700));

    if (done_ + 2 == id) {
      // Reserve room for Wine timer jitter. A deliberate budget cutoff
      // before the expected completion is not evidence of a stalled GPU.
      const auto limit = timed_pair ? (deadline - now - 80) / 1130
                                    : (deadline - now - 250) / 1250;
      if (limit < 1) return;
      const auto overdue = host_ + period_ + 650;
      waiting_ = true;
      const auto reason = changed_.wait_for(lock, std::chrono::milliseconds(limit));
      waiting_ = false;
      const auto woke = Timer::now();
      if (woke > deadline + (timed_pair ? 250 : 0) ||
          (done_ + 2 == id && reason == std::cv_status::timeout && woke >= overdue)) {
        skip_.store(id + 12, std::memory_order_relaxed);
        return;
      }
      if (timed_pair && reason == std::cv_status::timeout) return;
    }
    if (settled_ < 5 || done_ + 1 != id || demand >= 8250) return;
    // A new completion can shrink the original budget, never extend it.
    const auto until = std::min(deadline, host_ + period_ - reserve);
    if (timed_pair) {
      // One final timer only after the preceding frame has completed.
      // A completion or spurious wake ends the wait without a retry.
      const int64_t check = Timer::now();
      const auto limit = (until - check - 80) / 1130;
      if (limit < 1) return;
      waiting_ = true;
      changed_.wait_for(lock, std::chrono::milliseconds(limit));
      waiting_ = false;
      if (Timer::now() > until + 250)
        skip_.store(id + 12, std::memory_order_relaxed);
      return;
    }
    lock.unlock();
    const auto check = Timer::now();
    if (check - start < 4800 && until - check >= 1750) Timer::pad();
  }

  const int64_t longest_;
  std::atomic<int64_t> returned_{0}, demand_{12500};
  std::atomic<uint64_t> last_id_{0}, skip_{0};
  typename Timer::Mutex mutex_;
  typename Timer::Condition changed_;
  uint64_t done_ = 0;
  int64_t gpu_ = 0, host_ = 0, period_ = 0;
  unsigned settled_ = 0;
  bool waiting_ = false;
};

} // namespace dxmt
