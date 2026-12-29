// SPDX-License-Identifier: LGPL-2.1-or-later
#pragma once

#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <memory>
#include <mutex>
#include <string_view>
#include <utility>

namespace dxmt {

// One instance per swapchain. All times are in microseconds. A command buffer
// can outlive its swapchain, so the completion only owns this timing object.
template<class Timer>
class FramePacing {
public:
  struct Sample {
    std::shared_ptr<FramePacing> source;
    uint64_t id = 0;
    int64_t requested = 0, previous = 0;
    bool direct_requested = false;
    mutable bool direct_used = false; // Synchronous result, never a pointer into the submitter.
  };

  // The second mode aims at the end of the GPU's queue. See aim(). With turns
  // it is off, on, on, off in blocks of 240 frames. reserve is the part of the
  // queue that stays, to hide a sudden long CPU frame.
  explicit FramePacing(bool fresh = false, bool turns = false, int64_t reserve = 0)
      : fresh_(fresh), turns_(turns), reserve_(reserve) {}

  // DXMT_LAB_FRESH_RESERVE: whole milliseconds from 0 to 20. Anything else means 5.
  static int64_t reserve(std::string_view text) {
    int64_t ms = text.empty() ? 5 : 0;
    for (const char c : text) {
      if (c < '0' || c > '9') return 5000;
      ms = ms * 10 + c - '0';
      if (ms > 20) return 5000;
    }
    return ms * 1000;
  }

  static Sample begin(const std::shared_ptr<FramePacing>& source, uint64_t id) {
    const auto last = source->last_id_.load(std::memory_order_acquire);
    return {source, id, Timer::now(),
            id > 1 && last == id - 1 ? source->returned_.load(std::memory_order_relaxed) : 0};
  }

  // The CPU and GPU can have different clock epochs. Compare deltas only.
  // A missing timestamp, a skipped ticket or a late worker forces warm-up.
  // busy is the GPU time of this frame without gaps. Only the second mode reads it.
  void complete(uint64_t id, int64_t gpu, int64_t busy = 0) {
    const auto host = Timer::now();
    bool notify;
    {
      std::lock_guard<typename Timer::Mutex> lock(mutex_);
      const auto step = gpu - gpu_;
      const auto drift = host - host_ - step;
      if (!gpu_ || !gpu || id != done_ + 1 || step < 7200 || step > 14800 ||
          drift < -1800 || drift > 1800) {
        settled_ = 0;
      } else {
        period_ = settled_ ? (period_ * 7 + step) / 8 : step;
        if (settled_ < 5) ++settled_;
      }
      if (fresh_) arrive(id, host, gpu, busy);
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
    const int64_t most = fresh_ ? 14000 : 12500;
    // A CPU frame longer than the margin and the reserve hide.
    const bool stall = s.previous && cpu > demand_.load(std::memory_order_relaxed) + 1500 + std::max<int64_t>(reserve_, 2500);
    const auto demand = s.previous && cpu > 0
        ? std::max<int64_t>(std::min<int64_t>(cpu, most), demand_.load(std::memory_order_relaxed) - 110)
        : 12500;
    demand_.store(demand, std::memory_order_relaxed);
    if (fresh_)
      aim(s.id, start, demand, stall);
    else if (demand < 11500 && s.id > skip_.load(std::memory_order_relaxed))
      pace(s.id, start, demand, timed_pair);
    const auto stop = Timer::now();
    if (!fresh_ && stop - start > 8400) skip_.store(s.id + 60, std::memory_order_relaxed);
    returned_.store(stop, std::memory_order_relaxed);
    last_id_.store(s.id, std::memory_order_release);
  }

  struct Counts { uint64_t frames = 0, paced = 0, waited = 0, late = 0, pauses = 0, stalls = 0; };
  Counts counts() {
    std::lock_guard<typename Timer::Mutex> lock(mutex_);
    return counts_;
  }

private:
  // One completed frame, for the second mode. The lock is held.
  void arrive(uint64_t id, int64_t host, int64_t gpu, int64_t busy) {
    ++counts_.frames;
    if (id >= resume_) away_ = std::max<int64_t>(away_ - 50, 0);
    if (gpu) {
      // The worker wakes a little after the GPU ends, never before. The smallest
      // recent difference joins the clocks without that delay. A jump starts over.
      const auto lag = host - gpu;
      offset_ = gpu_ && lag - offset_ < 50000 ? std::min(lag, offset_ + 20) : lag;
      end_ = gpu + offset_;
    }
    if (!gpu || !gpu_ || busy <= 0 || gpu - gpu_ < busy || id != done_ + 1) {
      known_ = 0;
      return;
    }
    work_[known_++ % Look] = busy;
    // A gap on the GPU behind a paced frame is time the wait has cost, up to
    // the length of that wait.
    const auto& past = waits_[(id - 1) % 4];
    const auto idle = std::min(gpu - gpu_ - busy, past.first == id - 1 ? past.second : 0);
    const bool late = idle > 500;
    extra_ = late ? std::min<int64_t>(extra_ + 1000, 3000) : std::max<int64_t>(extra_ - 20, 0);
    debt_ += (late ? idle : 0) - debt_ * std::min<int64_t>(busy, 4000000) / 4000000;
    counts_.late += late;
    if (debt_ <= 9000) return;
    // The waits have cost over 9 ms in about four seconds. Let the queue hide
    // late frames for a while, longer each time it happens soon again.
    if (id > resume_ + 1200) pause_ = 300;
    resume_ = id + pause_;
    pause_ = std::min(pause_ * 2, 1200u);
    away_ = Away;
    debt_ = 0;
    ++counts_.pauses;
  }

  // Return when the GPU has only the game's CPU time and a margin left to do,
  // so the next frame arrives just before the GPU would run dry. A frame that
  // waits in the queue shows older input and gains nothing. The wait never
  // depends on the drawable, whose return moves with the passes of the frame.
  // A stall often comes with more of them, as in a load. So it ends the waits at
  // once, and they come back over 400 frames. A stall can make a gap longer by
  // as much as the wait before it, so no wait is longer than 15 ms.
  void aim(uint64_t id, int64_t start, int64_t demand, bool stall) {
    std::unique_lock<typename Timer::Mutex> lock(mutex_);
    if (stall) {
      away_ = Away;
      ++counts_.stalls;
    }
    if (waiting_ || (turns_ && !(((id - 1) / 240 + 1) & 2))) return;
    // macOS ends a wait up to a quarter late. Each step takes four fifths of
    // the rest, so the sum of the steps ends in time. Three frames are open when
    // the drawable comes back before the worker has seen the end of the oldest.
    for (unsigned step = 0; step < 8; ++step) {
      if (known_ < Look || id <= done_ || id - done_ > 3 || id < resume_) return;
      const auto range = std::minmax_element(work_, work_ + Look);
      // Nothing to aim at while the frames differ this much.
      if (*range.second - *range.first > 5000) return;
      // Near 90 FPS the queue is short. Waits would save about 1 ms there and
      // make the starts less even. So they begin at 80 FPS and end at 87.
      if (*range.first < 11500) heavy_ = false;
      else if (*range.first >= 12500) heavy_ = true;
      if (!heavy_) {
        away_ = std::max<int64_t>(away_, 2500);
        return;
      }
      const auto now = Timer::now();
      const auto until = std::min(end_ + int64_t(id - done_) * *range.first - demand - 1500 - extra_ - reserve_ - away_,
                                  start + 15000);
      if (until - now < 300) return;
      const auto part = (until - now) * 4 / 5;
      if (part >= 1000) {
        // A completed frame ends the wait early, and the loop looks again.
        waiting_ = true;
        changed_.wait_for(lock, std::chrono::milliseconds(part / 1000));
        waiting_ = false;
      } else {
        lock.unlock();
        Timer::rest(part);
        lock.lock();
      }
      auto& mine = waits_[id % 4];
      if (mine.first != id) { mine = {id, 0}; ++counts_.paced; }
      const auto took = Timer::now() - now;
      mine.second += took;
      counts_.waited += took;
    }
  }

  void pace(uint64_t id, int64_t start, int64_t demand, bool timed_pair) {
    if (timed_pair && demand >= 8250) return;
    std::unique_lock<typename Timer::Mutex> lock(mutex_, std::try_to_lock);
    if (!lock || waiting_ || settled_ < 5 || id <= done_ || id - done_ > 2) return;
    const auto now = Timer::now();
    const auto elapsed = now - host_;
    if (elapsed < 0 || elapsed >= period_) return;
    // Preserve the high-water CPU demand estimate. Mutable predictions
    // can shorten the budget, never push it beyond this frame's deadline.
    const auto reserve = timed_pair ? std::max<int64_t>(4750, demand)
                                    : std::max<int64_t>(8050, demand + 1650);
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

  std::atomic<int64_t> returned_{0}, demand_{12500};
  std::atomic<uint64_t> last_id_{0}, skip_{0};
  typename Timer::Mutex mutex_;
  typename Timer::Condition changed_;
  uint64_t done_ = 0;
  int64_t gpu_ = 0, host_ = 0, period_ = 0;
  unsigned settled_ = 0;
  bool waiting_ = false;

  // The second mode. Frames whose GPU time it knows, the end of the newest one
  // on the CPU's clock, and what late frames have cost.
  static constexpr unsigned Look = 5;
  static constexpr int64_t Away = 20000; // More than the queue of two drawables hides.
  const bool fresh_, turns_;
  const int64_t reserve_;
  int64_t away_ = 0;
  int64_t work_[Look] = {}, offset_ = 0, end_ = 0, extra_ = 0, debt_ = 0;
  std::pair<uint64_t, int64_t> waits_[4] = {}; // Newest waits as {frame, length}.
  uint64_t resume_ = 0;
  bool heavy_ = false;
  unsigned known_ = 0, pause_ = 300;
  Counts counts_;
};

} // namespace dxmt
