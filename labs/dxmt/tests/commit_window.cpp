// SPDX-License-Identifier: LGPL-2.1-or-later
// The rule of commit_window.hpp on a simulated clock and GPU. Only time is invented here.
#include "../commit_window.hpp"
#ifdef NDEBUG
#error "Commit tests require assertions"
#endif
#include <algorithm>
#include <cassert>
#include <cstdio>

struct Clock {
  static inline int64_t time = 1000000, step = 5;
  static int64_t now() { return time; }
  static void pause() { time += step; }
};
using Window = dxmt::CommitWindow<Clock>;

// When the CPU sees the end of the passes and of the present, if ever. The frame behind
// them can have work of its own in front of its passes, such as a copy.
struct Queue {
  Window window;
  int64_t passed = 0, done = 0, submit = 0; // submit: the commit call itself
  int64_t own = 0; // The end of that work, if it is behind the present
  unsigned asked = 0;
  explicit Queue(Window::Mode mode) : window(mode) {}

  int64_t commit(unsigned draws = 2300, bool lists = true) {
    const auto took = window.commit(lists, draws, [&] { ++asked; return Clock::time >= passed; }, [&] { return Clock::time >= done; },
                                    [&] { return Clock::time >= std::max(done, own); });
    Clock::time += submit;
    window.committed([&] { return Clock::time >= passed; });
    return took;
  }
  // The rest of a frame: its signal and its present, which end this much later.
  void finish(int64_t to_passed = 9000, int64_t to_done = 9250, bool signal = true) {
    if (signal) window.signal();
    window.present();
    passed = Clock::time + to_passed;
    done = Clock::time + to_done;
  }
};

static Queue after_one(Window::Mode mode = Window::Hold, int64_t gap = 10000) {
  Queue q(mode);
  assert(!q.commit()); // The first frame has nothing in front of it.
  q.finish();
  Clock::time += gap;
  q.commit();
  q.finish();
  return q;
}

int main() {
  assert(Window::mode("hold") == Window::Hold && Window::mode("aim") == Window::Aim);
  for (auto text : {"", "0", "1", "abba", "Hold", "hold "}) assert(!Window(Window::mode(text)));

  // It holds from the signal to the end, and nowhere else.
  for (int64_t at = -400; at <= 200; ++at) {
    auto q = after_one();
    const auto before = q.window.counts();
    Clock::time = q.done + at;
    q.submit = 40;
    const auto took = q.commit();
    Clock::time -= q.submit;
    const auto& c = q.window.counts();
    if (at < -250 || at >= 0) {
      assert(!took && c.held == before.held);
      assert(at < 0 ? c.early == before.early + 1 : c.done == before.done + 1);
      assert(c.slipped == before.slipped + (at >= -290 && at < 0));
    } else {
      assert(Clock::time >= q.done && took >= -at && took < -at + Clock::step);
      assert(c.slipped == before.slipped && c.held == before.held + 1 && c.sum == before.sum + took && !c.over);
    }
  }

  // Its own work in front of the passes counts as well, also behind the end of the frame in front.
  for (int64_t at = -400; at <= 400; ++at) {
    auto q = after_one();
    const auto before = q.window.counts();
    q.own = q.done + 200;
    Clock::time = q.done + at;
    const auto took = q.commit();
    const auto& c = q.window.counts();
    if (at >= 200) assert(!took && c.done == before.done + 1);
    else if (at < -250) assert(!took && c.early == before.early + 1);
    else assert(Clock::time >= q.own && took >= 200 - at && took < 200 - at + Clock::step && c.held == before.held + 1 && !c.over);
  }

  // The clock ends every wait, also if the present never ends, and once is enough.
  {
    auto q = after_one();
    Clock::time = q.passed;
    q.done = INT64_MAX;
    const auto took = q.commit();
    assert(took >= Window::Limit && took < Window::Limit + Clock::step);
    assert(!q.commit() && q.window.counts().held == 1 && q.window.counts().over == 1 && q.window.counts().over500 == 1);
    assert(q.window.counts().longest == took);
  }

  // Everything that must not wait. The signal is not even read.
  auto never = [](auto change) {
    auto q = after_one();
    change(q);
    const auto unfit = q.window.counts().unfit;
    q.asked = 0;
    Clock::time = q.passed;
    q.done = INT64_MAX;
    assert(!q.commit() && !q.asked && q.window.counts().unfit == unfit + 1);
  };
  never([](Queue& q) { q.commit(); q.finish(9000, 9250, false); });                      // No signal
  never([](Queue& q) { q.window.signal(); q.commit(); q.finish(9000, 9250, false); });   // A signal, then more passes
  never([](Queue& q) { q.commit(); q.window.signal(); q.commit(0); q.finish(9000, 9250, false); });  // The same with a list that draws nothing
  never([](Queue& q) { q.commit(100); q.finish(); });                                   // A light frame, such as a loading screen
  never([](Queue& q) { q.finish(); });
  never([](Queue& q) { Clock::time += 50001; q.commit(); q.finish(); });                 // A long frame in front
  never([](Queue& q) { q.passed += 60000; });                                            // This one is long itself
  {
    auto q = after_one(); // The buffers of the signal and of the present itself hold no lists.
    q.commit();
    q.window.signal();
    q.commit(0, false);
    q.finish(9000, 9250, false);
    Clock::time = q.passed;
    assert(q.commit() >= 250 && !q.window.counts().over);
  }
  {
    auto q = after_one(); // Light command buffers pass at any time, also in the window.
    Clock::time = q.passed;
    q.done = INT64_MAX;
    for (unsigned draws : {0, 100, 255}) assert(!q.commit(draws));
    assert(!q.asked && q.commit(256) >= Window::Limit);
  }

  // aim: as usual, then at chosen moments, once without and once with the rule of hold. A present decides, never the middle of a frame.
  {
    Queue q(Window::Aim);
    const unsigned all = 3 * Window::Cycle, pairs = 6; // Until it repeats itself.
    unsigned frames[3] = {}, critical[3] = {}, firsts[Window::Short] = {}, blocks[pairs][3] = {}, turns = 0, usual = 0;
    for (unsigned n = 0; n < all; ++n) {
      const auto [block, at, pair] = Window::place(n);
      assert(q.window.presents() == n && pair < pairs);
      if (!at) assert(block == Window::Usual || usual == Window::Rest); // Always a whole usual block in front.
      usual = block == Window::Usual ? at + 1 : 0;
      blocks[pair][block] += !at;
      const auto start = Clock::time;
      const auto took = q.commit();
      ++frames[block];
      if (n > 1 && block == Window::Usual) assert(!took && Clock::time == start);
      if (n > 1 && block != Window::Usual) {
        const auto delay = Window::delay({block, at, pair}), late = Clock::time - q.passed;
        const unsigned first = Window::first(pair);
        assert(took == Clock::time - start && delay >= 0 && delay <= 250 && delay % 50 == 0);
        assert(at < first ? delay <= 100 : at > first || delay == Window::Critical);
        if (block == Window::Bare) assert(late >= delay && late < delay + 2 * Clock::step);
        else assert(Clock::time >= std::max(q.done, q.own) && Clock::time < std::max(q.done, q.own) + 2 * Clock::step);
        critical[block] += delay == Window::Critical;
        if (at == first) ++firsts[at];
      }
      q.finish(1000, 1290);
      q.own = n % 7 ? 0 : q.done + 100;
      Clock::time += 100;
      turns += q.window.turned();
    }
    assert(turns == 24 && frames[Window::Usual] == 12 * Window::Rest);
    assert(frames[Window::Bare] == 6 * Window::Short && frames[Window::Held] == 6 * Window::Long);
    assert(critical[Window::Bare] >= 6 * 29 && critical[Window::Held] >= 6 * 195);
    for (auto& of : blocks) assert(of[Window::Usual] == 2 && of[Window::Bare] == 1 && of[Window::Held] == 1);
    // Each pair has a place of its own for its first critical frame.
    assert(std::count(firsts, firsts + Window::Short, 2u) == 6 && std::count(firsts, firsts + Window::Short, 0u) == Window::Short - 6);
    const auto c = q.window.take();
    assert(c.frames == all && c.aimed == 6 * (Window::Short + Window::Long) && !c.missed && c.held == 6 * Window::Long && !c.over && !q.window.counts().frames);

    // Not even the test waits forever, and then hold has its own limit.
    while (Window::place(q.window.presents()).block != Window::Held) q.commit(), q.finish(1000, 1290);
    q.passed = q.done = INT64_MAX;
    const auto took = q.commit();
    assert(took >= Window::Reach && took < Window::Reach + Clock::step && q.window.counts().missed == 1 && q.window.counts().early);
  }
  std::puts("PASS commit window");
}
