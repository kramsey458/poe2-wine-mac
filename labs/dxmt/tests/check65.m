// SPDX-License-Identifier: LGPL-2.1-or-later
// Makes one kind of pause at a time between invented presents, inside the
// patched bridge itself. Nothing is drawn or shown. check65.py runs it and
// compares the report with what this program did.
#include "winemetal_unix.c"
#include <sys/mman.h>

struct wmt_stall_table *wmt_stalls;
__thread struct wmt_stall_thread *wmt_stall_slot;
enum { WARM = 2000, FUNCTIONS = 60000, SIZE = 512, STEP_MS = 10, CALM = 12, CROWD = 30 };
static uint64_t c_ticket;
static double c_ms = 70;
static const volatile char *c_pages;
static size_t c_page, c_page_count;
static unsigned char *c_code;
static unsigned c_function = WARM;
static id<MTLDevice> c_device;
static int c_file = -1;
static uint64_t c_units; // work done, to see whether watching slows it down
static double c_begin, c_away; // ms that the presenting thread was off its processor while it wanted to compute, after the first look

static void c_send(struct wmt_stall_note *note, unsigned code, const void *params) {
  if (code) note->extra = code;
  struct unixcall_generic_obj_uint64_uint64_ret call = {(uint64_t)note, WMT_STALL_NOTE_V1, (uint64_t)params};
  _MTLCommandBuffer_property(&call);
}
static double c_now(void) { return p_clock() / 1e6; }
static void c_spin(double ms) {
  uint64_t n = 0;
  const bool own = pthread_main_np();
  double last = c_now();
  for (const double end = last + ms; last < end; ++n) {
    for (volatile unsigned i = 0; i < 2000;) i = i + 1;
    const double now = c_now();
    if (own && now - last > .1 && last > c_begin + 20) c_away += now - last;
    last = now;
  }
  __atomic_fetch_add(&c_units, n, __ATOMIC_RELAXED);
}
static void c_call(void) {
  const struct wmt_stall_scope one = wmt_stall_enter(wmt_stalls);
  wmt_stall_leave(wmt_stalls, &one, WMT_STALL_API_PRESENT, 0, 0, NULL);
}
// What h_submit and h_take do for one present.
static void c_present(void) {
  c_call();
  const struct s_mark mark = s_sample();
  const uint64_t now = p_clock() / 1000;
  s_presented(++c_ticket);
  const struct h_frame frame = {.ticket = c_ticket, .request = now, .gpu_end = now + 3000, .shown = now + 5000, .mark = mark};
  s_frame(&frame);
}
static void c_calm(unsigned count) {
  static double next;
  if (next < c_now()) next = c_now();
  for (unsigned i = 0; i < count; ++i) {
    c_spin(2);
    next += STEP_MS;
    if (next > c_now()) usleep((useconds_t)((next - c_now()) * 1000));
    c_present();
  }
}

static void c_fresh(double ms) {
  const size_t size = 4ull << 30;
  char *data = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE | MAP_NORESERVE, -1, 0);
  assert(data != MAP_FAILED);
  const double end = c_now() + ms;
  for (size_t i = 0; i < size && c_now() < end; i += 1 << 20, ++c_units) memset(data + i, 1, 1 << 20);
  munmap(data, size);
}
static void c_metal(double ms) {
  const double end = c_now() + ms;
  while (c_now() < end) @autoreleasepool {
    const id<MTLBuffer> b = [c_device newBufferWithLength:64 << 20 options:MTLResourceStorageModeShared];
    for (size_t i = 0; i < 64 << 20 && c_now() < end; i += 1 << 20, ++c_units) memset((char *)b.contents + i, 1, 1 << 20);
    [b release];
  }
}
// A scattered order, so that reading ahead helps little. No page twice.
static void c_mapped(double ms) {
  for (const double end = c_now() + ms; c_now() < end; ++c_page, ++c_units) {
    assert(c_page < c_page_count);
    (void)c_pages[(c_page * 7919 % c_page_count) << 14];
  }
}
// As a game does that maps each part of its file when it needs it.
static void c_views(double ms) {
  for (const double end = c_now() + ms; c_now() < end; ++c_page, ++c_units) {
    assert(c_page < c_page_count);
    const volatile char *view = mmap(NULL, 16384, PROT_READ, MAP_PRIVATE, c_file, (off_t)(c_page * 7919 % c_page_count) << 14);
    assert(view != MAP_FAILED);
    (void)view[0];
  }
}
static void c_read(double ms) {
  static char *data;
  if (!data) data = valloc(1 << 20);
  for (const double end = c_now() + ms; c_now() < end; ++c_units)
    if (read(c_file, data, 1 << 20) <= 0) lseek(c_file, 0, SEEK_SET);
}
static void c_system(double ms) {
  static char *data;
  if (!data) data = mmap(NULL, 1 << 24, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
  const double end = c_now() + ms;
  for (unsigned i = 0; c_now() < end; ++i, ++c_units) mprotect(data + (i & 1023) * 16384, 16384, i & 1024 ? PROT_READ : PROT_READ | PROT_WRITE);
}
static void c_run(size_t f) { ((unsigned (*)(void))(void *)(c_code + f * SIZE))(); }
static void c_new_code(double ms) {
  for (const double end = c_now() + ms; c_now() < end;) { assert(c_function < FUNCTIONS); c_run(c_function++); ++c_units; }
}
static void c_old_code(double ms) {
  for (const double end = c_now() + ms; c_now() < end; ++c_units) for (unsigned f = 0; f < WARM; ++f) c_run(f);
}
static void c_slow(double ms) { // macOS keeps such a thread off the fastest cores
  pthread_set_qos_class_self_np(QOS_CLASS_BACKGROUND, 0);
  c_spin(ms);
}
static void c_sleep(double ms) { usleep((useconds_t)(ms * 1000)); }
static void c_crowd(double ms) {
  const dispatch_group_t group = dispatch_group_create();
  for (unsigned i = 0; i < CROWD; ++i) {
    dispatch_group_enter(group);
    [NSThread detachNewThreadWithBlock:^{ c_spin(ms); dispatch_group_leave(group); }];
  }
  c_spin(ms);
  dispatch_group_wait(group, DISPATCH_TIME_FOREVER);
}
static const struct { const char *name; void (*work)(double); } c_causes[] = {
  {"compute", c_spin}, {"fresh", c_fresh}, {"metal", c_metal}, {"mapped", c_mapped}, {"read", c_read}, {"system", c_system},
  {"newcode", c_new_code}, {"oldcode", c_old_code}, {"sleep", c_sleep}, {"crowd", c_crowd}, {"views", c_views}, {"slow", c_slow},
};
static void c_cause(const char *name) {
  const bool other = !strncmp(name, "by-", 3); // on another thread, while this one waits
  if (other) name += 3;
  for (unsigned i = 0; i < sizeof(c_causes) / sizeof(c_causes[0]); ++i) {
    if (strcmp(c_causes[i].name, name)) continue;
    void (*work)(double) = c_causes[i].work;
    if (!other) work(c_ms);
    else {
      const dispatch_semaphore_t done = dispatch_semaphore_create(0);
      [NSThread detachNewThreadWithBlock:^{ work(c_ms); dispatch_semaphore_signal(done); usleep(60000); }];
      dispatch_semaphore_wait(done, DISPATCH_TIME_FOREVER);
    }
    return;
  }
  fprintf(stderr, "Unknown cause %s\n", name);
  exit(2);
}

// Presents on time, 4 ms apart: what one costs its thread, and what the process uses beside it.
static int c_cost(unsigned count) {
  uint64_t inside = 0;
  c_calm(20);
  const uint64_t begin = p_clock(), used = clock_gettime_nsec_np(CLOCK_PROCESS_CPUTIME_ID);
  uint64_t own = clock_gettime_nsec_np(CLOCK_THREAD_CPUTIME_ID);
  for (unsigned i = 0; i < count; ++i) {
    const uint64_t a = p_clock();
    c_present();
    inside += p_clock() - a;
    usleep(3900);
  }
  own = clock_gettime_nsec_np(CLOCK_THREAD_CPUTIME_ID) - own;
  const double cpu = (clock_gettime_nsec_np(CLOCK_PROCESS_CPUTIME_ID) - used - own) * (s_ticks ? 125 / 3. : 1);
  printf("COST %.0f %.3f\n", (double)inside / count, cpu / (p_clock() - begin) * 100);
  return 0;
}

// check65 FILE MS CAUSE...   or   check65 cost COUNT
int main(int argc, char **argv) {
  assert(argc >= 3);
  struct unixcall_generic_obj_uint64_uint64_ret call = {0, WMT_STALL_OPEN_V1, 0};
  _MTLCommandBuffer_property(&call);
  if (!(wmt_stalls = (struct wmt_stall_table *)call.ret)) { puts("OFF"); return 0; }
  wmt_stalls->send = c_send;
  if (!strcmp(argv[1], "cost")) return c_cost((unsigned)atoi(argv[2]));
  c_ms = atof(argv[2]);
  c_device = MTLCreateSystemDefaultDevice();
  [[c_device newBufferWithLength:16384 options:0] release];
  const int f = open(argv[1], O_RDONLY);
  c_page_count = (size_t)lseek(f, 0, SEEK_END) >> 14;
  assert(c_page_count && c_page_count % 7919);
  c_pages = mmap(NULL, c_page_count << 14, PROT_READ, MAP_PRIVATE, f, 0);
  c_file = open(argv[1], O_RDONLY);
  fcntl(c_file, F_NOCACHE, 1);
#if defined(__x86_64__)
  c_code = mmap(NULL, (size_t)FUNCTIONS * SIZE, PROT_READ | PROT_WRITE | PROT_EXEC, MAP_ANON | MAP_PRIVATE, -1, 0);
  assert(c_code != MAP_FAILED);
  for (unsigned i = 0; i < FUNCTIONS; ++i) {
    unsigned char *p = c_code + (size_t)i * SIZE, *end = p + SIZE - 12;
    for (unsigned k = i * 2654435761u; p < end; k = (k ^ k >> 7) * 1103515245u + 12345u) {
      *p++ = 0x05; memcpy(p, &k, 4); p += 4; // add eax, k
      *p++ = 0x35; memcpy(p, &k, 4); p += 4; // xor eax, k
    }
    *p = 0xc3;
  }
  for (unsigned i = 0; i < 3; ++i) for (unsigned k = 0; k < WARM; ++k) c_run(k);
#endif
  c_calm(80);
  for (int i = 3; i < argc; ++i) {
    c_units = 0;
    const double start = c_begin = c_now();
    c_away = 0;
    c_cause(argv[i]);
    const double took = c_now() - start;
    const uint64_t units = c_units;
    const double away = c_away;
    c_present();
    printf("CAUSE %llu %s %.1f %.3f %.1f\n", (unsigned long long)c_ticket, argv[i], took, units / took, away);
    c_calm(CALM);
  }
  for (unsigned i = 0; i < 4; ++i) { s_kick(); dispatch_sync(s_queue, ^{}); }
  printf("END %llu %u\n", (unsigned long long)c_ticket, atomic_load(&s_lost));
  return 0;
}
