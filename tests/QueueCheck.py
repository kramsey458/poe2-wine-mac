"""Exercise the assembled Wine queue method with a slow consumer, without a display."""

import subprocess
import sys
import tempfile
from pathlib import Path

# Compile the method itself with only the event fields it uses. No game, pipe or
# WindowServer connection is needed. A retry should still signal the consumer.
FIXTURE = r"""
#import <Foundation/Foundation.h>
#include <assert.h>

enum { RESIZE, CLIENT_SURFACE_PRESENTED };
typedef uint64_t macdrv_event_mask;
static inline macdrv_event_mask event_mask_for_type(int type) { return (uint64_t)1 << type; }
typedef struct {
    int type, deliver;
    int window;
    struct { uint64_t geometry_ticket, metal_layer; } client_surface_presented;
} macdrv_event;

@interface MacDrvEvent : NSObject {
@public
    macdrv_event *event, state;
}
@end
@implementation MacDrvEvent
@end

static MacDrvEvent *item(int window, int layer, int ticket)
{
    MacDrvEvent *item = [MacDrvEvent new];
    item->event = &item->state;
    item->state.type = layer ? CLIENT_SURFACE_PRESENTED : RESIZE;
    item->state.deliver = 1;
    item->state.window = window;
    item->state.client_surface_presented.geometry_ticket = ticket;
    item->state.client_surface_presented.metal_layer = layer;
    return item;
}

@interface WineEventQueue : NSObject {
@public
    NSMutableArray *events;
    NSLock *eventsLock;
    BOOL mayExpire;
    macdrv_event_mask pendingTypes;
    int signals;
}
@end
@implementation WineEventQueue
- (void) signalEventLocked { signals++; }
QUEUE_METHOD
@end

int main(void)
{
    @autoreleasepool {
        WineEventQueue *q = [WineEventQueue new];
        q->events = [NSMutableArray new];
        q->eventsLock = [NSLock new];
        MacDrvEvent *resize = item(1, 0, 0), *first = item(1, 1, 1);
        [q postEventObject:resize];
        [q postEventObject:first];
        for (int step = 0; step < 2; ++step) {
            [q postEventObject:resize];
            [q postEventObject:item(1, 1, 1)];
            assert(q->events.count == 3);
            assert(q->events[0] == (step ? first : resize));
            [q->events removeObjectAtIndex:0];
        }
        assert(q->signals == 6);
        [q->events removeAllObjects];

        MacDrvEvent *expired = item(2, 2, 1), *newer = item(1, 1, 2);
        MacDrvEvent *layer = item(1, 2, 1), *window = item(2, 1, 1), *legacy = item(1, 1, 0);
        [q postEventObject:expired];
        expired->state.deliver = 0;
        for (MacDrvEvent *event in @[first, resize, layer, window, legacy, newer, legacy])
            [q postEventObject:event];
        NSArray *expected = @[resize, layer, window, legacy, newer, legacy];
        assert([q->events isEqualToArray:expected]);
    }
}
"""


def check(wine):
    code = (wine / "dlls/winemac.drv/cocoa_event.m").read_text()
    start = code.index("    - (void) postEventObject:")
    end = code.index("    - (void) postEvent:", start)
    with tempfile.TemporaryDirectory() as temp:
        exe = Path(temp) / "queue"
        src = exe.with_suffix(".m")
        src.write_text(FIXTURE.replace("QUEUE_METHOD", code[start:end]))
        subprocess.run(["/usr/bin/clang", "-fobjc-arc", "-O2", "-Wall", "-Werror",
                        "-framework", "Foundation", src, "-o", exe], check=True)
        subprocess.run([exe], check=True)
    print("Queue order, retry, resize and layer separation passed.")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Pass the path to the assembled Wine source tree.")
    check(Path(sys.argv[1]))
