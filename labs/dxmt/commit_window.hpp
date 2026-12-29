// SPDX-License-Identifier: LGPL-2.1-or-later
#pragma once

#include <algorithm>
#include <cstdint>
#include <string_view>
#include <utility>

namespace dxmt {

// Now and then the GPU stands still in the middle of a frame while the driver gets
// more memory for its geometry. In recordings of the game, most of these frames had
// reached Metal while the GPU ran only the last small job in front of them: the
// present of the frame before, or a copy of their own.
//
// Hold keeps such a commit back until the queue has nothing left in front of it.
// Aim is a test of that. It puts commits into the moment for a while, once without
// and once with the rule of hold behind it. It costs time and is not for playing.
//
// One instance per command queue. The queue's submission lock covers every call.
// All times are in microseconds.
template<class Timer>
class CommitWindow {
public:
  enum Mode { Off, Hold, Aim };
  enum Block { Usual, Bare, Held }; // What aim does: nothing, only aim, or aim and then hold.

  static constexpr int64_t Limit = 700;     // No commit is held for longer. A copy of the frame's own can take half of it.
  static constexpr int64_t Reach = 15000;   // Aim waits no longer for its moment.
  static constexpr int64_t Slow = 50000;    // Behind a frame this long, nothing is held.
  static constexpr unsigned Heavy = 256;    // Draws. Loading screens of the game have fewer.
  // Presents in the blocks of aim. The driver gives memory back that it has not
  // used for about 10 s, so below 100 FPS each block that is not usual starts with little.
  // Bare needs few frames. Held is long, because it has to show that something does not happen.
  static constexpr unsigned Rest = 1200, Long = 1200, Short = 200, Cycle = 4 * Rest + 2 * (Long + Short);
  static constexpr int64_t Critical = 200;  // us behind the signal. In the game, the present ends right behind that.

  static Mode mode(std::string_view text) { return text == "hold" ? Hold : text == "aim" ? Aim : Off; }

  struct Counts {
    uint64_t frames = 0;   // With a heavy command buffer
    uint64_t unfit = 0;    // No known end, or a slow or light frame in front
    uint64_t done = 0;     // Nothing was left in front of it
    uint64_t early = 0;    // The passes of the frame in front were not done
    uint64_t slipped = 0;  // Of these, their end was seen right behind the commit
    uint64_t held = 0, over = 0, over500 = 0; // Held at all, until the limit, and for over 500 us
    int64_t sum = 0, longest = 0;
    uint64_t aimed = 0, missed = 0; // Kept for the moment that aim chose, and those that waited for it in vain
  };

  explicit CommitWindow(Mode mode = Off) : mode_(mode) {}
  explicit operator bool() const { return mode_ != Off; }
  Mode mode() const { return mode_; }
  uint64_t presents() const { return presents_; }
  // Where aim is. Bare, Held, Held, Bare, each behind a usual block: neither is always first.
  struct Place {
    Block block;
    unsigned frame; // In its block
    unsigned pair;  // One of each kind
  };
  static constexpr Place place(uint64_t presents) {
    unsigned n = presents % Cycle, part = 0;
    for (;; ++part) {
      const bool bare = part == 0 || part == 3;
      const unsigned size = bare ? Short : Long, pair = unsigned(presents / Cycle * 2 + part / 2);
      if (n < Rest) return {Usual, n, pair};
      n -= Rest;
      if (n < size) return {bare ? Bare : Held, n, pair};
      n -= size;
    }
  }
  // The first frame of a block that comes at the critical moment. It differs from
  // pair to pair, so that a place in the block cannot pass for the moment.
  static constexpr unsigned first(unsigned pair) {
    constexpr unsigned at[] = {11, 3, 19, 7, 26, 15};
    return at[pair % 6];
  }
  // How long behind the signal aim commits a frame, in us. At first only at moments well before the end.
  static constexpr int64_t delay(Place at) {
    constexpr int64_t calm[] = {100, 0, 50}, then[] = {Critical, 50, 250, 100, 0, 150};
    const unsigned k = first(at.pair);
    return at.frame < k ? calm[at.frame % 3] : then[(at.frame - k) % 6];
  }
  // The latest present was the last one of a block.
  bool turned() const { return !place(presents_).frame; }

  const Counts& counts() const { return counts_; }
  Counts take() { return std::exchange(counts_, {}); }

  // The queue will signal an event that the CPU can read. If no command list
  // follows before the present, it marks the end of the frame's work.
  void signal() { marked_ = true; }

  void present() {
    const auto now = Timer::now();
    fit_ = marked_ && heavy_ && shown_ && now - shown_ <= Slow;
    shown_ = now;
    marked_ = heavy_ = false;
    ++presents_;
  }

  // Right before the commit of a command buffer. lists: it holds command lists, with this many draws.
  // passed: the signal in front of the latest present has arrived. shown: that present is done.
  // clear: so is everything else in front on this queue. None may block. Returns the time it took.
  template<class Passed, class Shown, class Clear>
  int64_t commit(bool lists, unsigned draws, Passed&& passed, Shown&& shown, Clear&& clear) {
    if (lists) marked_ = false;
    if (draws < Heavy || heavy_) return 0; // Once per frame.
    heavy_ = true;
    ++counts_.frames;
    const auto start = Timer::now();
    if (!fit_ || start - shown_ > Slow) {
      ++counts_.unfit;
      return 0;
    }
    if (clear()) {
      ++counts_.done;
      return 0;
    }
    if (mode_ == Aim) {
      const auto turn = place(presents_);
      if (turn.block == Usual) return 0;
      if (!shown()) {
        const auto until = delay(turn);
        int64_t seen = 0;
        ++counts_.aimed;
        counts_.missed += !wait(start, Reach, [&] {
          if (!seen && passed()) seen = Timer::now();
          return (seen && Timer::now() - seen >= until) || shown();
        });
      }
      if (turn.block == Bare || clear()) return Timer::now() - start;
    }
    if (!passed()) {
      ++counts_.early;
      early_ = true;
      return Timer::now() - start;
    }
    const auto from = Timer::now();
    counts_.over += !wait(from, Limit, clear);
    const auto now = Timer::now(), took = now - from;
    ++counts_.held;
    counts_.sum += took;
    counts_.longest = std::max(counts_.longest, took);
    counts_.over500 += took > 500;
    return now - start;
  }

  // Right behind the commit. It counts those that were a moment too early to be
  // held. A hole in the GPU's work there says nothing against the rule.
  template<class Passed>
  void committed(Passed&& passed) {
    if (std::exchange(early_, false) && passed()) ++counts_.slipped;
  }

private:
  // The clock ends this, whatever the GPU does, and then it returns false. A thread that
  // macOS takes off its core in here comes back later than that, as it would anywhere else.
  template<class Ready>
  static bool wait(int64_t start, int64_t limit, Ready&& ready) {
    while (!ready()) {
      if (Timer::now() - start >= limit) return false;
      Timer::pause();
    }
    return true;
  }

  const Mode mode_;
  uint64_t presents_ = 0;
  int64_t shown_ = 0;    // The latest present
  bool marked_ = false;  // A signal, and no command list since
  bool heavy_ = false;   // This frame has had its heavy command buffer
  bool early_ = false;   // The latest commit came before the end of those passes
  bool fit_ = false;     // The frame in front was heavy, quick and has a known end
  Counts counts_;
};

} // namespace dxmt
