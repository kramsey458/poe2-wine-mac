// SPDX-License-Identifier: LGPL-2.1-or-later
#pragma once

// Even pictures while macOS composites the game. Included by winemetal_unix.c only.
//
// DO NOT USE IN THE GAME. The rule assumed that a picture's waiting time and the window
// server's 1.45 refreshes overlap. A run through Wine shows that they add up, so held
// pictures come about 15 ms later than ordinary ones. With that, the recorded ramps get
// less even, not more. A held picture also looks like proof of the grid. If macOS never
// shows a timed picture directly, the rule never ends. Kept as a record, off by default.
//
// Normally the display shows a finished picture at once. While macOS ramps the
// brightness, or slides a banner in, the window server puts most pictures on its
// fixed 120 Hz grid instead, 1.45 to 2.45 refreshes after their GPU work. It changes
// between the two about six times a second. Each change back to direct display lets
// two or three pictures appear within a few milliseconds, and the next change to the
// grid leaves a long gap. Both are gone if the direct pictures wait a little.
//
// DXMT_LAB_EVEN=RULES. One letter for each composited episode, in turn, so that
// a string such as "o8" compares rules within one launch. The rules:
//   o        ordinary presentation, only counted
//   0 4 6 8  a target time for each picture: 8 ms after the picture before it, and
//            that many milliseconds after its own GPU work
//   m        a picture stays for at least 8 ms, enforced by Core Animation
// This trades age for evenness, and only while macOS composites the game. Every other
// frame takes the ordinary call. No frame is dropped, added or kept from the GPU, and
// no picture is held for more than 2.5 refreshes. No thread waits in this code, but a
// held picture keeps its drawable, so the game's Present can wait longer for a free one.
//
// A picture that is late and exactly one or more refreshes after the one before it
// is proof of the grid. Four begin an episode, each less than 0.12 s after the last,
// since one alone is sometimes chance. The rule acts until 0.12 s after the last proof
// and then lets its delay run out. Nothing begins unless most of the last 64 pictures
// were shown directly: a game in a window is always composited, and nothing changes
// there. "!" in front of the rules lifts that, for tests in a small window.
// All times are microseconds.

#include <math.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>

enum { EVEN_RULES = 32, EVEN_KEEP = 16, EVEN_PROOFS = 4 };
static const double EVEN_GRID = 25000. / 3, EVEN_NEAR = 40, EVEN_LATE = 5000, EVEN_DIRECT = 2500, EVEN_NEXT = 120000,
                    EVEN_QUIET = 120000, EVEN_SAME = 1000000, EVEN_SPACE = 8000, EVEN_FREE = 2000;
// On the grid a picture appears at the first refresh after this many refreshes.
// Measured in the game, 1.45 at the least. A little less can only err towards early.
static const double EVEN_PIPE = 1.4, EVEN_MOST = 2.5;

struct even_sum { uint32_t frames, quick, slow; double step, square, age, lag; };
struct even_picture { uint64_t ticket; double end, target, shown; };
struct even {
  char rules[EVEN_RULES + 1];
  bool window;                 // act in a window too
  uint64_t direct;             // the last 64 pictures, one bit each, set if shown directly
  uint32_t episodes;
  uint32_t proofs;             // each less than 0.12 s after the last
  bool open;                   // an episode has begun and is still counted
  bool near, held;             // the last proof is recent; the last target was later than needed
  bool waits;                  // the last picture came through the grid
  uint64_t last;               // ticket of the last picture shown
  uint64_t asked, known;       // the last ticket with a target time, and the last whose time is known
  double due;                  // that time
  double shown, proof, began;  // its time, the last proof of the grid, the episode's first proof
  struct even_sum run, kept;   // kept ends at the last proof
  struct even_picture ring[EVEN_KEEP];
};

static bool even_init(struct even *e, const char *rules) {
  const bool window = rules && *rules == '!';
  rules += window;
  const size_t n = rules ? strlen(rules) : 0;
  if (!n || n > EVEN_RULES || strspn(rules, "o0468m") != n) return false;
  memset(e, 0, sizeof(*e));
  memcpy(e->rules, rules, n);
  e->window = window;
  return true;
}

static char even_letter(const struct even *e) {
  return e->rules[(e->episodes - 1) % strlen(e->rules)];
}

// The rule for a picture that is presented now, or 0 for the ordinary call. '-' only
// keeps the order: it follows while an earlier picture's time is unknown or still to
// come, because an ordinary picture could overtake that one.
static char even_rule(struct even *e, uint64_t ticket, double now) {
  const char rule = e->open && (e->near || e->held) ? even_letter(e) : 0;
  if (rule >= '0' && rule <= '8') e->asked = ticket;
  else if (e->asked != e->known || e->due > now) return '-';
  return rule;
}

static bool even_on_grid(double step) {
  const double k = round(step / EVEN_GRID);
  return k >= 1 && k <= 6 && fabs(step - k * EVEN_GRID) < EVEN_NEAR;
}

// When a picture that still waits will probably be on the screen.
static double even_guess(const struct even *e, const struct even_picture *p) {
  if (!e->waits || p->ticket <= e->last) return p->target;
  const double k = ceil((p->end + EVEN_PIPE * EVEN_GRID - e->shown) / EVEN_GRID);
  return fmax(p->target, e->shown + fmax(k, (double)(p->ticket - e->last)) * EVEN_GRID);
}

// Called when the GPU has finished a picture. Returns the time it may be shown.
static double even_target(struct even *e, char rule, uint64_t ticket, double end) {
  const struct even_picture *before = &e->ring[(ticket - 1) % EVEN_KEEP];
  if (rule == '-') {
    const double target = fmax(end, e->due);
    e->ring[ticket % EVEN_KEEP] = (struct even_picture){.ticket = ticket, .end = end, .target = target};
    return target;
  }
  double target = end + (e->near ? (rule - '0') * 1000. : 0);
  if (before->ticket == ticket - 1)
    target = fmax(target, (before->shown > 0 ? before->shown : even_guess(e, before)) + EVEN_SPACE);
  // Also the answer to a wrong guess, or to news that never comes.
  target = fmin(target, end + EVEN_MOST * EVEN_GRID);
  e->held = target > end + EVEN_FREE;
  e->known = ticket;
  e->due = target;
  e->ring[ticket % EVEN_KEEP] = (struct even_picture){.ticket = ticket, .end = end, .target = target};
  return target;
}

// One picture reached the screen. Returns true when an episode has just been closed.
static bool even_seen(struct even *e, uint64_t ticket, double request, double end, double shown) {
  if (shown <= 0) return false; // Never shown.
  struct even_picture *p = &e->ring[ticket % EVEN_KEEP];
  if (p->ticket != ticket) *p = (struct even_picture){.ticket = ticket, .end = shown, .target = shown};
  p->shown = shown;
  // A picture that we held and that came when we asked says nothing about the grid.
  const bool ours = p->target > p->end + EVEN_FREE && p->target < shown && shown - p->target < EVEN_FREE;
  const bool next = e->last && ticket == e->last + 1 && shown > e->shown;
  const double step = shown - e->shown, since = shown - e->proof;
  const bool grid = next && end > 0 && shown - end > EVEN_LATE && even_on_grid(step), proof = grid && !ours;
  const bool closed = e->open && since > EVEN_SAME;
  if (closed) e->open = e->held = false;
  if (proof) e->proofs = e->proof > 0 && since < EVEN_NEXT ? e->proofs + 1 : 1;
  const bool direct = e->window || __builtin_popcountll(e->direct) > 32;
  e->direct = e->direct << 1 | (end > 0 && shown - end < EVEN_DIRECT);
  if (proof && !e->open && !closed && direct && e->proofs >= EVEN_PROOFS) {
    e->open = true;
    ++e->episodes;
    e->began = shown;
    e->run = e->kept = (struct even_sum){0};
  }
  if (e->open && next) {
    struct even_sum *s = &e->run;
    ++s->frames;
    s->quick += step < 4000;
    s->slow += step > 20000;
    s->step += step;
    s->square += step * step;
    s->age += shown - request;
    s->lag += end > 0 ? shown - end : 0;
    if (proof) e->kept = *s;
  }
  if (proof) e->proof = shown;
  e->near = e->open && shown - e->proof <= EVEN_QUIET;
  e->waits = grid;
  e->last = ticket;
  e->shown = shown;
  return closed;
}

// The layer changed, so no earlier picture says anything about the next one.
static void even_reset(struct even *e) {
  e->open = e->near = e->held = e->waits = false;
  e->last = e->asked = e->known = 0;
  e->shown = e->proof = e->due = 0;
  e->proofs = 0;
  e->direct = 0;
  memset(e->ring, 0, sizeof(e->ring));
}
