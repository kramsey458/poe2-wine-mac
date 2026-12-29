// geometry_memory SECONDS PERIOD_MS [NAME]: the GPU driver's own counters for the memory between vertex and pixel stage, and beside them the footprint and the
// GPU memory in use. Reads only, no root, touches no other process. NAME: part of the name or path of the process whose footprint is read (default: wine or PathOfExile; the largest, looked for again every 5 s until it has 2 GB).
// A line for every change of the parameter buffer by 0.4 MB, of the footprint by 25 MB or of all GPU memory by 40 MB against the line before, and one line a second.
#include <CoreFoundation/CoreFoundation.h>
#include <IOKit/IOKitLib.h>
#include <libproc.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>
#include <unistd.h>
static double num(CFDictionaryRef d, CFStringRef k) { CFNumberRef v = CFDictionaryGetValue(d, k); int64_t x = 0; if (v) CFNumberGetValue(v, kCFNumberSInt64Type, &x); return (double)x; }
static double footprint(pid_t p) { struct rusage_info_v4 u; return p && !proc_pid_rusage(p, RUSAGE_INFO_V4, (rusage_info_t *)&u) ? u.ri_phys_footprint / 1048576. : 0; }
static pid_t find(const char *name) { static pid_t all[8192]; const int n = proc_listallpids(all, sizeof all); pid_t best = 0; double most = 0; char path[PROC_PIDPATHINFO_MAXSIZE], shortname[64];
  for (int i = 0; i < n; ++i) { if (all[i] <= 0 || all[i] == getpid()) continue; path[0] = shortname[0] = 0; proc_name(all[i], shortname, sizeof shortname); if (proc_pidpath(all[i], path, sizeof path) < 0) path[0] = 0;
    const int hit = name ? strstr(shortname, name) || strstr(path, name) : strstr(shortname, "PathOfExile") || strstr(shortname, "wine") || strstr(path, "/wine"); if (!hit) continue; const double f = footprint(all[i]); if (f > most) most = f, best = all[i]; } return best; }
int main(int c, char **v) {
  setvbuf(stdout, NULL, _IOLBF, 0); const double secs = c > 1 ? atof(v[1]) : 10, period = c > 2 ? atof(v[2]) : 20; const char *name = c > 3 ? v[3] : NULL;
  io_service_t acc = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("IOAccelerator")); if (!acc) return puts("no accelerator"), 1;
  const uint64_t start = clock_gettime_nsec_np(CLOCK_UPTIME_RAW); struct timespec w; clock_gettime(CLOCK_REALTIME, &w); printf("# up %llu wall %ld.%09ld\n", start, w.tv_sec, w.tv_nsec);
  double pb = -1, foot = -1, all = -1, most = 0; uint64_t second = start, looks = 0, cost = 0, waits = 0; pid_t pid = find(name);
  for (uint64_t now; (now = clock_gettime_nsec_np(CLOCK_UPTIME_RAW)) - start < secs * 1e9;) {
    CFDictionaryRef d = IORegistryEntryCreateCFProperty(acc, CFSTR("PerformanceStatistics"), NULL, 0); if (!d) break;
    const double p = num(d, CFSTR("Allocated PB Size")) / 1048576, s = num(d, CFSTR("TiledSceneBytes")) / 1048576, split = num(d, CFSTR("SplitSceneCount")), a = num(d, CFSTR("Alloc system memory")) / 1048576, use = num(d, CFSTR("In use system memory")) / 1048576; CFRelease(d);
    const double f = footprint(pid); if (s > most) most = s; const int tick = now - second > 1000000000;
    if (fabs(p - pb) > .4 || fabs(f - foot) > 25 || fabs(a - all) > 40) { printf("%llu change: PB %.1f -> %.1f, footprint %.0f -> %.0f, all GPU memory %.0f -> %.0f MB, in use %.0f, scene %.1f, split %.0f\n", now, pb, p, foot, f, all, a, use, s, split); pb = p; foot = f; all = a; }
    if (tick) { printf("%llu second: PB %.1f, footprint %.0f, all GPU memory %.0f MB, scene up to %.1f\n", now, p, f, a, most); second = now; most = 0; if (f < 2000 && ++waits % 5 == 0) pid = find(name); }
    const uint64_t took = clock_gettime_nsec_np(CLOCK_UPTIME_RAW) - now; cost += took; ++looks; if (took < period * 1e6) usleep((useconds_t)(period * 1e3 - took / 1e3));
  }
  printf("# looks %llu, %.3f ms each\n", looks, looks ? cost / 1e6 / looks : 0); return 0;
}
