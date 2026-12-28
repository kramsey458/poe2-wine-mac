// Deterministic test of present_even.h. A small model of the display stands in for macOS:
// it shows a picture at once, or on a 120 Hz grid 1.45 to 2.45 refreshes later, and
// changes between the two during a ramp, as recorded in the game. No GPU, window or Wine.
#include "present_even.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>

enum { FRAMES = 6000 };
static const double DIRECT = 1400, FLUSH = 1800, PIPE = 1.45;
struct result { uint32_t frames, quick, slow, ruled, late, tail, episodes; double sd, age, worst, hold; };

static uint32_t seed;
static double unit(void) { seed = seed * 1664525u + 1013904223u; return (seed >> 8) / 16777216.; }

// From the start of a ramp to 0.5 s after its end.
static bool ramps_near(bool ramps, double t) {
  const double phase = fmod(t - 1e6, 6e6);
  return ramps && phase > 3e6 && phase < 5.5e6;
}

// One ramp of 2 s in every 6 s when ramps is set. Inside it the grid lasts 40 to 160 ms, direct display 15 to 45 ms.
static struct result display(const char *rules, bool ramps, uint32_t start) {
  static double request[FRAMES + 1], end[FRAMES + 1], target[FRAMES + 1], shown[FRAMES + 1];
  static char rule[FRAMES + 1];
  struct even e;
  struct result r = {0};
  const bool used = rules != NULL;
  assert(even_init(&e, used ? rules : "o"));
  seed = start;
  end[0] = 1e6;
  for (int i = 1; i <= FRAMES; ++i) {
    end[i] = end[i - 1] + 10400 + 1400 * (unit() + unit() + unit() - 1.5);
    request[i] = end[i] - 13600;
    shown[i] = target[i] = rule[i] = 0;
  }
  bool grid = false, inside = false;
  double change = 0, last = 0;
  int ask = 1, done = 1, next = 1;
  uint64_t slot = (uint64_t)(1e6 / EVEN_GRID);
  for (double now = 1e6; next <= FRAMES && now < end[FRAMES] + 1e6; now += 50) {
    const double phase = fmod(now - 1e6, 6e6);
    const bool ramp = ramps && phase > 3e6 && phase < 5e6;
    if (ramp != inside) { inside = ramp; grid = ramp; change = now + 60000; }
    if (ramp && now >= change) { grid = !grid; change = now + (grid ? 40000 + 120000 * unit() : 15000 + 30000 * unit()); }
    for (; ask <= FRAMES && request[ask] <= now; ++ask) rule[ask] = used ? even_rule(&e, (uint64_t)ask, request[ask]) : 0;
    for (; done <= FRAMES && end[done] <= now; ++done)
      if (rule[done] && rule[done] != 'o' && rule[done] != 'm') {
        target[done] = even_target(&e, rule[done], (uint64_t)done, end[done]);
        r.hold = fmax(r.hold, target[done] - end[done]);
        assert(target[done] >= target[done - 1] && target[done] >= end[done]);
        r.tail += rule[done] == '-';
      } else if (rule[done] == 0) {
        for (int i = done - 1; i > 0 && i > done - 8; --i) assert(target[i] <= end[done]); // An ordinary picture never overtakes a held one.
      }
    const bool refresh = (uint64_t)(now / EVEN_GRID) != slot;
    slot = (uint64_t)(now / EVEN_GRID);
    if (next >= done) continue;
    double free = target[next];
    if (rule[next] == 'm') free = last + EVEN_SPACE;
    double at = 0;
    if (grid) {
      const double line = slot * EVEN_GRID;
      if (refresh && end[next] <= line - PIPE * EVEN_GRID && free <= line) at = line;
    } else if (now >= end[next] + DIRECT && now >= last + FLUSH && now >= free) at = now;
    if (at <= 0) continue;
    shown[next] = at;
    if (rule[next]) ++r.ruled;
    if (rule[next] && !ramps_near(ramps, request[next])) ++r.late;
    if (even_seen(&e, (uint64_t)next, request[next], end[next], at)) assert(!e.open);
    last = at;
    ++next;
  }
  assert(next == FRAMES + 1); // Nothing is lost and nothing stays behind.
  r.episodes = e.episodes;
  double sum = 0, square = 0;
  for (int i = 2; i <= FRAMES; ++i) {
    const double t = fmod(shown[i] - 1e6, 6e6), step = shown[i] - shown[i - 1], age = shown[i] - request[i];
    assert(step > 0);
    if (ramps != (t > 3.1e6 && t < 5e6)) continue;
    ++r.frames;
    r.quick += step < 4000;
    r.slow += step > 20000;
    sum += step;
    square += step * step;
    r.age += age / 1000;
    r.worst = fmax(r.worst, age / 1000);
  }
  r.age /= r.frames;
  r.sd = sqrt(square / r.frames - sum / r.frames * sum / r.frames) / 1000;
  return r;
}

static void print(const char *name, struct result r) {
  printf("%-14s frames %5u  under 4 ms %5.2f %%  over 20 ms %5.2f %%  sd %.2f  age %.1f, at most %.1f  episodes %u  ruled %u\n", name, r.frames,
         100. * r.quick / r.frames, 100. * r.slow / r.frames, r.sd, r.age, r.worst, r.episodes, r.ruled);
}

static void values(void) {
  struct even e;
  static const char *const bad[] = {NULL, "", "x", "o1", "t", "8 ", "!", "8!", "o80o80o80o80o80o80o80o80o80o80o80"};
  for (unsigned i = 0; i < sizeof(bad) / sizeof(*bad); ++i) assert(!even_init(&e, bad[i]));
  assert(even_init(&e, "o80o80o80o80o80o80o80o80o80o80mm") && !e.window && !e.open && !even_rule(&e, 1, 1e6));
  assert(even_init(&e, "!8") && e.window && !strcmp(e.rules, "8"));
}

// Late pictures exactly on the grid, off it, early ones, a gap in the tickets and pictures never shown.
static void detector(void) {
  struct even e;
  assert(even_init(&e, "8m"));
  uint64_t n = 1;
  double t = 1e6;
  #define RULE even_rule(&e, n, t)
  #define DONE (e.known = e.asked, e.due = 0) // The held pictures are out.
  #define SHOW(step, lag) (t += (step), even_seen(&e, n, t - (lag) - 12000, t - (lag), t), ++n)
  for (int i = 0; i < 40; ++i) SHOW(10400, 1400);
  for (int i = 0; i < 3; ++i) SHOW(EVEN_GRID, 9000); // Three proofs are not enough.
  assert(!e.open && e.proofs == 3);
  for (int i = 0; i < 12; ++i) SHOW(10400, 1400);
  SHOW(EVEN_GRID, 9000);                       // Nor are four if one is far away.
  assert(!e.open && e.proofs == 1);
  for (int i = 0; i < 3; ++i) SHOW(10400, 1400);
  SHOW(EVEN_GRID, 9000); SHOW(EVEN_GRID, 9000); // A few direct pictures between them do not matter.
  assert(!e.open && e.proofs == 3);
  SHOW(2 * EVEN_GRID, 16000);
  assert(e.open && e.episodes == 1 && RULE == '8' && e.waits);
  SHOW(1800, 9000);
  assert(RULE == '8' && !e.waits);    // The changes inside a ramp do not end it.
  for (int i = 0; i < 11; ++i) SHOW(10400, 1400);
  assert(RULE == '8');
  assert(!even_seen(&e, n, t, 0, 0) && e.last == n - 1); // Never shown.
  SHOW(10400, 1400);
  DONE;
  assert(!RULE && e.open);            // Over after 0.12 s, but the same episode if it comes back.
  e.asked = n;                                 // An earlier picture may still be held: keep the order, no more.
  assert(RULE == '-' && even_target(&e, '-', n + 1, t) == t && RULE == '-');
  e.known = n;
  e.due = t + 5000;
  assert(RULE == '-' && even_target(&e, '-', n + 1, t) == t + 5000 && e.asked == n);
  e.due = t;
  assert(!RULE);
  SHOW(EVEN_GRID, 9000);
  assert(RULE == '8' && e.episodes == 1);
  for (int i = 0; i < 100; ++i) SHOW(10400, 1400);
  DONE;
  assert(!e.open && !RULE && e.kept.frames == 15); // The quiet end is not counted.
  for (int i = 0; i < 5; ++i) SHOW(EVEN_GRID, 1400);
  assert(!e.open);                             // On the grid, but not late.
  for (int i = 0; i < 5; ++i) SHOW(EVEN_GRID + 60, 9000);
  for (int i = 0; i < 5; ++i) SHOW(7 * EVEN_GRID, 9000);
  assert(!e.open);                             // Late, but not on the grid, or a load.
  for (int i = 0; i < 4; ++i) { ++n; SHOW(EVEN_GRID, 9000); }
  assert(!e.open);                             // Steps between frames that do not follow each other.
  for (int i = 0; i < 64; ++i) SHOW(10400, 1400);
  for (int i = 0; i < 4; ++i) SHOW(EVEN_GRID, 9000);
  assert(e.open && e.episodes == 2 && RULE == 'm');
  e.asked = n + 5;
  even_reset(&e);                              // A new layer.
  assert(!RULE && e.episodes == 2);
  for (int i = 0; i < 300; ++i) {              // A window is composited all the time, on and off the grid.
    SHOW(i % 7 < 5 ? EVEN_GRID : 9700, 9000);
    assert(!e.open);
  }
  e.window = true;                             // Unless a test asks for it.
  for (int i = 0; i < 4; ++i) SHOW(EVEN_GRID, 9000);
  assert(RULE == '8' && e.episodes == 3);
}

static void target(void) {
  struct even e;
  assert(even_init(&e, "8"));
  e.open = e.near = true;
  assert(even_target(&e, '8', 1, 1e6) == 1e6 + 8000 && e.held);
  assert(even_target(&e, '4', 2, 1e6 + 1000) == 1e6 + 8000 + EVEN_SPACE);
  e.proof = 1e6 + 10000;
  even_seen(&e, 2, 0, 1e6 + 1000, 1e6 + 20000); // Later than planned, so the next one moves too.
  assert(even_target(&e, '0', 3, 1e6 + 14000) == 1e6 + 28000);
  assert(even_target(&e, '6', 9, 2e6) == 2e6 + 6000);
  for (uint64_t i = 10; i < 200; ++i)           // Even without any news, no delay builds up.
    assert(even_target(&e, '8', i, 2e6 + (double)i) <= 2e6 + (double)i + EVEN_MOST * EVEN_GRID);
  // After the last proof the delay runs out in a few frames, without a short step.
  e.near = false;
  double end = 3e6, was = even_target(&e, '8', 300, end) + 8000;
  e.ring[300 % EVEN_KEEP].target = was;
  int frames = 0;
  do {
    end += 10400;
    const double now = even_target(&e, '8', 301 + (uint64_t)frames, end);
    assert(now - was >= EVEN_SPACE - 1 && now >= end);
    was = now;
  } while (e.held && ++frames < 20);
  e.asked = e.known;
  assert(frames >= 1 && frames <= 4 && even_rule(&e, 400, was + 1) == 0);
}

int main(void) {
  values();
  detector();
  target();
  static const char *const rules[] = {"o", "m", "0", "4", "6", "8"};
  for (uint32_t s = 1; s <= 8; ++s) {
    const struct result plain = display(NULL, false, s), clean = display("8", false, s);
    // The clean state: not one frame takes the rule, and every number is the same.
    assert(!clean.ruled && !clean.episodes && !clean.hold && !clean.tail && clean.sd == plain.sd && clean.age == plain.age && clean.worst == plain.worst);
    const struct result none = display(NULL, true, s);
    struct result r[6];
    for (int i = 0; i < 6; ++i) {
      r[i] = display(rules[i], true, s);
      assert(r[i].episodes == 10 && !r[i].late && r[i].hold < EVEN_MOST * EVEN_GRID + 1);
      assert(r[i].tail <= 40); // About one picture at the end of each ramp.
      if (s == 1) print(rules[i], r[i]);
    }
    assert(none.sd == r[0].sd && none.age == r[0].age && none.quick == r[0].quick);
    assert(r[0].quick * 100 > r[0].frames * 4 && r[0].slow * 100 > r[0].frames * 4);
    for (int i = 1; i < 6; ++i) assert(r[i].quick * 100 < r[i].frames && r[i].sd < r[0].sd - 0.9 && r[i].age < r[0].age + 4);
    assert(r[5].slow * 5 < r[0].slow && r[5].worst < r[0].worst + 5);
  }
  puts("OK");
  return 0;
}
