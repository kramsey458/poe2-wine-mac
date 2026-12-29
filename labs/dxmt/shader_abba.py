#!/usr/bin/env python3
"""Compare the two versions of the shaders within one recording made with --option shader-abba=PATCH.

The renderer switches between them every few frames: 11 without the patch, 22 with it, 11 without. A fight changes within a
second, so each comparison uses two neighbouring blocks of 11, and the two orders alternate. The game has a rhythm of 16 frames of
its own, and blocks of 12 come too close to it. The first two frames of a block and
the last one do not count, because their GPU work can overlap the block next to them. The range comes from drawing whole pairs of
blocks again, never single frames, which are not independent.

The vertices of a frame can run beside the last pixels of the frame before. Adding up what the GPU did for each frame would count
that time twice, and it comes and goes without any change of the work. So a frame counts from the last pixel of the frame before.

The same blocks also get false labels. Then each comparison is between two blocks with the same version, so it must find nothing.
In recordings without any difference these ranges still miss zero by a few hundredths of a ms more often than they should. So one
recording never shows less than LEAST, whatever its range says.
"""
import argparse
import json
import math
from pathlib import Path
import statistics
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import abba
import passes

BLOCK, CYCLE = 11, 44
LEAD, TAIL = 2, 1  # Frames at the start and at the end of a block that do not count.
LEVEL = .9
HEAVY = 13.   # ms of GPU time
PAIRS = 20    # Fewer say too little about their own spread.
WHOLE = 6     # Frames that a block must have left, of 8.
LEAST = .04, .2  # ms that one recording can show at best, for all frames and for heavy ones. The second also counts if most are heavy.
POWER = 1.645 + .84  # Standard errors that a real change needs to show in four of five recordings.
UNKNOWN = passes.PAUSED | passes.LIMIT | passes.GPU_ERROR | passes.NO_BUFFER | passes.UNFINISHED | passes.TESTED


def second(present):
    """The driver's own rule, ShaderAbba::second in patch 82. present counts from 0."""
    return bool((present // BLOCK + 1) & 2)


def line_up(frames):
    """(how far the driver's count of presents is from the recorder's, frames marked, frames with both versions)"""
    marks = {f.head.ticket: passes.version(f.head) for f in frames}
    both = sum(v == "both" for v in marks.values())
    marks = {n: v for n, v in marks.items() if v in (False, True)}
    if len(marks) < CYCLE:
        raise ValueError("Hardly any frame says which version it used. Record with --option shader-abba=PATCH.")
    agree = lambda shift: sum(second(n - 1 + shift) == v for n, v in marks.items()) / len(marks)
    shift = max(range(CYCLE), key=lambda s: (agree(s), -s))
    if agree(shift) < .98:
        raise ValueError(f"Only {agree(shift):.0%} of the frames follow the order of patch 82. Choose a range without a loading screen.")
    if both > .02 * len(marks):
        raise ValueError(f"{both} frames used both versions. Another queue draws as well, so this recording proves nothing.")
    return shift, len(marks), both


def cost(head, prior):
    """ms of GPU time that this frame added, or None. A wait for the CPU does not count, neither before the frame nor within it."""
    if prior is None or prior.ticket != head.ticket - 1 or (head.flags | prior.flags) & UNKNOWN or not head.busy or not prior.last:
        return None
    ms = min(head.busy, head.last - max(head.first, prior.last)) / 1e6
    return ms if ms > 0 else None


def blocks(frames, shift, marked=True):
    """GPU times of the frames that count, by block."""
    out, prior = {}, None
    for f in frames:
        at, ms, prior = f.head.ticket - 1 + shift, cost(f.head, prior), f.head
        if LEAD <= at % BLOCK < BLOCK - TAIL and ms and (not marked or passes.version(f.head) == second(at)):
            out.setdefault(at // BLOCK, []).append(ms)
    return {n: v for n, v in out.items() if len(v) >= WHOLE}


def pairs(found, fake=False):
    """[(off, on)], the frames of two neighbours that differ. With fake labels each block counts as the one after it."""
    out = []
    for n in sorted(found):
        if n % 2 == fake and n + 1 in found:
            a, b = found[n], found[n + 1]
            out.append((b, a) if second((n + fake) * BLOCK) else (a, b))
    return out


def summary(sides, least):
    """What the frames of both sides took, and the range of the difference. least is the smallest one that counts."""
    if len(sides) < PAIRS:
        return dict(pairs=len(sides))
    change, low, high = abba.interval([statistics.fmean(on) - statistics.fmean(off) for off, on in sides], LEVEL, 2000)
    out = dict(pairs=len(sides), change=change, low=low, high=high)
    for name, k in (("off", 0), ("on", 1)):
        values = sorted(v for pair in sides for v in pair[k])
        out[name] = dict(frames=len(values), mean=statistics.fmean(statistics.fmean(pair[k]) for pair in sides),
                         p50=passes.quantile(values, .5), p95=passes.quantile(values, .95))
    spread = statistics.stdev([statistics.fmean(on) - statistics.fmean(off) for off, on in sides])
    return dict(out, least=least, limit=max(least, POWER * spread / math.sqrt(len(sides))))


def heavy(sides, limit):
    """Both versions together decide, so that neither can choose its own moments."""
    return [(a, b) for a, b in sides if (statistics.fmean(a) + statistics.fmean(b)) / 2 >= limit]


def collect(path, spans, pretend):
    """Only the numbers of one recording, so that the next one finds the memory free."""
    capture = passes.read(path)
    frames = sorted({f.head.ticket: f for s in spans for f in passes.pick(capture, s)}.values(), key=lambda f: f.head.ticket)
    if pretend and any(passes.version(f.head) is not None for f in frames):
        raise ValueError("This recording has two versions. Leave out --pretend.")
    shift, marked, both = (0, 0, 0) if pretend else line_up(frames)
    found = blocks(frames, shift, not pretend)
    return dict(file=Path(path).name, frames=len(frames), marked=marked, both=both, shift=shift), pairs(found), pairs(found, True)


def compare(parts, limit=HEAVY):
    real, fake = ([x for part in parts for x in part[k]] for k in (1, 2))
    # A range that holds little but a fight is as restless as the heavy moments alone.
    fight = 2 * len(heavy(real, limit)) > len(real)
    least = [ms / math.sqrt(len(parts)) for ms in (LEAST[fight], LEAST[1])]
    return dict(files=[part[0] for part in parts], heavy_ms=limit, least=least, rows=[
        dict(name=name, fake=label, **summary(some, ms)) for label, sides in ((False, real), (True, fake))
        for name, some, ms in (("all frames", sides, least[0]), (f"heavy, {limit:g} ms or more", heavy(sides, limit), least[1]))])


def words(r, pretend=False):
    out = []
    for x in r["rows"]:
        title = x["name"][0].upper() + x["name"][1:]
        if "change" not in x:
            if not x["fake"]:
                out.append(f"{title}: only {x['pairs']} pairs of blocks, and {PAIRS} are the least.")
            continue
        beyond = x["high"] < 0 or x["low"] > 0
        seen = beyond and abs(x["change"]) >= x["least"] and ("faster" if x["change"] < 0 else "slower")
        if x["fake"] or pretend:
            if seen:
                out.append(f"CAUTION, {x['name']}: false labels show a difference too ({x['low']:+.2f} to {x['high']:+.2f} ms). One recording in ten does that by chance. "
                           "Record again before you believe a number of the same size.")
        elif seen:
            out.append(f"{title}: {seen} with the patch, by {abs(x['change']):.2f} ms or {abs(x['change']) / x['off']['mean']:.1%} "
                       f"({LEVEL:.0%} range {x['low']:+.2f} to {x['high']:+.2f}).")
        elif beyond:
            out.append(f"{title}: a difference is NOT SHOWN. {x['change']:+.3f} ms is below {x['least']:.2f} ms, the least that counts here, whatever its range says.")
        else:
            out.append(f"{title}: no difference SEEN, which is not the same as none. It lies between {x['low']:+.2f} and {x['high']:+.2f} ms. "
                       f"A change of {x['limit']:.2f} ms would have shown in four of five recordings.")
    return out


def show(r, say=print, pretend=False):
    for f in r["files"]:
        say(f"{f['file']}: {f['frames']} frames" + ("" if pretend else f", {f['marked']} say which version they used, {f['both']} used both")
            + (f", count shifted by {f['shift']}" if f["shift"] else "") + ".")
    say(f"\n{'GPU ms a frame':34} {'off':>7} {'on':>7} {'on - off':>9}   {LEVEL:.0%} range        {'detects':>7} {'pairs':>5} | p50 off, on   | p95 off, on")
    for x in r["rows"]:
        title = ("false labels, " if x["fake"] else "") + x["name"]
        if "change" not in x:
            say(f"{title:34} too few pairs of blocks ({x['pairs']})")
            continue
        a, b = x["off"], x["on"]
        say(f"{title:34} {a['mean']:7.3f} {b['mean']:7.3f} {x['change']:+9.3f}   {x['low']:+.3f} to {x['high']:+.3f} {x['limit']:7.3f} {x['pairs']:5} | "
            f"{a['p50']:6.2f} {b['p50']:6.2f} | {a['p95']:6.2f} {b['p95']:6.2f}")
    say(f"\nNot shown: anything below {r['least'][0]:.2f} ms for all frames and {r['least'][1]:.2f} ms for heavy ones ({len(r['files'])} recording{'s' * (len(r['files']) > 1)}).")
    for line in words(r, pretend):
        say(line)


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("capture", type=Path, nargs="+", help="recordings of the same patch, read one after the other and counted together")
    p.add_argument("--range", action="append", default=[], help="only this part, repeatable: seconds a:b after the first present, tickets ta:tb, or local time HH:MM:SS-HH:MM:SS")
    p.add_argument("--heavy", type=float, default=HEAVY, help=f"GPU time that makes a pair of blocks heavy, default {HEAVY:g} ms")
    p.add_argument("--pretend", action="store_true", help="take a recording without two versions and label it by the rule alone. This must find nothing")
    p.add_argument("--json", type=Path, help="also write the numbers to a new file")
    a = p.parse_args()
    try:
        r = compare([collect(path, a.range or ["0:"], a.pretend) for path in a.capture], a.heavy)
        show(r, pretend=a.pretend)
        if a.json:
            with open(a.json, "x") as f:
                json.dump(r, f, indent=1)
    except (OSError, ValueError) as e:
        sys.exit(f"shader_abba.py: {e}")


if __name__ == "__main__":
    main()
