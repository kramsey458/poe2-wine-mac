// SPDX-License-Identifier: LGPL-2.1-or-later
// Include the release code, replacing only time and OS scheduling.
#include "../present_lead.hpp"
#ifdef NDEBUG
#error "Pacing tests require assertions"
#endif
#include <cassert>
#include <cstdio>
#include <functional>
#include <type_traits>

struct FakeTimer {
  static inline int64_t time;
  static inline unsigned waits, limit, first, pads, notices;
  static inline bool busy, held;
  static inline std::function<void()> wake;
  static int64_t now() { return time; }
  static void pad() {
    assert(!held && ++pads == 1);
    time += 1250;
  }
  static void rest(int64_t) { assert(!"Only the second mode rests"); }
  struct Mutex {
    void lock() { assert(!held); held = true; }
    bool try_lock() { if (busy) return false; lock(); return true; }
    void unlock() { assert(held); held = false; }
  };
  struct Condition {
    void notify_one() { assert(!held); ++notices; }
    std::cv_status wait_for(std::unique_lock<Mutex>& lock, std::chrono::milliseconds timeout) {
      assert(lock.owns_lock() && ++waits <= 2);
      limit = unsigned(timeout.count());
      if (waits == 1) first = limit;
      assert(limit > 0 && limit <= 7);
      lock.unlock();
      if (wake) wake();
      else time += limit * 1000;
      lock.lock();
      return wake ? std::cv_status::no_timeout : std::cv_status::timeout;
    }
  };
};

using Lead = dxmt::FramePacing<FakeTimer>;
struct Test : FakeTimer {
  static constexpr int64_t host = 900000, gpu = 7000000;
  std::shared_ptr<Lead> lead = std::make_shared<Lead>();
  unsigned id = 350;

  Test(int step = 10000, int cpu = 5000, unsigned skipped = 0) {
    waits = notices = pads = first = limit = 0;
    busy = held = false;
    wake = {};
    // Warm the CPU estimator and the completion estimator independently.
    for (unsigned n = 70; n > 0; --n) {
      time = host - step * int(n);
      lead->finish({lead, id - n - 1 - skipped, time, time - cpu});
    }
    for (unsigned n = 5; n > 0; --n) complete(id - 2 - n, -step * int(n));
    time = host;
    lead->finish({lead, id - 1 - skipped, time, time - cpu});
    complete(id - 2, 0);
  }

  void complete(unsigned ticket, int64_t offset, bool valid = true) {
    time = host + offset;
    lead->complete(ticket, valid ? gpu + offset : 0);
  }

  void present(int elapsed = 5000, bool timed_pair = false) {
    time = host + elapsed;
    const auto sample = Lead::begin(lead, id);
    assert(!sample.direct_requested && !sample.direct_used);
    lead->finish(sample, timed_pair);
    assert(timed_pair || (waits <= 1 && limit <= 5));
    assert(!held && time >= host + elapsed);
  }
};

int main() {
  {
    Test t;
    t.wake = [&] { t.complete(t.id - 1, 10000); };
    t.present(5500);
    assert(t.waits == 1 && t.notices == 1 && t.pads == 1);
    assert(t.time - Test::host == 11250);
  }
  {
    Test t(9400);
    t.present();
    assert(t.waits == 1 && t.limit == 4 && !t.pads);
    t.complete(t.id - 1, 9400);
    ++t.id;
    t.waits = 0;
    t.present(14400);
    assert(t.waits == 1); // A deliberate cutoff must not trigger cooldown.
  }
  {
    Test t(11000);
    t.present(6700);
    assert(t.waits == 1 && t.limit == 5 && !t.pads);
    t.complete(t.id - 1, 12000);
    ++t.id;
    t.waits = 0;
    t.present(17000);
    assert(!t.waits); // A real stall must trigger cooldown.
  }
  {
    Test t(10000, 5000, 1);
    t.present();
    assert(!t.waits && !t.pads);
  }
  {
    Test t;
    t.busy = true;
    t.present();
    assert(!t.waits && !t.pads);
  }
  {
    Test t;
    t.wake = [&] { t.time += 100; };
    t.present();
    assert(t.waits == 1 && !t.pads && t.time == Test::host + 5100);
  }
  {
    Test t;
    t.wake = [&] { t.complete(t.id - 1, 10000, false); };
    t.present(5500);
    assert(t.waits == 1 && !t.pads);
  }
  {
    Test t;
    t.wake = [&] { t.complete(t.id - 1, 10000); t.complete(t.id, 10500); };
    t.present(5500);
    assert(t.waits == 1 && !t.pads);
  }
  {
    Test t(10000, 12000);
    t.present();
    assert(!t.waits && !t.pads);
  }
  {
    Test t;
    t.present(12700);
    assert(!t.waits && !t.pads);
  }
  {
    Test t;
    auto entry = Lead::begin(t.lead, t.id);
    std::weak_ptr<Lead> observer = t.lead;
    t.lead.reset();
    entry.source->complete(t.id, 0);
    entry = {};
    assert(observer.expired());
  }
  {
    Test t(11000);
    t.present(5000, false);
    assert(t.waits == 1 && t.limit == 5 && !t.pads);
  }
  {
    Test t(11000);
    t.present(5000, true);
    assert(t.waits == 1 && t.limit == 7 && !t.pads);
    t.complete(t.id - 1, 12000);
    ++t.id;
    t.waits = 0;
    t.present(17000, true);
    assert(!t.waits && !t.pads); // Overdue first timeout cools down.
  }
  for (int extra : {0, 1}) {
    Test t(11000);
    t.wake = [&] {
      if (t.waits == 1) t.complete(t.id - 1, 11790 + extra);
      else t.complete(t.id, 11800);
    };
    t.present(5000, true);
    // Original 13,000 deadline leaves 1,210 or 1,209 us, even after a new completion.
    assert(t.first == 7 && t.waits == 2u - extra && t.notices == t.waits && !t.pads);
    assert(t.limit == (extra ? 7u : 1u));
  }
  for (int extra : {0, 1}) {
    Test t(11000);
    t.wake = [&] {
      if (t.waits == 1) t.complete(t.id - 1, 11000);
      else t.time = Test::host + 13250 + extra;
    };
    t.present(5000, true);
    assert(t.waits == 2 && t.limit == 1 && !t.pads);
    t.complete(t.id++, 21100);
    t.wake = {};
    t.waits = 0;
    t.present(21101, true);
    assert(t.waits == 1u - extra && !t.pads); // Only >250 us late triggers cooldown.
  }
  {
    Test t(11000);
    t.wake = [&] { t.time += 100; };
    t.present(5000, true);
    assert(t.waits == 1 && !t.pads && t.time == Test::host + 5100);
  }
  {
    Test t(11000);
    t.wake = [&] { t.complete(t.id - 1, 11000, false); };
    t.present(5000, true);
    assert(t.waits == 1 && !t.pads);
  }
  for (int extra : {0, 1}) {
    Test t(11000);
    t.present(8249 + extra, true);
    assert(t.waits == 1u - extra && !t.pads); // Preserve CPU headroom.
  }
  std::puts("PASS 21 pacing cases");
}
