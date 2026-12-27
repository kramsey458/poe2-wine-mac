"""Build the driver's request FIFO and geometry renewal logic without a game or display."""
from pathlib import Path
import subprocess
import sys
import tempfile


PROGRAM = r"""
#import <Foundation/Foundation.h>
#import <os/lock.h>
#include <assert.h>
#include <time.h>
#define ARRAY_SIZE(a) (sizeof(a)/sizeof((a)[0]))

static void PerformRequest(void *);
void OnMainThreadAsync(dispatch_block_t);
static unsigned int signals;
static dispatch_semaphore_t parked, proceed;
static _Thread_local int stall;
static void signalRequest(CFRunLoopSourceRef source)
{
    /* Suspend one sender before posting. A newer request must still wake
     * the consumer, and a late return must not poison the next batch. */
    if (stall)
    {
        dispatch_semaphore_signal(parked);
        dispatch_semaphore_wait(proceed, DISPATCH_TIME_FOREVER);
    }
    __atomic_add_fetch(&signals, 1, __ATOMIC_RELAXED);
    CFRunLoopSourceSignal(source);
}

@interface WineApplicationController : NSObject {
@public
    FIELDS
}
+ (instancetype)sharedController;
@end
@implementation WineApplicationController
+ (instancetype)sharedController
{
    static WineApplicationController *owner;
    if (!owner)
    {
        owner = [self new];
        [owner setup];
    }
    return owner;
}
- (void)setup
{
    CFRunLoopSourceContext context = {.perform = PerformRequest};
    requestSource = CFRunLoopSourceCreate(NULL, 0, &context);
    CFRunLoopAddSource(CFRunLoopGetMain(), requestSource, kCFRunLoopDefaultMode);
    INITIALIZE
}
#define CFRunLoopSourceSignal signalRequest
FUNCTIONS
@end

GEOMETRY

static void drain(void)
{
    assert(CFRunLoopRunInMode(kCFRunLoopDefaultMode, 1, true) == kCFRunLoopRunHandledSource);
}

static void burst(unsigned int size)
{
    __block unsigned int seen = 0;
    const unsigned int rounds = 1 + 65535 / size;
    signals = 0;
    uint64_t start = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
    for (unsigned int pass = 0; pass < rounds; ++pass)
    {
        for (unsigned int i = 0; i < size; ++i)
            OnMainThreadAsync(^{ assert(seen++ == i + pass * size); });
        drain();
        assert(seen == (pass + 1) * size);
    }
    double ns = (clock_gettime_nsec_np(CLOCK_UPTIME_RAW) - start) / (double)seen;
    printf("batch=%u requests=%u wakeups=%u ns_per_request=%.1f\n", size, seen, signals, ns);
}

int main(void)
{
    @autoreleasepool {
        [WineApplicationController sharedController];
        /* Cross the inline capacity, wrap the ring and drain from a nested
         * query while its original request is still on the call stack. */
        __block unsigned int seen = 0;
        OnMainThreadAsync(^{
            assert(seen++ == 0);
            OnMainThreadAsync(^{ assert(seen++ == 301); });
            drain();
            assert(seen == 302);
        });
        for (unsigned int i = 1; i <= 300; ++i)
            OnMainThreadAsync(^{ assert(seen++ == i); });
        drain();
        assert(seen == 302);
        burst(1);
        burst(16);
        burst(512);

        enum { senders = 4, each = 4096 };
        static unsigned int counts[senders];
        seen = 0;
        dispatch_group_t jobs = dispatch_group_create();
        for (unsigned int i = 0; i < senders; ++i)
            dispatch_group_async(jobs, dispatch_get_global_queue(0, 0), ^{
                for (unsigned int j = 0; j < each; ++j)
                    OnMainThreadAsync(^{ assert(counts[i]++ == j); seen++; });
            });
        while (seen < senders * each) drain();
        assert(dispatch_group_wait(jobs, dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC)) == 0);
        dispatch_release(jobs);
        assert(seen == senders * each);
        /* Concurrent senders can leave a completed wake in the run loop. */
        while (CFRunLoopRunInMode(kCFRunLoopDefaultMode, 0, true) == kCFRunLoopRunHandledSource) {}
        parked = dispatch_semaphore_create(0);
        proceed = dispatch_semaphore_create(0);
        jobs = dispatch_group_create();
        seen = 0;
        dispatch_group_async(jobs, dispatch_get_global_queue(0, 0), ^{
            stall = 1;
            OnMainThreadAsync(^{ assert(seen++ == 0); });
            stall = 0;
        });
        assert(!dispatch_semaphore_wait(parked, dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC)));
        OnMainThreadAsync(^{ assert(seen++ == 1); });
        drain();
        assert(seen == 2);
        dispatch_semaphore_signal(proceed);
        assert(!dispatch_group_wait(jobs, dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC)));
        drain();
        OnMainThreadAsync(^{ assert(seen++ == 2); });
        drain();
        assert(seen == 3);
        dispatch_release(jobs);
        dispatch_release(parked);
        dispatch_release(proceed);
        CHECKS
    }
}
"""

PERIOD = r"""
unsigned int stable = 0, requests = 0;
uint64_t previous = 0, deadline = 0;
for (uint64_t i = 0; i < 7200; ++i)
{
    uint64_t now = i * 1000000000 / 120;
    if (now < deadline) continue;
    deadline = now + geometry_period(&stable, previous, previous+1, previous!=0, true, now, deadline);
    previous++;
    requests++;
}
assert(requests <= 35 && stable == 4);
assert(geometry_period(&stable, 4, 6, true, true, deadline, deadline) == 125000000);
assert(!stable);
stable = 3;
assert(geometry_period(&stable, 6, 7, true, false, deadline, deadline) == 125000000);
stable = 3;
assert(geometry_period(&stable, 7, 7, false, true, deadline, deadline) == 125000000);
stable = 4;
assert(geometry_period(&stable, 7, 8, true, true, deadline+2000000000, deadline) == 125000000);
printf("stable_layout_requests=%u over 7200 simulated frames\n", requests);
"""


def check(src):
    driver = src / "dlls/winemac.drv"
    m = (driver / "cocoa_app.m").read_text()
    h = (driver / "cocoa_app.h").read_text()
    metal = (driver / "d3dmetal_objc.m").read_text()
    start = m.index("static void PerformRequest(void *info)\n{")
    fields = h[h.index("CFRunLoopSourceRef requestSource;"):h.index("NSMutableArray* eventQueues;")]
    start_init = m.index("requestLock = ") if "requestRing" in h else m.index("requests =  [[")
    init = m[start_init:m.index("eventQueues =", start_init)]
    geom = ""
    if "static uint64_t geometry_period(" in metal:
        pos = metal.index("static uint64_t geometry_period(")
        geom = metal[pos:metal.index("\n}", pos) + 2]
    program = (PROGRAM.replace("FIELDS", fields).replace("INITIALIZE", init)
               .replace("FUNCTIONS", m[start:m.index("\n@end", start)])
               .replace("GEOMETRY", geom).replace("CHECKS", PERIOD if geom else ""))
    with tempfile.TemporaryDirectory() as temp:
        exe = Path(temp) / "driver"
        src = exe.with_suffix(".m")
        src.write_text(program)
        subprocess.run(["/usr/bin/clang", "-arch", "x86_64", "-O2", "-Wall", "-Werror", "-fno-objc-arc",
                        "-framework", "Foundation", src, "-o", exe], check=True)
        subprocess.run([exe], check=True, timeout=15)


if __name__ == "__main__":
    check(Path(sys.argv[1]))
