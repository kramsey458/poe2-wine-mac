#!/usr/bin/env python3
"""Show how much of the memory that appears in each long pause DXMT itself created.

Reads the file that DXMT_LAB_STALLS writes, like freezes.py. The recorder notes the size of every heap and committed
buffer of 16 MiB or more. For smaller pieces, textures and placed resources it only has the number and the time of the
calls. That time still sets a limit. macOS provides the memory of a new Metal allocation while DXMT registers it, which
takes at least CHEAPEST for each MiB, so the time spent registering cannot have paid for more than that.
"""
import argparse
from collections import Counter, namedtuple
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import freezes

MIB = 1 << 20
MAPPED = 1 << 63       # the CPU can write this memory: upload and readback
CHEAPEST = .025        # ms for each MiB. The lowest price that a fixture has shown, on a Mac with free memory
UNSEEN = .1            # ms. A thread's calls of one kind in one frame are not recorded below this
CALLS = "api_resource api_heap buffer texture heap residency release".split()
Share = namedtuple("Share", "gap at frame faults footprint pageins plain mapped pieces threads calls ms limit waiting")


def pieces(recording):
    """Every heap and committed buffer with a known size, by the time it was ready: (end, thread, bytes, mapped)."""
    return sorted((n.end, n.thread, n.detail & ~MAPPED, bool(n.detail & MAPPED)) for notes in recording.threads.values() for n in notes
                  if n.type == freezes.CALL and freezes.kind(n) in ("api_resource", "api_heap") and n.detail)


def share(recording, made, p, c):
    """What the process gained between two presents, and what DXMT made in that time."""
    inside = [x for x in made if p.request < x[0] <= c.request]
    calls, ms, threads, awake = Counter(), Counter(), set(), 0
    for (thread, frame), notes in recording.sums.items():
        if p.ticket < frame <= c.ticket:
            awake += 1
            for n in notes:
                if n.kind != 255 and freezes.kind(n) in CALLS:
                    calls[freezes.kind(n)] += n.detail
                    ms[freezes.kind(n)] += n.self / freezes.MS
                    threads.add(thread)
    size = lambda rows, mapped: sum(x[2] for x in rows if x[3] == mapped) / MIB
    return Share((c.shown - p.shown) / freezes.MS, p.request, c.ticket, (c.faults - p.faults) & 0xffffffff, c.footprint - p.footprint,
                 c.pageins - p.pageins, size(inside, False), size(inside, True), len(inside), sorted(threads | {x[1] for x in inside}), calls, ms,
                 (ms["residency"] + UNSEEN * awake) / CHEAPEST, size([x for x in made if x[0] <= p.request], True))


def shares(recording, over):
    made = pieces(recording)
    return [share(recording, made, p, c) for p, c in freezes.pairs(recording.frames) if c.shown - p.shown >= over * freezes.MS]


def line(recording, s):
    known = s.plain + s.mapped
    return (f"{s.gap:6.0f} ms at {recording.clock(s.at)} frame {s.frame:5}: process {s.footprint:+5} MiB, {s.faults:6} faults, {s.pageins:5} page-ins | "
            f"DXMT {known:4.0f} MiB in {s.pieces} known pieces ({s.mapped:.0f} mapped), {s.calls['api_resource']} resources, "
            f"{sum(s.ms.values()):.1f} ms on {len(s.threads)} threads, at most {max(known, s.limit):.0f} MiB | mapped before it {s.waiting:.0f} MiB")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("recording", type=Path, nargs="+")
    parser.add_argument("--over", type=float, default=100, metavar="MS", help="shortest pause to list (100)")
    a = parser.parse_args()
    for path in a.recording:
        try:
            recording = freezes.Recording(path)
        except (OSError, ValueError) as error:
            raise SystemExit(f"{path.name}: {error}")
        print(path.name)
        for s in shares(recording, a.over):
            print(" ", line(recording, s))


if __name__ == "__main__":
    main()
