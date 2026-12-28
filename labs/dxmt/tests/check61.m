// SPDX-License-Identifier: LGPL-2.1-or-later
// Runs the scenes of check58.m with the stall record on, next to threads that
// use the same inline hooks as the Windows side. All numbers are invented.
#define main scene_main
#include "check58.m"
#undef main

struct wmt_stall_table *wmt_stalls;
__thread struct wmt_stall_thread *wmt_stall_slot;
enum { N_THREADS = 6 };
static _Atomic(bool) n_quit;
static _Atomic(uint64_t) n_slow;
static dispatch_group_t n_group;

static void n_send(struct wmt_stall_note *note, unsigned code, const void *params) {
  if (code) note->extra = code;
  struct unixcall_generic_obj_uint64_uint64_ret call = {(uint64_t)note, WMT_STALL_NOTE_V1, (uint64_t)params};
  _MTLCommandBuffer_property(&call);
}
static bool n_open(void) {
  struct unixcall_generic_obj_uint64_uint64_ret call = {0, WMT_STALL_OPEN_V1, 0};
  _MTLCommandBuffer_property(&call);
  struct wmt_stall_table *t = (struct wmt_stall_table *)call.ret;
  if (t) t->send = n_send;
  wmt_stalls = t;
  return t;
}
static void n_spin(uint64_t ns) {
  for (const uint64_t end = p_clock() + ns; p_clock() < end;) {}
}
static void n_sync(void) {
  if (s_queue) for (unsigned i = 0; i < 4; ++i) { s_kick(); dispatch_sync(s_queue, ^{}); }
}
static void n_start(void (^work)(void)) {
  dispatch_group_enter(n_group);
  [NSThread detachNewThreadWithBlock:^{ work(); dispatch_group_leave(n_group); }];
}
// Every third round holds a long call. Its detail names its thread and round.
static void n_noise(unsigned k) {
  for (unsigned i = 0; !atomic_load(&n_quit); ++i) {
    const struct wmt_stall_scope whole = wmt_stall_enter(wmt_stalls);
    for (unsigned j = 0; j < 40; ++j) {
      const struct wmt_stall_scope one = wmt_stall_enter(wmt_stalls);
      wmt_stall_leave(wmt_stalls, &one, WMT_STALL_STATE, 1, 0, NULL);
    }
    if (i % 3 == 0) {
      const struct wmt_stall_scope slow = wmt_stall_enter(wmt_stalls);
      n_spin(1300000);
      wmt_stall_leave(wmt_stalls, &slow, WMT_STALL_HEAP, (uint64_t)(k + 1) << 32 | i, 0, NULL);
      atomic_fetch_add(&n_slow, 1);
    }
    wmt_stall_leave(wmt_stalls, &whole, WMT_STALL_API_LIST, (uint64_t)(k + 1) << 32 | i, 0, NULL);
    usleep(i % 5 ? 200 : 2500);
  }
}
static off_t n_size(void) {
  struct stat info;
  return s_fd >= 0 && !fstat(s_fd, &info) ? info.st_size : 0;
}
static struct wmt_stall_note n_call(uint64_t ms) {
  const uint64_t now = p_clock();
  return (struct wmt_stall_note){.type = WMT_STALL_CALL, .kind = WMT_STALL_API_HEAP, .thread = 1, .begin = now - ms * 1000000,
                                 .end = now, .self = ms * 1000000};
}
// A worker that is stuck must cost the game nothing but the notes.
static void n_flood(void) {
  dispatch_suspend(s_queue);
  enum { COUNT = 3 * S_RING };
  uint64_t worst = 0;
  const uint64_t start = p_clock();
  for (unsigned i = 0; i < COUNT; ++i) {
    struct wmt_stall_note note = n_call(6);
    const uint64_t at = p_clock();
    wmt_stalls->send(&note, 0, NULL);
    const uint64_t took = p_clock() - at;
    if (took > worst) worst = took;
  }
  printf("FLOOD %u %u %u %.0f %.1f\n", COUNT, S_RING, atomic_load(&s_lost), (double)(p_clock() - start) / COUNT, worst / 1e3);
  dispatch_resume(s_queue);
  n_sync();
  assert(atomic_load(&s_lost) == COUNT - S_RING && s_tail == S_RING);
  assert(n_size() == (off_t)(sizeof(struct s_file) + S_RING * sizeof(struct wmt_stall_note)));
  struct wmt_stall_note note = n_call(6);
  wmt_stalls->send(&note, 0, NULL);
  n_sync();
  assert(s_tail == S_RING + 1 && n_size() == (off_t)(sizeof(struct s_file) + (S_RING + 1) * sizeof(note)));
}
// Without its file the writer must still empty the batch, however many notes are waiting.
static void n_refused(void) {
  struct wmt_stall_note note = n_call(6);
  dispatch_sync(s_queue, ^{
    for (unsigned i = 0; i < 3 * S_BATCH; ++i) {
      assert(s_count < S_BATCH);
      s_put(&note);
    }
  });
  assert(s_failed && s_fd < 0);
}
static void n_limit(void) {
  struct wmt_stall_note note = n_call(6);
  wmt_stalls->send(&note, 0, NULL);
  n_sync();
  const off_t before = n_size();
  dispatch_sync(s_queue, ^{ s_written = S_LIMIT - 10 * sizeof(note); });
  for (unsigned i = 0; i < 1000; ++i) wmt_stalls->send(&note, 0, NULL);
  n_sync();
  assert(before == 128 && n_size() == before + 10 * (off_t)sizeof(note));
  for (unsigned i = 0; i < 5; ++i) s_push(&(struct wmt_stall_note){.type = WMT_STALL_FRAME_GPU, .frame = i + 1});
  n_sync();
  assert(n_size() == before + 15 * (off_t)sizeof(note)); // frame times continue
}

int main(int argc, char **argv) {
  assert(argc > 1);
  const bool on = n_open();
  printf("STALLS %d\n", on);
  if (!strcmp(argv[1], "flood61")) { n_flood(); return 0; }
  if (!strcmp(argv[1], "limit61")) { n_limit(); return 0; }
  if (!strcmp(argv[1], "refused61")) { n_refused(); return 0; }
  n_group = dispatch_group_create();
  const dispatch_semaphore_t inside = dispatch_semaphore_create(0), leave = dispatch_semaphore_create(0);
  if (on) {
    for (unsigned k = 0; k < N_THREADS; ++k) n_start(^{ n_noise(k); });
    n_start(^{ // one call from before the first frame to after the last
      const struct wmt_stall_scope scope = wmt_stall_enter(wmt_stalls);
      dispatch_semaphore_signal(inside);
      dispatch_semaphore_wait(leave, DISPATCH_TIME_FOREVER);
      wmt_stall_leave(wmt_stalls, &scope, WMT_STALL_API_OTHER, 0x61, 0, NULL);
    });
    dispatch_semaphore_wait(inside, DISPATCH_TIME_FOREVER);
  }
  const int status = scene_main(argc, argv);
  atomic_store(&n_quit, true);
  dispatch_semaphore_signal(leave);
  dispatch_group_wait(n_group, DISPATCH_TIME_FOREVER);
  n_sync();
  printf("NOISE %llu %u\n", (unsigned long long)atomic_load(&n_slow), atomic_load(&s_lost));
  return status;
}
