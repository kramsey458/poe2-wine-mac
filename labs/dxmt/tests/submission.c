// SPDX-License-Identifier: LGPL-2.1-or-later
// Manual host times only. The exact accounting core comes from the candidate.
#include <assert.h>
#include <stdatomic.h>
#include <math.h>
#include <os/lock.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static bool h_all_rows = true;
static uint64_t now_us;
static bool h_on(void) { return true; }
static double CACurrentMediaTime(void) { return now_us * .000001; }
static void h_post(void);
#include <sched.h>
#include <pthread.h>
#include "core.inc"
#include "stamps.inc"
static void h_post(void) { h_drain(NULL); }

static uint32_t state = 83;
static unsigned rand_n(unsigned n) {
  state = state * 1664525u + 1013904223u;
  return (state >> 9) % n;
}

// Independent oracle. Visit every microsecond, classify it by all live
// windows instead of relying on any ordering of their GPU start times.
static void model(void) {
  unsigned inverted=0, late=0, clipped=0;
  for (unsigned it=0; it<20000; ++it) {
    struct h_gpu g = {.end=1000, .previous={1,800,900+rand_n(150)}};
    const uint64_t old_leave = g.previous.leave;
    const unsigned n = 1 + rand_n(9);
    uint64_t enter[9], leave[9], a[9], b[9];
    for (unsigned k=0; k<n; ++k) {
      enter[k] = g.previous.leave + rand_n(65);
      leave[k] = enter[k] + rand_n(20);
      a[k] = enter[k] + rand_n(150);
      b[k] = a[k] + rand_n(45);
      if (k+1 == n && b[k] <= g.end) b[k] = g.end + 1;
      inverted += k && a[k]<a[k-1];
      late += leave[k]>b[k];
      clipped += a[k]<1000;
      h_feed_add(&g,(struct h_stamp){k+2,enter[k],leave[k]},a[k],b[k]);
      if (b[k] > g.end) g.end = b[k];
      uint64_t left = a[k] > 1000 ? a[k] : 1000;
      if (b[k] > left) assert(wmt_add_time(g.windows,&g.count,H_WINDOWS,left,b[k],&g.busy));
    }
    assert(!g.feed.bad && g.feed.prior==1000 && g.feed.count==n);
    uint64_t covered=0, returned=0, inside=0, outside=0;
    for (uint64_t t=1000; t<g.end; ++t) {
      bool active=false, submitted=false, committing=t<old_leave;
      for (unsigned k=0; k<n; ++k) {
        active |= a[k]<=t && t<b[k];
        submitted |= leave[k]<=t && t<b[k];
        committing |= enter[k]<=t && t<leave[k];
      }
      if (active) ++covered;
      else if (submitted) ++returned;
      else if (committing) ++inside;
      else ++outside;
    }
    assert(covered==g.busy && returned==g.end-1000-g.busy-g.feed.before-g.feed.inside);
    assert(outside==g.feed.before-g.feed.tail && inside==g.feed.inside+g.feed.tail);
  }
  // An impossible endpoint cannot become evidence for the next
  // command's previous-return tail. A new anchor restores observation.
  struct h_gpu broken = {.end=1000, .previous={1,800,900}};
  h_feed_add(&broken,(struct h_stamp){2,1050,1200},1040,1100);
  assert(broken.feed.bad);
  broken.end=1100; broken.feed=(struct h_feed){0};
  h_feed_add(&broken,(struct h_stamp){3,1300,1350},1370,1400);
  assert(broken.feed.bad);
  broken.end=1400; broken.feed=(struct h_feed){0};
  h_feed_add(&broken,(struct h_stamp){4,1450,1460},1470,1500);
  assert(!broken.feed.bad && broken.feed.before==50 && !broken.feed.tail);
  printf("20000 schedules passed, %u inverted starts, %u calls returning after GPU end, %u earlier starts\n",
         inverted,late,clipped);
}

static void done(uint64_t ticket, struct h_stamp s, uint64_t start, uint64_t end) {
  now_us = end + 1;
  h_complete_timed(ticket,start,end,s);
  h_complete_timed(ticket,start,end,s); // A repeated status read is not a fresh submission.
}
static void emit(void) {
  now_us=90000;
  { H_TIMER(H_LIB); now_us+=10; }
  assert(h_reserve(100000)==1);
  done(1,(struct h_stamp){1,100100,107000},101000,106000); h_shown(1,.108);
  done(0,(struct h_stamp){2,110000,111000},115000,120000);
  done(0,(struct h_stamp){3,111200,112000},112500,115200);
  done(0,(struct h_stamp){4,123000,130000},123300,124000);
  assert(h_reserve(132000)==2);
  h_shown(2,.145); done(2,(struct h_stamp){5,135000,135900},137000,140000);
  assert(h_reserve(149000)==3);
  done(3,(struct h_stamp){6,150000,154000},150100,151000); h_shown(3,.155);
  // Missing serial, inconsistent clocks, and an intervening drop leave the old rows intact.
  assert(h_reserve(164000)==4);
  done(4,(struct h_stamp){8,164100,164300},165000,167000); h_shown(4,.170);
  assert(h_reserve(178000)==5);
  done(5,(struct h_stamp){9,178300,178400},178100,180000); h_shown(5,.182);
  assert(h_reserve(188000)==6);
  done(6,(struct h_stamp){10,188100,188200},189000,190000); h_shown(6,0);
  assert(h_reserve(199000)==7);
  done(7,(struct h_stamp){11,199200,199300},200000,201000); h_shown(7,.205);
  assert(h_reserve(210000)==8);
  done(8,(struct h_stamp){12,210010,210012},210020,210020); h_shown(8,.215);
}
enum { COUNT=65536 };
static _Atomic(unsigned) retired;
static uintptr_t key(unsigned n) { return 1+n%32; }
static void *produce(void *unused) {
  (void)unused;
  for(unsigned i=1;i<=COUNT;i++){
    while (i>32+atomic_load_explicit(&retired,memory_order_acquire)) sched_yield();
    h_stamp_send(key(i),500+i*3,502+i*3);
  }
  return NULL;
}
static void stress(void) {
  assert(!h_stamp_active());
  atomic_store(&h_pipe.armed,true);
  assert(!h_stamp_get(100,0).seq && h_stamp_active());
  pthread_t writer;
  assert(!pthread_create(&writer,NULL,produce,NULL));
  for(unsigned i=1;i<=COUNT;i++){
    while (atomic_load_explicit(&h_pipe.write,memory_order_acquire)<i) sched_yield();
    for(unsigned j=0;j<4;j++) {
      struct h_stamp s=h_stamp_get(key(i),i%7?0:i);
      assert(s.seq==i && s.enter==500+i*3 && s.leave==502+i*3);
    }
    atomic_store_explicit(&retired,i,memory_order_release);
  }
  assert(!pthread_join(writer,NULL));
  assert(h_stamp_active() && h_pipe.read==COUNT);
  puts("65536 submissions and 262144 status reads passed with 32 live commands");
}

int main(void) {
  model();
  stress();
  emit();
  // A mismatch or overflow disables only the commit split, without waiting.
  h_stamp_send(88,2,3);
  assert(!h_stamp_get(89,1).seq && !h_stamp_active());
  atomic_store(&h_pipe.armed,true);
  for (unsigned i=0; i<H_STAMP_CAP; ++i) h_stamp_send(i+1,2,3);
  assert(!h_stamp_active() && !h_stamp_get(88,1).seq);
}
