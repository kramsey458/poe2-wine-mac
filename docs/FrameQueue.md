# Wine window and input queues

Wine 0.6.0 cuts the work needed to deliver bursts of window and input events. The change runs in Wine's macOS driver. It leaves the game's resolution, shaders, drawing commands and display settings alone.

## Full-screen startup in 0.6.2

The first frame can arrive while macOS still gives keyboard focus to the launcher. Previously, if Wine's first one-second timer fired during that handoff, the game stayed windowed for the rest of the session.

The driver still tries to enter full screen on the first displayed frame. If a frame drops, the one-second timer can do the same job. The first two timer ticks now leave an ineligible window alone. On the third tick, a visible window that still lacks focus stays windowed. A hidden view keeps its existing eight-tick limit. No retry activates an application or keeps a discarded view alive.

With tracing enabled, a fallback records whether the app was active, the window had focus, it was on the current Space, and it was being resized. This helps distinguish startup timing from an intentional switch to another app.

## Where the time went

Each ordinary mouse or window event used to scan every waiting event to prune expired work. The new queue remembers when an event can expire and when a presentation can replace another one. Ordinary input can append directly. It keeps its order, including repeated input. One readable byte tells the server that work is available. The driver consumes that byte under the queue lock and tracks the types left behind when a caller asks for a subset of events.

A synchronous reply from AppKit wakes the requesting thread through its own kqueue. It uses a pipe if the private wake is unavailable. The caller can still answer nested queries while waiting. Requests going the other way use a 64-slot FIFO with overflow storage. Only a completed wake can cover later sends. A nested run loop starts a fresh wake cycle.

Full-screen Metal layout checks back off from 125 ms to two seconds only after timely acknowledgements from an active window. Each drawable still checks the layout revision. Hiding a view, changing Space, moving the window or changing its scale interrupts reuse. The old engine remains eligible for rollback.

## Recovery in 0.6.1

A window callback can ask for input while Wine is still handling an earlier request. If it consumes the queue notification for a different event, the next key may wait until another event arrives. Wine now restores one outstanding wake when returning from a filtered dispatch and before answering a query that may itself pump messages. The query waiter can still block on its own reply.

When the game creates a replacement Metal layer, an older frame may already be in the queue. Wine checks the window handle, layer identity and registered surface again under the window lock before it changes the view. A child window can change parents without taking ownership of the parent's full-screen Space. If the replacement disappears, a surviving layer can resume presenting.

The driver fixtures reproduced three missed wakeups on 0.6.0 and retained one notification in each case on 0.6.1. The surface fixtures passed 24 of 24 cases, up from 11 of 24. They exercise the driver callbacks with stand-ins for the window system. A separate Windows application sent 256 requests through the built Wine driver and received 256 callbacks.

## Measurements

One Apple M5 Pro run used the x86-64 driver methods under Rosetta and an intentionally stalled consumer. Time covers creating and posting events. It excludes draining the queue, the game's work and hardware input latency.

| Ordinary events in a burst | 0.5.0 time | 0.6.0 time | Bytes waiting in the pipe |
| ---: | ---: | ---: | ---: |
| 256 | 0.226 ms | 0.019 ms | 256 → 1 |
| 1,024 | 1.89 ms | 0.066 ms | 1,024 → 1 |
| 4,096 | 24.33 ms | 0.259 ms | 4,096 → 1 |

The 4,096-event case is a stress test. A game with an empty queue has no backlog to save. In a separate run-loop fixture, 65,536 requests sent in batches of 16 issued 4,096 wake calls, down from 65,536. Sending one request per drain still issued one wake per request. Simulating 7,200 stationary frames at 120 Hz produced 34 layout requests. None of these counts measures rendered FPS.

## Reproduce

Run these from the repository root on the build Mac. Set `WINE_SRC` to the assembled Wine source directory containing `dlls/winemac.drv`. The fixtures extract and compile the actual driver methods. They use a local pipe, kqueue and CFRunLoop without opening a window or signing in.

```sh
/usr/bin/python3 -IB tests/QueueCheck.py "$WINE_SRC"
/usr/bin/python3 -IB tests/DriverReplyCheck.py "$WINE_SRC"
/usr/bin/python3 -IB tests/FrameQueueCheck.py "$WINE_SRC"
/usr/bin/python3 -IB tests/SurfaceOwnerCheck.py "$WINE_SRC"
/usr/bin/python3 -IB tests/SurfacePostCheck.py "$WINE_SRC"
/usr/bin/python3 -IB tests/GameSpaceCheck.py "$WINE_SRC"
```

Use DriverReplyCheck and FrameQueueCheck with the 0.5.0 tree for the original throughput baseline. Use the 0.6.0 source tree to reproduce the missed notifications and surface races. The checks cover competing senders, a suspended sender, FIFO overflow, query reentry, masked input, single-delivery events and missed confirmations.
