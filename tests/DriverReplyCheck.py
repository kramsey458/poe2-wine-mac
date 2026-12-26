"""Exercise real macdrv pipes, replies and event ordering without a game."""

from pathlib import Path
import subprocess
import sys
import tempfile


PROGRAM = r"""
#import <Foundation/Foundation.h>
#include <assert.h>
#include <sys/event.h>
#include <sys/ioctl.h>
#include <fcntl.h>
#include <unistd.h>
#include <time.h>

#define ERR(...) abort()
#define InterlockedDecrementNoFence(v) __atomic_sub_fetch(v,1,__ATOMIC_RELAXED)
enum { MOTION, CLIENT_SURFACE_PRESENTED, QUERY_EVENT };
typedef uint64_t macdrv_event_mask;
static inline uint64_t event_mask_for_type(int type) { return 1ull << type; }
typedef struct {
    int type, deliver, window;
    struct { uint64_t geometry_ticket, metal_layer; } client_surface_presented;
} macdrv_event;
typedef void (*macdrv_event_handler)(const macdrv_event *);
@interface MacDrvEvent : NSObject {
@public
    macdrv_event *event, storage;
}
@end
@implementation MacDrvEvent
@end
static MacDrvEvent *item(int type, int seq)
{
    MacDrvEvent *m = [[MacDrvEvent new] autorelease];
    m->event = &m->storage;
    m->storage = (macdrv_event){type, INT_MAX, seq};
    return m;
}
static NSString *WineEventQueueThreadDictionaryKey = @"queue";
static dispatch_queue_t worker;
static BOOL immediate;
static void OnMainThreadAsync(dispatch_block_t block)
{
    if (immediate) block();
    else dispatch_async(worker, block);
}

@interface WineEventQueue : NSObject {
    NSMutableArray *events;
    NSLock *eventsLock;
    int fds[2], kq;
    macdrv_event_handler event_handler;
}
@end
INIT
- (void)dealloc
{
    [events release];
    [eventsLock release];
    close(kq);
    close(fds[0]);
    close(fds[1]);
    [super dealloc];
}
POST
GET
WAIT
- (int)bytes
{
    int bytes = -1;
    assert(!ioctl(fds[0], FIONREAD, &bytes));
    return bytes;
}
EXTRA
@end

static dispatch_semaphore_t reply;
static unsigned int queries;
static void answer(const macdrv_event *event)
{
    assert(event->type == QUERY_EVENT);
    queries++;
    dispatch_semaphore_signal(reply);
}

static void burst(WineEventQueue *q, int count)
{
    @autoreleasepool {
        uint64_t start = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
        for (int i = 0; i < count; ++i) [q postEventObject:item(MOTION,i)];
        double ns = (double)(clock_gettime_nsec_np(CLOCK_UPTIME_RAW)-start) / count;
        int bytes = [q bytes];
        assert(bytes > 0);
        if (MODERN) assert(bytes == 1);
        printf("events=%d pipe_bytes=%d post_ns=%.1f\n", count, bytes, ns);
        assert(![q getEventMatchingMask:event_mask_for_type(QUERY_EVENT)]);
        assert([q bytes] == 0);
        for (int i = 0; i < count; ++i) {
            MacDrvEvent *m = [q getEventMatchingMask:event_mask_for_type(MOTION)];
            assert(m && m->event->window == i);
        }
        assert(![q getEventMatchingMask:~0ull]);
    }
}

int main(void)
{
    @autoreleasepool {
        worker = dispatch_queue_create("test.replies", DISPATCH_QUEUE_SERIAL);
        reply = dispatch_semaphore_create(0);
        __block int result = 0;
        OnMainThread(^{ result = 1; });
        assert(result == 1); // No event queue, uses a semaphore.
        WineEventQueue *q = [[WineEventQueue alloc] initWithEventHandler:answer];
        assert(q);
        NSMutableDictionary *dict = [[NSThread currentThread] threadDictionary];
        dict[WineEventQueueThreadDictionaryKey] = q;
        @autoreleasepool {
            [q postEventObject:item(MOTION,0)];
            assert([q getEventMatchingMask:~0ull]);
        }
        for (int i = 16; i <= 4096; i *= 4) burst(q,i);
        MacDrvEvent *once = item(MOTION, 56);
        once->event->deliver = 1;
        [q postEventObject:once];
        [q postEventObject:item(MOTION,57)];
        once->event->deliver = 0; // Another Wine queue won the shared event.
        [q postEventObject:item(MOTION,58)];
        assert([q getEventMatchingMask:~0ull]->event->window == 57);
        assert([q getEventMatchingMask:~0ull]->event->window == 58);
        assert(![q getEventMatchingMask:~0ull]);
        [q postEventObject:item(MOTION,61)];
        [q postEventObject:item(QUERY_EVENT,62)];
        [q discardEventsPassingTest:^BOOL(macdrv_event *item){ return item->window == 62; }];
        assert(![q getEventMatchingMask:event_mask_for_type(QUERY_EVENT)]);
        assert([q getEventMatchingMask:event_mask_for_type(MOTION)]->event->window == 61);
        assert(![q getEventMatchingMask:~0ull]);

        for (int run = 0; run < 2; ++run) {
            immediate = run == 0;
            for (int i = 0; i < 2048; ++i) {
                OnMainThread(^{ result = i; });
                assert(result == i);
            }
            dispatch_sync(worker, ^{});
            printf("%s replies=2048 pipe_bytes=%d\n", immediate ? "inline" : "async", [q bytes]);
            if (MODERN) assert([q bytes] == 0);
            assert(![q getEventMatchingMask:~0ull]);
        }
        /* The UI thread waits for a query response while a normal event is
         * pending. The sync caller must handle the query and preserve input. */
        [q postEventObject:item(MOTION, 77)];
        OnMainThread(^{
            @autoreleasepool {
                [q postEventObject:item(QUERY_EVENT, 88)];
                assert(!dispatch_semaphore_wait(reply, dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC)));
            }
        });
        dispatch_sync(worker, ^{});
        assert(queries == 1 && [q bytes] == 1);
        assert([q getEventMatchingMask:~0ull]->event->window == 77);
        assert(![q getEventMatchingMask:~0ull]);
        FALLBACK
        [dict removeObjectForKey:WineEventQueueThreadDictionaryKey];
        [q release];
        dispatch_release(reply);
        dispatch_release(worker);
        puts("PASS order, masked input, synchronous reply and query");
    }
}
"""

FALLBACK = r"""
        [q usePipe];
        OnMainThread(^{ usleep(10000); result = 42; });
        dispatch_sync(worker, ^{});
        assert(result == 42 && [q bytes] == 1);
        assert(![q getEventMatchingMask:~0ull]);
"""


def check(root):
    source = (root / "dlls/winemac.drv/cocoa_event.m").read_text()

    def between(start, stop):
        index = source.index(start)
        return source[index:source.index(stop, index)]

    new = "EVFILT_USER" in source
    parts = dict(
        INIT=between("@implementation WineEventQueue", "    - (void) dealloc"),
        POST=between("    - (void) signalEvent", "    - (void) postEvent:"),
        GET=between("    - (MacDrvEvent*) getEventMatchingMask:", "    - (void) discardEventsMatchingMask:"),
        WAIT=between("void OnMainThread(dispatch_block_t block)", "/*******"),
        EXTRA="- (void)usePipe { assert(privateReplies); privateReplies = NO; }" if new else "",
        FALLBACK=FALLBACK if new else "",
        MODERN=str(int(new)),
    )
    program = PROGRAM
    for key, value in parts.items():
        program = program.replace("\n" + key + "\n", "\n" + value + "\n") if key not in (
            "FALLBACK", "MODERN") else program.replace(key, value)
    with tempfile.TemporaryDirectory() as temp:
        exe = Path(temp) / "reply"
        src = exe.with_suffix(".m")
        src.write_text(program)
        subprocess.run(["/usr/bin/clang", "-arch", "x86_64", "-O2", "-Wall", "-Werror", "-fno-objc-arc",
                        "-framework", "Foundation", src, "-o", exe], check=True)
        subprocess.run([exe], check=True, timeout=12)


if __name__ == "__main__":
    check(Path(sys.argv[1]))
