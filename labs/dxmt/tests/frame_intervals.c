// SPDX-License-Identifier: LGPL-2.1-or-later
#include <assert.h>
#include <stdatomic.h>
#include <math.h>
#include <os/lock.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static bool h_all_rows, enabled = true;
static _Thread_local uint64_t clock_us;
static bool h_on(void) { return enabled; }
static double CACurrentMediaTime(void) { return clock_us * .000001; }
static void h_post(void);
#include "core.inc"
// These fixtures simulate GPU timestamps only, without commit clocks.
static void h_complete(uint64_t i, uint64_t a, uint64_t b) {
  h_complete_timed(i, a, b, (struct h_stamp){0});
}
static bool hold;
static unsigned posted;
static void h_post(void) {
  if (hold) ++posted;
  else h_drain(NULL);
}

static int event(unsigned kind, uint64_t duration, bool paired) {
  H_TIMER(kind);
  clock_us += duration;
  if (paired) return 1; // paired thunk's early exit
  return 0;
}
static void *other(void *state) {
  (void)state;
  clock_us = 114000;
  event(H_RENDER,12000,false); event(H_COMPUTE,2000,false);
  event(H_AIR,1000,true); event(H_LIB,500,false); return NULL;
}

static void reset(void) {
  h_builds=(struct h_build){0}; h_mark=0;
  hold=h_printing=false;
  posted=0;
  wake_count=wake_lost=0;
  h_seen=(struct h_gpu){0}; h_prev=(struct h_frame){0};
  h_total=h_local=(struct h_cpu){0};
  h_counter=h_seq=h_lost=h_drop=h_busy=h_flags=h_caller=0;
  h_next=1; h_all_rows=true;
  memset(h_slots,0,sizeof(h_slots));
}
static void mark(uint64_t t,uint64_t shown,uint64_t start,uint64_t end) {
  uint64_t i=h_reserve(t);
  struct h_frame *f=&h_slots[i%H_CAP];
  f->got_show=true; f->shown=shown;
  bool printing=h_printing;
  h_printing=true; // manual consumer exercises h_take directly
  h_complete(i,start,end);
  h_printing=printing;
}
static void anchor(void) {
  reset();
  struct h_row row;
  mark(100000,108000,101000,106000);
  assert(!h_take(&row));
}
static void callbacks(void) {
  reset();
  clock_us=100000;
  h_reserve(clock_us);
  h_complete(1,101000,106000);
  assert(event(H_AIR,7000,true)==1);
  event(H_LIB,2000,false); event(H_RENDER,9000,false);
  event(H_COMPUTE,8000,false); event(H_ACQ,1000,false);
  pthread_t t; assert(!pthread_create(&t,NULL,other,NULL));assert(!pthread_join(t,NULL));
  h_reserve(140000);
  h_shown(2,.148);
  assert(h_next==1);
  h_complete(0,106000,115000);h_complete(0,106000,115000);
  h_complete(0,113000,125000);
  h_complete(2,140000,146000);h_complete(2,140000,146000);
  h_shown(1,.108); // reordered presentation callbacks
  assert(h_next==3 && h_prev.ticket==2);
  h_shown(2,.148);
  h_reserve(150000);h_shown(3,0); // explicit drop
  h_complete(3,151000,156000);
  h_reserve(160000);h_shown(4,.168);
  assert(h_next==4); // show early, GPU completion still missing
  h_complete(4,160000,166000);
  h_reserve(170000);h_shown(5,NAN);
  assert(h_next==5 && h_prev.ticket==4);
  h_complete(5,171000,176000);h_shown(5,.178);
  assert(!h_prev.ticket && h_lost==1);
  mark(180000,188000,181000,186000);mark(190000,198000,191000,196000);
  struct h_row r; assert(h_take(&r) && r.lost==1 && r.prev.ticket==6);
}
static void negatives(void) {
  struct h_row r;
  anchor();h_caller=77;
  mark(110000,118000,111000,116000);assert(h_take(&r) && r.flags==H_CALLER && !r.rest);
  anchor();event(H_AIR,12000,false);
  mark(110000,118000,111000,116000);assert(h_take(&r) && r.flags==H_CPU && !r.rest);
  anchor();h_complete(0,0,0);
  mark(110000,118000,111000,116000);assert(h_take(&r) && r.flags==H_PARTIAL);
  anchor();h_complete(0,112000,114000);h_complete(0,108000,110000);
  mark(115000,119000,115000,116000);assert(h_take(&r) && !r.flags && r.curr.busy==5000);
  // An overlap with the prior displayed buffer only contributes its tail.
  anchor();h_complete(0,102000,108000);h_complete(0,102000,108000);
  mark(110000,118000,111000,116000);assert(h_take(&r) && !r.flags && r.curr.busy==7000);
  // A later start fills a hole preceding an invisible frame. The union
  // is [115,210] and [220,225], not [200,205], [205,210] and [220,225].
  anchor();
  mark(110000,0,200000,205000);
  h_complete(0,115000,210000);
  mark(215000,228000,220000,225000);
  assert(h_take(&r) && r.flags==H_DROP && r.dropped==1 && r.gpu_gap==119000 && r.curr.busy==100000);

  // Exhaust the interval table. The next anchor must still recover.
  anchor();
  for (unsigned j=0;j<H_WINDOWS+1;++j) h_complete(0,106000+2*j,106001+2*j);
  mark(110000,118000,111000,116000);assert(h_take(&r) && r.flags==H_PARTIAL);
  mark(120000,128000,121000,126000);assert(h_take(&r) && !r.flags && r.curr.busy==5000);
  anchor();h_complete(0,108000,116500);mark(110000,118000,111000,116000);
  assert(h_take(&r) && r.flags==H_PARTIAL);
  mark(120000,128000,121000,126000);assert(h_take(&r) && r.flags==H_PARTIAL);
  mark(130000,138000,131000,136000);assert(h_take(&r) && !r.flags);
  anchor();mark(110000,118000,111000,120000);
  assert(h_take(&r) && r.flags==H_PARTIAL && !r.lag);
  anchor();mark(110000,109000,111000,116000);
  assert(!h_take(&r) && !h_prev.ticket && h_lost==1);
  anchor();h_reserve(110000);h_complete(2,111000,116000);
  for (unsigned i=3;i<=66;++i) {
    uint64_t t=90000+i*10000;
    mark(t,t+8000,t+1000,t+6000);
  }
  assert(h_take(&r) && r.prev.ticket==3 && r.curr.ticket==4 && r.lost==1);
  anchor();enabled=false;event(H_RENDER,1000,false);enabled=true;
  mark(110000,118000,111000,116000);
  assert(h_take(&r) && !r.self.render && !r.all.render);
  h_all_rows=false;
  mark(129999,137999,130999,135999);assert(!h_take(&r));
  mark(149999,157999,150999,155999);assert(h_take(&r) && r.gap==20000);
}
static void late(void) {
  anchor();
  hold=true;
  h_reserve(200000);
  h_shown(2,.208);
  assert(!posted && !h_printing);
  h_complete(2,201000,206000);
  assert(posted==1 && h_printing && h_pending.curr.ticket==2 && h_pending.gap==100000);
  // Leave one more complete batch while the writer is parked.
  for (unsigned i=3;i<=66;++i) {
    uint64_t t=180000+i*10000+(i==66 ? 90000 : 0);
    h_reserve(t);
    h_complete(i,t+1000,t+6000);
    h_shown(i,(t+8000)*.000001);
  }
  assert(!h_lost && posted==1);
  h_drain(NULL);
  assert(h_printing && h_pending.curr.ticket==66 && h_pending.gap==100000 && posted==2);
  h_drain(NULL);
  assert(!h_printing && h_next==67);
  h_all_rows=false;
  wake_span(3,800,33000,false);
  assert(posted==3 && h_printing && !h_pending.curr.ticket);
  h_drain(NULL);
  assert(!wake_count && !h_printing);
}
static void randomized(void) {
  srand(159);
  for (unsigned n=0;n<4096;n++) {
    anchor();
    bool bit[100]={false};
    unsigned start=0;
    for (int j=0;j<10;j++) {
      start=rand()%67;
      unsigned end=start+rand()%24;
      h_complete(0,106000+start,106000+end);
      if (j%3==0) h_complete(0,106000+start,106000+end);
      for (unsigned k=start;k<end;k++) bit[k]=true;
    }
    unsigned expected=10;
    for (unsigned k=0;k<90;k++) expected+=bit[k];
    mark(106090,108100,106090,106100);
    struct h_row r;
    assert(h_take(&r) && !r.flags && r.curr.busy==expected && r.gpu_gap==100);
  }
}
static void *complete_thread(void *unused) {
  (void)unused;
  for (unsigned i=1;i<=48;i++)
    h_complete(i,10000*i+1000,10000*i+7000);
  return NULL;
}
static void *callback_thread(void *unused) {
  (void)unused;
  for (unsigned i=48;i;i--) h_shown(i,.01*i+.008);
  return NULL;
}
static void asynchronous(void) {
  reset(); h_printing=true;
  for (unsigned i=1;i<=48;i++) h_reserve(10000*i);
  pthread_t t,u;
  assert(!pthread_create(&t,NULL,complete_thread,NULL));
  assert(!pthread_create(&u,NULL,callback_thread,NULL));
  assert(!pthread_join(t,NULL) && !pthread_join(u,NULL));
  h_printing=false;
  struct h_row r;
  for (unsigned i=2;i<=48;i++) {
    assert(h_take(&r) && !r.flags && r.curr.ticket==i);
    assert(r.curr.busy==6000 && r.gpu_gap==10000 && r.gap==10000 && r.lag==1000);
  }
  assert(!h_take(&r));
}
int main(void) {
  assert(h_us(NAN)==0 && h_us(-1.)==0 && h_us(INFINITY)==0);
  if (getenv("TEST_LATE")) { late(); return 0; }
  callbacks();negatives();randomized();asynchronous();
  puts("PASS paired return, second thread, drops, callback order, missing/corrupt timings, 4096 GPU unions, 48 reverse-order presentations on a second thread");
}
