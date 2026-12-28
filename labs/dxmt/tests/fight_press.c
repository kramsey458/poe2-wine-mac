// SPDX-License-Identifier: LGPL-2.1-or-later
// Fills memory until macOS has to compress, as beside a large game, and keeps using it. For check_fight.py.
// fight_press MAX_GIB PAGES_PER_SECOND SECONDS: one line a second. It backs off when macOS reports pressure.
#include <mach/mach.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/sysctl.h>
#include <time.h>
#include <unistd.h>

enum { Step = 256 << 20, Page = 16384 };
static uint64_t next(uint64_t *x) { *x ^= *x << 13; *x ^= *x >> 7; return *x ^= *x << 17; }
static double now(void) { return clock_gettime_nsec_np(CLOCK_UPTIME_RAW) / 1e9; }
static int level(void) { int v = 4; size_t n = sizeof(v); sysctlbyname("kern.memorystatus_vm_pressure_level", &v, &n, NULL, 0); return v; }

int main(int argc, char **argv) {
  if (argc != 4) return 2;
  const size_t steps = strtoul(argv[1], NULL, 10) * 4, rate = strtoul(argv[2], NULL, 10);
  const double end = now() + strtod(argv[3], NULL);
  if (!steps || steps > 64) return 2;
  char *data[64];
  size_t count = 0;
  uint64_t x = 88172645463325252u;
  vm_statistics64_data_t a, b;
  mach_msg_type_number_t n = HOST_VM_INFO64_COUNT;
  host_statistics64(mach_host_self(), HOST_VM_INFO64, (host_info64_t)&a, &n);
  int full = 0;
  for (double tick = now() + 1; now() < end && getppid() != 1;) {
    if (!full && count < steps) {
      char *p = mmap(NULL, Step, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
      if (p == MAP_FAILED) return 3;
      for (size_t i = 0; i < Step; i += 16) *(uint64_t *)(p + i) = next(&x);  // Half of it is zero, so it compresses by about two.
      data[count++] = p;
    }
    for (size_t i = 0; i < rate / 20; ++i) ++*(volatile uint64_t *)(data[next(&x) % count] + next(&x) % (Step / Page) * Page);
    usleep(50000);
    if (now() < tick) continue;
    tick += 1;
    n = HOST_VM_INFO64_COUNT;
    host_statistics64(mach_host_self(), HOST_VM_INFO64, (host_info64_t)&b, &n);
    const int pressure = level();
    if (pressure > 1 && count > 1) { munmap(data[--count], Step); full = 1; }
    if (b.free_count < 12000 && b.compressions - a.compressions > 2000) full = 1;
    printf("PRESS %.1f held=%zu free=%llu compressed=%llu pressure=%d compressions=%llu decompressions=%llu swapouts=%llu full=%d\n", now(), count * 256,
           (uint64_t)b.free_count * Page >> 20, (uint64_t)b.compressor_page_count * Page >> 20, pressure, b.compressions - a.compressions,
           b.decompressions - a.decompressions, b.swapouts - a.swapouts, full);
    fflush(stdout);
    a = b;
  }
  return 0;
}
