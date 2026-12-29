// SPDX-License-Identifier: LGPL-2.1-or-later
// The second pacing mode of present_lead.hpp on a simulated CPU, GPU and display.
// Only time, OS scheduling and the length of the work are invented here.
//
// Without arguments: invented loads with limits on what pacing may cost.
// With files: "need gpu gate [time]" in microseconds per line, blank lines between runs.
// It then compares how much of the queue stays: none, 5 and 8 ms.
//   need  from the return of Present to the next Present
//   gpu   GPU time of the frame without gaps
//   gate  from the start of its GPU work to the return of the next drawable
//   time  when it was recorded, in seconds since midnight, to find a gap again
#include "../present_lead.hpp"
#ifdef NDEBUG
#error "Pacing tests require assertions"
#endif
#include <algorithm>
#include <cassert>
#include <cmath>
#include <cstdio>
#include <deque>
#include <functional>
#include <random>
#include <string>
#include <vector>

struct Clock {
  struct Event { int64_t at; std::function<void()> run; };
  static inline int64_t time;
  static inline std::deque<Event> events;
  static inline bool held, notified, waiting, rough;
  static inline unsigned steps;
  static inline std::mt19937 random;

  static double roll() { return std::uniform_real_distribution<>(0, 1)(random); }
  // Run everything due up to a time. A notice ends a wait 50 us later.
  static bool until(int64_t end) {
    while (!events.empty() && events.front().at <= end) {
      auto event = std::move(events.front());
      events.pop_front();
      time = std::max(time, event.at);
      notified = false;
      event.run();
      if (waiting && notified) { time += 50; return true; }
    }
    time = std::max(time, end);
    return false;
  }
  // Measured under Wine: a wait ends up to a quarter late, 2 ms at most.
  static int64_t late(int64_t wait) {
    const double part = roll() < .6 ? 1 : roll();
    return int64_t(std::min(wait * .25, 2000.) * part + 10 + 50 * roll()) + (rough && roll() < .02 ? 2500 : 0);
  }
  static int64_t now() { return time; }
  static void pad() { rest(1000); }
  static void rest(int64_t wait) {
    assert(!held && wait > 0 && ++steps <= 8);
    until(time + wait + late(wait));
  }
  struct Mutex {
    void lock() { assert(!held); held = true; }
    bool try_lock() { lock(); return true; }
    void unlock() { assert(held); held = false; }
  };
  struct Condition {
    void notify_one() { assert(!held); notified = true; }
    std::cv_status wait_for(std::unique_lock<Mutex>& lock, std::chrono::milliseconds limit) {
      assert(lock.owns_lock() && limit.count() > 0 && limit.count() <= 15 && ++steps <= 8);
      const auto wait = limit.count() * 1000;
      lock.unlock();
      waiting = true;
      const bool woken = until(time + wait + late(wait));
      waiting = false;
      lock.lock();
      return woken ? std::cv_status::no_timeout : std::cv_status::timeout;
    }
  };
};
using Lead = dxmt::FramePacing<Clock>;

struct Frame { int64_t need, gpu, gate; double time = 0; };
using Runs = std::vector<std::vector<Frame>>;
struct Result {
  std::vector<double> age, starts, shows, error;
  std::vector<double> idles, times; // One for each entry of shows.
  double idle = 0, total = 0;
  std::vector<std::vector<double>> ends; // When the GPU finished each frame, in ms.
  Lead::Counts counts;
  static double at(std::vector<double> v, double part) {
    if (v.empty()) return 0;
    std::sort(v.begin(), v.end());
    return v[std::min(v.size() - 1, size_t(part * v.size()))];
  }
  static std::vector<double> jumps(const std::vector<double>& v) {
    std::vector<double> out;
    for (size_t i = 1; i < v.size(); ++i) out.push_back(std::abs(v[i] - v[i - 1]));
    return out;
  }
  // The most time that any stretch of four seconds lost, in per cent.
  double worst(const Result& base) const {
    double most = 0;
    for (size_t r = 0; r < ends.size(); ++r) {
      const auto &a = base.ends[r], &b = ends[r];
      for (size_t i = 0, k = 0; i < a.size(); ++i) {
        while (k < a.size() && a[k] - a[i] < 4000) ++k;
        if (k == a.size()) break;
        most = std::max(most, 100 * ((b[k] - b[i]) / (a[k] - a[i]) - 1));
      }
    }
    return most;
  }
  // Gaps on the screen. One counts as made if the queue without pacing kept
  // the picture on time. If the GPU ran dry there too, the stall was longer than that queue.
  struct Gaps { unsigned over25 = 0, over33 = 0, made = 0, dry = 0; double most[2] = {}, when[2] = {}; }; // [1]: the queue ran dry too.
  Gaps gaps(const Result& base) const {
    assert(shows.size() == base.shows.size());
    Gaps out;
    for (size_t i = 0; i < shows.size(); ++i) {
      if (shows[i] <= 25) continue;
      ++out.over25;
      out.over33 += shows[i] > 33;
      const double added = shows[i] - base.shows[i];
      const bool dry = base.idles[i] > .5;
      if (base.shows[i] <= 25) ++(dry ? out.dry : out.made);
      if (added > out.most[dry]) { out.most[dry] = added; out.when[dry] = times[i]; }
    }
    return out;
  }
  void print_gaps(const char* name, const Result& base) const {
    const auto g = gaps(base), b = base.gaps(base);
    const auto clock = [&](int i) {
      char text[16];
      const unsigned s = unsigned(g.when[i]);
      std::snprintf(text, sizeof text, "%02u:%02u:%02u", s / 3600 % 100, s / 60 % 60, s % 60);
      return std::string(text);
    };
    std::printf("  %-10s age %5.1f %5.1f | gaps over 25 ms %u to %u, over 33 ms %u to %u | made %u, and %u where the queue ran dry too | "
                "most added %.1f ms at %s, and %.1f at %s | time %+.2f %%, worst 4 s %+.2f %% | paced %llu, late %llu, pauses %llu, stalls %llu\n",
                name, at_(.5), at_(.95), b.over25, g.over25, b.over33, g.over33, g.made, g.dry, g.most[0], clock(0).c_str(), g.most[1], clock(1).c_str(),
                100 * (total / base.total - 1), worst(base), (unsigned long long)counts.paced, (unsigned long long)counts.late,
                (unsigned long long)counts.pauses, (unsigned long long)counts.stalls);
  }
  double at_(double part) const { return at(age, part); }
  void print(const char* name, const Result& base) const {
    const auto s = jumps(starts), d = jumps(shows);
    std::printf("  %-8s age %5.1f %5.1f %5.1f | time %+.2f %%, worst 4 s %+.2f %%, GPU idle %.2f %% | start jump %4.1f %4.1f | shown jump %4.1f %4.1f | "
                "motion error %4.1f %4.1f | paced %llu, late %llu, pauses %llu\n", name, at(age, .5), at(age, .95), at(age, .99),
                100 * (total / base.total - 1), worst(base), 100 * idle / total, at(s, .5), at(s, .95), at(d, .5), at(d, .95), at(error, .5),
                at(error, .95), (unsigned long long)counts.paced, (unsigned long long)counts.late, (unsigned long long)counts.pauses);
  }
};

// Two drawables. Present returns once the GPU has come far enough in the frame
// before. Mode 0 adds nothing, 1 is DXMT_LAB_INPUT_PACING=1 and 2 is DXMT_LAB_FRESH_PACING=1.
static Result play(const Runs& runs, int mode, bool rough = false, int64_t reserve = 0) {
  constexpr int64_t Submit = 300, Call = 100, Display = 1300, Epoch = 5000000000;
  Result out;
  Clock::random.seed(1);
  Clock::rough = rough;
  for (const auto& run : runs) {
    Clock::time = 1000000;
    Clock::events.clear();
    auto lead = std::make_shared<Lead>(mode == 2, false, reserve);
    int64_t returned = Clock::time, end = returned, gate = returned, shown = 0, before = 0;
    uint64_t id = 0;
    out.ends.emplace_back();
    for (const auto& frame : run) {
      ++id;
      Clock::until(returned + frame.need);
      const auto sample = Lead::begin(lead, id);
      const auto first = std::max(end, Clock::time + Submit), idle = first - end, stop = first + frame.gpu;
      Clock::until(std::max(Clock::time, gate) + Call);
      Clock::events.push_back({stop + 100 + int64_t(100 * Clock::roll()), [=] { lead->complete(id, stop - Epoch, frame.gpu); }});
      Clock::steps = 0;
      if (mode) lead->finish(sample);
      assert(!Clock::held);
      out.ends.back().push_back(stop / 1e3);
      if (id > 10) {
        const auto show = stop + Display;
        out.age.push_back((show - returned) / 1e3);
        out.idle += idle / 1e3;
        out.total += (stop - end) / 1e3;
        if (shown) {
          out.starts.push_back((returned - before) / 1e3);
          out.shows.push_back((show - shown) / 1e3);
          out.idles.push_back(idle / 1e3);
          out.times.push_back(frame.time);
          out.error.push_back(std::abs(double(show - shown - returned + before)) / 1e3);
        }
        shown = show;
        before = returned;
      }
      returned = Clock::time;
      gate = first + frame.gate;
      end = stop;
    }
    const auto c = lead->counts();
    out.counts.paced += c.paced;
    out.counts.late += c.late;
    out.counts.pauses += c.pauses;
    out.counts.stalls += c.stalls;
  }
  return out;
}

// Four paced frames that each leave the GPU idle for 2 ms, then one frame with seconds of GPU work, as a long load can have.
// Returns how many more such late frames it takes until the guard stops the waits. Old losses must not turn into credit.
static int guard_after(int64_t load) {
  Clock::time = 1000000;
  Clock::events.clear();
  Clock::rough = false;
  auto lead = std::make_shared<Lead>(true);
  int64_t gpu = Clock::time;
  for (uint64_t id = 1; id < 400; ++id) {
    Clock::until(Clock::time + 6500);
    if (id > 2) {
      const auto step = Clock::time - gpu;
      lead->complete(id - 2, Clock::time, id > 100 ? step - 2000 : step);
      if (lead->counts().pauses) return int(id) - 105;
    }
    gpu = Clock::time;
    const auto sample = Lead::begin(lead, id);
    Clock::until(Clock::time + 9000 + (id == 104 ? load : 0)); // Waiting for a drawable, not CPU time.
    Clock::steps = 0;
    lead->finish(sample);
  }
  return 400;
}

static Runs load(const char* path) {
  Runs runs(1);
  std::FILE* file = std::fopen(path, "r");
  if (!file) { std::perror(path); std::exit(2); }
  char line[128];
  while (std::fgets(line, sizeof line, file)) {
    long long need, gpu, gate;
    double time = 0;
    if (std::sscanf(line, "%lld %lld %lld %lf", &need, &gpu, &gate, &time) >= 3) runs.back().push_back({need, gpu, gate, time});
    else if (!runs.back().empty()) runs.emplace_back();
  }
  std::fclose(file);
  return runs;
}

int main(int argc, char** argv) {
  if (argc > 1) {
    for (int i = 1; i < argc; ++i) {
      const auto runs = load(argv[i]);
      const auto none = play(runs, 0);
      std::printf("%s: %zu frames\n", argv[i], none.age.size());
      none.print("none", none);
      play(runs, 1).print("mode 1", none);
      for (const int reserve : {0, 5, 8}) {
        const auto name = "keep " + std::to_string(reserve);
        const auto fresh = play(runs, 2, false, reserve * 1000), rough = play(runs, 2, true, reserve * 1000);
        fresh.print(name.c_str(), none);
        fresh.print_gaps(name.c_str(), none);
        rough.print_gaps((name + ", rough").c_str(), none);
      }
    }
    return 0;
  }
  std::mt19937 random(5);
  const auto normal = [&](double mean, double spread) { return std::normal_distribution<>(mean, spread)(random); };
  const auto ordinary = [&](int) { return normal(6.5, .4); };
  struct Case {
    const char* name;
    std::function<double(int)> gpu, need;
    double time, idle_rough; // The most pacing may add, in per cent of the time.
    double age;              // The least it must save in the median, in ms.
    double gate = .6;        // Where in the frame before the drawable comes back.
  };
  const Case cases[] = {
      {"14 ms", [&](int) { return normal(14, .3); }, ordinary, .05, .4, 8},
      {"14 ms, early drawable", [&](int) { return normal(14, .3); }, ordinary, .05, .4, 16, 0},
      {"14 ms, late drawable", [&](int) { return normal(14, .3); }, ordinary, .05, .4, 2, .95},
      {"9 to 20 to 9 in 40 frames", [](int i) { return 9 + 11 * std::abs((i % 40) / 20. - 1); }, ordinary, .2, .4, 6},
      {"10 or 20 at random", [&](int) { return random() % 2 ? 10. : 20.; }, ordinary, .3, .3, 0},
      {"10, 20, 10, 20", [](int i) { return i % 2 ? 20. : 10.; }, ordinary, .01, .01, 0},
      {"8 frames of 10, 8 of 20", [](int i) { return i / 8 % 2 ? 20. : 10.; }, ordinary, .3, .4, 0},
      {"40 frames of 10, 40 of 20", [](int i) { return i / 40 % 2 ? 20. : 10.; }, ordinary, .3, .4, 0},
      {"14 with a spread of 2", [&](int) { return normal(14, 2); }, ordinary, .4, .5, 1},
      {"14, CPU 25 ms every 60 frames", [](int) { return 14.; }, [&](int i) { return i % 60 ? ordinary(i) : 25; }, .3, .4, 0},
      {"14, CPU 25 ms every 600 frames", [](int) { return 14.; }, [&](int i) { return i % 600 ? ordinary(i) : 25; }, .2, .5, 3},
      {"14, CPU 6 to 12", [&](int) { return normal(14, .5); }, [&](int) { return 6 + 6. * (random() % 1000) / 1000; }, .1, .4, 3},
      {"GPU 9, CPU 8.5", [&](int) { return normal(9, .4); }, [&](int) { return normal(8.5, .4); }, .1, .3, 0},
      {"GPU 7, CPU 10", [&](int) { return normal(7, .3); }, [&](int) { return normal(10, .5); }, .01, .01, 0},
      {"20, then 8 for good", [](int i) { return i < 3000 ? 20. : 8.; }, ordinary, .1, .4, 0},
  };
  bool good = true;
  assert(Lead::reserve("") == 5000 && Lead::reserve("0") == 0 && Lead::reserve("20") == 20000);
  for (const char* wrong : {"21", "-1", "5 ", "5.5", "x", "99999999999999999999"}) assert(Lead::reserve(wrong) == 5000);
  for (const int64_t reserve : {0, 5000, 8000}) {
    // One long CPU frame, as long as the reserve covers, must not reach the screen.
    // Then forty stalls in a row, as in a load. Only the first may cost anything.
    Runs single(1), load(1);
    for (int i = 0; i < 6000; ++i) {
      single[0].push_back({i % 500 == 499 ? 6500 + reserve : 6500, 14000, 8400});
      load[0].push_back({i >= 3000 && i < 3160 && i % 4 == 0 ? 18000 : 6500, 14000, 8400});
    }
    const auto off = play(single, 0), on = play(single, 2, false, reserve), quiet = play(load, 0), loud = play(load, 2, false, reserve);
    const double lost = on.total - off.total, first = loud.total - quiet.total;
    std::printf("keep %d ms: age %.1f to %.1f ms, 12 long frames cost %.1f ms, 40 stalls cost %.1f ms\n", int(reserve / 1000), off.at_(.5), on.at_(.5), lost, first);
    if (lost > 6 || on.gaps(off).made || first > 13 || on.at_(.5) + 1 > off.at_(.5)) {
      std::printf("  FAIL\n");
      good = false;
    }
  }
  for (const auto& c : cases) {
    Runs runs(1);
    for (int i = 0; i < 6000; ++i) {
      const double gpu = std::max(3., c.gpu(i)), need = std::max(1., c.need(i));
      runs[0].push_back({int64_t(need * 1000), int64_t(gpu * 1000), int64_t(gpu * 1000 * c.gate)});
    }
    const auto none = play(runs, 0), old = play(runs, 1), fresh = play(runs, 2), rough = play(runs, 2, true);
    std::printf("%s\n", c.name);
    none.print("none", none);
    old.print("mode 1", none);
    fresh.print("mode 2", none);
    rough.print("2, rough", none);
    const auto cost = [&](const Result& r) { return 100 * (r.total / none.total - 1); };
    const double burst = std::max(fresh.worst(none), rough.worst(none));
    const double saved = Result::at(none.age, .5) - Result::at(fresh.age, .5);
    if (cost(fresh) > c.time || cost(rough) > c.idle_rough || saved < c.age || burst > .6) {
      std::printf("  FAIL: cost %.2f of %.2f %%, rough %.2f of %.2f %%, worst 4 s %.2f of 0.60 %%, saved %.1f of %.1f ms\n",
                  cost(fresh), c.time, cost(rough), c.idle_rough, burst, saved, c.age);
      good = false;
    }
  }
  {
    // Standing still near 90 FPS. The queue is short there. Pacing must stay out completely.
    Runs steady(1);
    for (int i = 0; i < 6000; ++i) steady[0].push_back({int64_t(1000 * normal(7, .4)), int64_t(1000 * normal(11.1, .2)), 6700});
    const auto off = play(steady, 0);
    const auto uneven = [](const std::vector<double>& v) { return Result::at(Result::jumps(v), .95); };
    for (const int reserve : {0, 5, 8}) {
      const auto on = play(steady, 2, true, reserve * 1000);
      std::printf("90 FPS, keep %d ms: age %.1f to %.1f ms, p95 %.1f to %.1f, time %+.3f %%, uneven starts p95 %.2f to %.2f, pictures %.2f to %.2f, paced %llu of 6000\n", reserve, off.at_(.5), on.at_(.5), off.at_(.95), on.at_(.95),
                  100 * (on.total / off.total - 1), uneven(off.starts), uneven(on.starts), uneven(off.shows), uneven(on.shows), (unsigned long long)on.counts.paced);
      if (on.counts.paced || on.total != off.total || on.starts != off.starts || on.shows != off.shows) {
        std::printf("  FAIL\n");
        good = false;
      }
    }
  }
  // One CPU stall after 600 quiet frames. The rule may add no more than the 15 ms of its longest wait, and the late timer.
  std::printf("GPU ms | age off, on | most that one stall of 8 to 80 ms adds, and that stall\n");
  for (const int gpu : {14, 17, 20, 25, 30}) {
    double most = 0, before = 0, after = 0;
    int worst = 0;
    for (int stall = 8; stall <= 80; ++stall) {
      Runs runs(1);
      for (int i = 0; i < 1300; ++i) runs[0].push_back({i % 600 == 599 ? stall * 1000 : 6500, gpu * 1000, gpu * 600});
      const auto off = play(runs, 0), on = play(runs, 2, false, 5000);
      for (size_t i = 0; i < on.shows.size(); ++i)
        if (on.shows[i] - off.shows[i] > most) { most = on.shows[i] - off.shows[i]; worst = stall; }
      before = off.at_(.5), after = on.at_(.5);
    }
    std::printf("  %d | %.1f, %.1f | %.1f ms, %d ms\n", gpu, before, after, most, worst);
    if (most > 17.5) { std::printf("  FAIL\n"); good = false; }
  }
  for (const int64_t load : {8000000, 30000000}) {
    const int frames = guard_after(load);
    std::printf("%lld s of GPU work: the guard stops the waits %d frames later\n", (long long)load / 1000000, frames);
    if (frames > 35) { std::printf("  FAIL\n"); good = false; }
  }
  if (!good) return 1;
  std::printf("PASS %zu loads\n", std::size(cases));
}
