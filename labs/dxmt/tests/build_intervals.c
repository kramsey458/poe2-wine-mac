// SPDX-License-Identifier: LGPL-2.1-or-later
#include <assert.h>
#include <stdatomic.h>
#include <string.h>
#include <os/lock.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
static bool h_all_rows = true, enabled;
static _Thread_local uint64_t clock_us;
static bool h_on(void) { return enabled; }
static _Thread_local uint64_t preempt;
static double CACurrentMediaTime(void) {
  double sample = clock_us * .000001;
  clock_us += preempt;
  preempt = 0;
  return sample;
}
static void h_post(void);
#include "core.inc"
// These fixtures simulate GPU timestamps only, without commit clocks.
static void h_complete(uint64_t i, uint64_t a, uint64_t b) {
  h_complete_timed(i, a, b, (struct h_stamp){0});
}
static void h_post(void) { h_drain(NULL); }

static pthread_mutex_t mutex = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t cv = PTHREAD_COND_INITIALIZER;
static int phase;
static void *builder(void *ignored) {
  (void)ignored;
  clock_us = 99000;
  H_TIMER(H_RENDER);
  pthread_mutex_lock(&mutex);
  phase = 1;
  pthread_cond_signal(&cv);
  while (phase == 1) pthread_cond_wait(&cv,&mutex);
  pthread_mutex_unlock(&mutex);
  clock_us = 430000;
  return NULL;
}

static void timed(unsigned k, uint64_t start, uint64_t end) {
  clock_us = start;
  H_TIMER(k);
  clock_us = end;
}
static struct h_row mark(uint64_t t, bool drop, bool expect) {
  os_unfair_lock_lock(&h_lock);
  uint64_t i = h_reserve(t);
  os_unfair_lock_unlock(&h_lock);
  h_complete(i,t+1,t+2);
  h_shown(i,drop ? 0 : (t+3000)*.000001);
  struct h_row r = {0};
  assert(h_take(&r) == expect);
  if (expect) h_write(&r);
  return r;
}
static void check(struct h_row r, uint64_t wall, uint64_t pso, unsigned in, unsigned out) {
  struct h_build a=r.prev.builds, b=r.curr.builds;
  assert(!b.bad && b.covered-a.covered == wall && b.pso-a.pso == pso);
  assert(a.active == in && b.active == out && pso <= wall && wall <= r.calls);
}
int main(void) {
  timed(H_RENDER,100,200);
  assert(!h_mark && !h_total.render);
  enabled = h_printing = true; // drive h_take explicitly
  pthread_t t;
  assert(!pthread_create(&t,NULL,builder,NULL));
  pthread_mutex_lock(&mutex);
  while (!phase) pthread_cond_wait(&cv,&mutex);
  mark(100000,false,false);
  timed(H_LIB,110000,130000);
  timed(H_COMPUTE,160000,170000);
  timed(H_ACQ,330000,350000);
  struct h_row a = mark(425000,false,true);
  assert(!a.flags && a.all.us[H_RENDER]==0 && a.all.us[H_COMPUTE]==10000 && a.rest==275000);
  check(a,325000,325000,1,1);
  phase = 2;
  pthread_cond_signal(&cv);
  pthread_mutex_unlock(&mutex);
  assert(!pthread_join(t,NULL));
  struct h_row b = mark(435000,false,true);
  assert(!b.flags && b.all.us[H_RENDER]==331000 && !b.self.us[H_RENDER]);
  check(b,5000,5000,1,0);
  timed(H_AIR,438000,441000);
  mark(445000,true,false);
  timed(H_LIB,446000,448000);
  timed(H_COMPUTE,450000,458000);
  timed(H_ACQ,460000,467000);
  struct h_row c = mark(470000,false,true);
  assert(c.dropped==1 && c.flags==H_DROP);
  check(c,13000,8000,0,0);
  timed(H_ACQ,471000,511000);
  check(mark(515000,false,true),0,0,0,0);
  h_all_rows = false;
  mark(525000,false,false);
  timed(H_AIR,526000,527000);
  check(mark(556000,false,true),1000,0,0,0);
  // Deschedule the observer after the end timestamp. Its 80 ms delay
  // cannot turn a 1 ms build into an 81 ms build.
  clock_us = 557000;
  struct h_timer timer = h_begin(H_RENDER);
  clock_us = 558000;
  preempt = 80000;
  h_finish(&timer);
  assert(clock_us == 638000 && h_mark == 558000);
  // Do not attach events drained here to this particular presentation.
  struct h_row row = {.curr.ticket=120};
  wake_count = wake_lost = 0;
  wake_span(3,100,20099,false);
  wake_span(4,100,8099,false);
  wake_note((struct wake_event){1,20,50,1000,4019,1,0});
  assert(!wake_count);
  wake_note((struct wake_event){1,20,50,1000,4020,1,0});
  wake_span(2,500,550,true);
  wake_span(4,1,8001,false);
  for (unsigned i=0; i<WAKE_CAP; ++i) wake_span(3,400,20400,false);
  assert(wake_count == WAKE_CAP && wake_lost == 3);
  wake_flush(&row);
  assert(!wake_count && !wake_lost);
  puts("PASS across-boundary build, nested overlap, simultaneous callers, drops, acquisition, sparse and disabled");
}
