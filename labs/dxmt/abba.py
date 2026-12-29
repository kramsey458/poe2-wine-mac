#!/usr/bin/env python3
"""Compare the off and on blocks of one recording made with an abba setting.

DXMT_LAB_LEAD=abba turns early vertex work off, on, on, off in blocks of 240
presents. Each comparison uses two neighbouring blocks around one switch, and
the order alternates, so slow drift cancels. The interval comes from the spread
between those pairs, never from single frames, which are not independent.
With --pacing it reads DXMT_LAB_FRESH_PACING=abba, and with --even
DXMT_LAB_EVEN_STARTS=abba. Both take the same turns.
"""
import argparse
import json
import math
from pathlib import Path
import random
import statistics
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import passes

BLOCK, CYCLE = 240, 960
SETTLE = 60     # Presents left out after every switch.
PAIRS = 5       # Fewer say too little about their own spread.
ON, OFF = .5, .1  # Share of passes with an early vertex stage that marks a frame as on or off.
UNKNOWN = passes.PAUSED | passes.LIMIT | passes.GPU_ERROR | passes.NO_BUFFER | passes.UNFINISHED | passes.TESTED
ROWS = (("gpu", "median", "GPU elapsed, median"), ("gpu", "mean", "GPU elapsed, mean"),
        ("interval", "mean", "Frame interval, mean"), ("interval", "median", "Frame interval, median"))

# The age of a frame counts from its first commands. The game started it a little earlier.
PACING = (("age", "median", "First command to screen, median"), ("age", "p95", "First command to screen, p95"),
          ("start", "p95", "Uneven starts, p95"), ("shown", "p95", "Uneven pictures, p95"), *ROWS[2:])
# The game sends its first commands early in some frames. The step back looks like a late start, but only presents tell.
EVEN = (("present", "p95", "Uneven presents, p95"), *PACING[2:4], PACING[0], *ROWS)


def switched_on(present):
    """The driver's own rule. present counts from 0."""
    return bool((present // BLOCK + 1) & 2)


def early_share(rows):
    """Share of drawing passes whose vertex stage began before all earlier pixels and compute of that queue ended.

    A clear has no vertex stage worth waiting for and always starts early, so it does not count.
    """
    ended, early, drawn = {}, 0, 0
    for r in rows:
        start, end = r.times[0], ended.get(r.queue, 0)
        if r.kind == 0 and r.draws and start and end:
            drawn += 1
            early += start < end
        ended[r.queue] = max(end, r.times[3])
    return early / drawn if drawn >= 10 else None


def find_blocks(frames):
    """How far the driver's count is from the recorder's, checked against the passes themselves."""
    seen = [(f.head.ticket - 1, s) for f in frames if f.kept and passes.complete(f.head)
            for s in [early_share(f.rows())] if s is not None]
    marks = [(n, s >= ON) for n, s in seen if s >= ON or s <= OFF]
    if len(marks) < 40:
        raise ValueError("Too few detailed frames to see the switch.")
    if len({on for _, on in marks}) < 2:
        raise ValueError(f"Early vertex work never changed (always {'on' if marks[0][1] else 'off'}). Was this launch recorded with --option lead-abba?")
    fit = lambda shift: sum(switched_on(n + shift) == on for n, on in marks) / len(marks)
    shift = 0
    if fit(0) < .98:  # Another count, for example after a second swap chain.
        best = max(map(fit, range(CYCLE)))
        near = [s for s in range(CYCLE) if fit(s) == best]
        shift = near[len(near) // 2]
    if fit(shift) < .95:
        raise ValueError(f"The blocks do not follow the switch. Only {fit(shift):.0%} of {len(marks)} detailed frames agree.")
    side = lambda want: statistics.median(s for n, s in seen if switched_on(n + shift) == want)
    return dict(shift=shift, agree=fit(shift), detailed=len(marks), unclear=len(seen) - len(marks), early_on=side(True), early_off=side(False))


def find_paced(frames):
    """The same for the wait after Present, checked against the age of the frames."""
    ages = [(f.head.ticket - 1, min((f.head.shown - f.head.begin) / 1e6, 100)) for f in frames if f.head.shown > f.head.begin > 0]
    if len(ages) < CYCLE:
        raise ValueError("Too few frames.")

    def gain(shift):
        sides = [], []
        for n, age in ages:
            sides[switched_on(n + shift)].append(age)
        return statistics.fmean(sides[0]) - statistics.fmean(sides[1]) if all(sides) else 0
    shift, first = 0, gain(0)
    best = max(range(0, CYCLE, 20), key=gain)
    if gain(best) > max(3, 2 * first):  # Another count, for example after a second swap chain.
        shift = best
    return dict(shift=shift, gain=gain(shift))


def find_held(frames):
    """The same for even starts, checked against the passes whose vertices waited for the pass eight places in front.

    A frame without the pass that starts the rule looks alike on both sides, so only frames with one can show a miss.
    """
    marks = [(f.head.ticket - 1, any(r.flags & passes.HELD for r in f.rows())) for f in frames if f.kept and passes.complete(f.head)]
    held = [n for n, on in marks if on]
    if len(frames) < CYCLE:
        raise ValueError("Too few frames. A shorter range can fit a wrong count of the presents.")
    if len(held) < 40:
        raise ValueError("Too few frames with held vertices. Does the scene have the pass that starts the rule, "
                         "and was this launch recorded with --option even-starts-abba?")
    fit = lambda shift: sum(switched_on(n + shift) for n in held) / len(held)
    best = fit(0)
    shift = 0
    if best < .98:
        best = max(map(fit, range(CYCLE)))
        near = [s for s in range(CYCLE) if fit(s) == best]
        shift = near[len(near) // 2]
    if best < .95:
        raise ValueError(f"The blocks do not follow the switch. Only {best:.0%} of {len(held)} frames with held vertices agree.")
    share = lambda want: statistics.fmean(on for n, on in marks if switched_on(n + shift) == want)
    if len({switched_on(n + shift) for n, _ in marks}) < 2:
        raise ValueError("This range holds one side of the switch only.")
    return dict(shift=shift, agree=best, detailed=len(marks), held_on=share(True), held_off=share(False))


def gather(frames, shift, settle=SETTLE):
    """{block number: {name: [ms]}} without the first presents after each switch."""
    out, prior, steps = {}, None, None
    for f in frames:
        h = f.head
        present = h.ticket - 1 + shift
        # A frame that was never displayed makes both intervals next to it longer. So can one that spent time on counting its pixels.
        hidden = h.flags & (passes.DROPPED | passes.TESTED)
        whole = prior and not hidden and prior.ticket + 1 == h.ticket and prior.shown and h.shown > prior.shown
        if present % BLOCK >= settle:
            b = out.setdefault(present // BLOCK, dict(gpu=[], interval=[], age=[], start=[], shown=[], present=[]))
            if h.first and h.last > h.first and not h.flags & UNKNOWN:
                b["gpu"].append((h.last - h.first) / 1e6)
            if whole:
                b["interval"].append((h.shown - prior.shown) / 1e6)
                b["age"].append((h.shown - h.begin) / 1e6)
            if whole and steps:  # How much one step differs from the one before.
                b["start"].append(abs(h.begin - prior.begin - steps[0]) / 1e6)
                b["shown"].append(abs(h.shown - prior.shown - steps[1]) / 1e6)
                b["present"].append(abs(h.request - prior.request - steps[2]) / 1e6)
        steps = (h.begin - prior.begin, h.shown - prior.shown, h.request - prior.request) if whole else None
        prior = None if hidden else h
    return out


def pairs(blocks, name, kind, settle=SETTLE, on=switched_on):
    """[(first present, off, on)] for neighbouring blocks that are both nearly complete."""
    out = []
    for b in sorted(blocks):
        if b % 2 or b + 1 not in blocks:
            continue  # 0|1 and 2|3 of each cycle hold the two switches with both sides present.
        sides = [blocks[x][name] for x in (b, b + 1)]
        if min(map(len, sides)) < .9 * (BLOCK - settle):
            continue
        a, c = (sorted(s)[int(.95 * len(s))] if kind == "p95" else getattr(statistics, kind)(s) for s in sides)
        out.append((b * BLOCK, c, a) if on(b * BLOCK) else (b * BLOCK, a, c))
    return out


def beta(a, b, x):
    """Regularized incomplete beta function, by its continued fraction."""
    if x <= 0 or x >= 1:
        return float(x >= 1)
    if x > (a + 1) / (a + b + 2):
        return 1 - beta(b, a, 1 - x)
    front = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1 - x)) / a
    f, c, d = 1., 1., 0.
    for i in range(300):
        m = i // 2
        n = 1. if not i else m * (b - m) * x / ((a + 2 * m - 1) * (a + 2 * m)) if i % 2 == 0 else -(a + m) * (a + b + m) * x / ((a + 2 * m) * (a + 2 * m + 1))
        d = 1 / (1 + n * d or 1e-30)
        c = 1 + n / c or 1e-30
        f *= c * d
        if abs(1 - c * d) < 1e-12:
            break
    return front * (f - 1)


def student(p, df):
    """Two-sided quantile: |t| stays below it with probability p."""
    low, high = 0., 1000.
    for _ in range(80):
        mid = (low + high) / 2
        low, high = (mid, high) if 1 - beta(df / 2, .5, df / (df + mid * mid)) < p else (low, mid)
    return low


def interval(values, level=.95, draws=4000, seed=1):
    """(mean, low, high): the wider side of a block bootstrap and of Student's t on the same pairs."""
    n, mean = len(values), statistics.fmean(values)
    half = student(level, n - 1) * statistics.stdev(values) / n ** .5
    rng = random.Random(seed)
    means = sorted(statistics.fmean(rng.choices(values, k=n)) for _ in range(draws))
    cut = int((1 - level) / 2 * draws)
    return mean, min(mean - half, means[cut]), max(mean + half, means[-1 - cut])


def compare(frames, settle=SETTLE, pacing=False, even=False):
    found = (find_held if even else find_paced if pacing else find_blocks)(frames)
    blocks = gather(frames, found["shift"], settle)
    out = []
    for name, kind, title in EVEN if even else PACING if pacing else ROWS:
        p = pairs(blocks, name, kind, settle)
        row = dict(title=title, pairs=len(p))
        if len(p) >= PAIRS:
            change, low, high = interval([on - off for _, off, on in p])
            row.update(off=statistics.fmean(x[1] for x in p), on=statistics.fmean(x[2] for x in p), change=change, low=low, high=high,
                       each=[dict(present=n, off=a, on=b) for n, a, b in p])
        out.append(row)
    if not any("change" in r for r in out):
        raise ValueError(f"Only {max(r['pairs'] for r in out)} complete pairs of blocks, and {PAIRS} are the least. "
                         "Stand still longer, or choose a longer range.")
    return dict(found, settle=settle, frames=len(frames), rows=out)


def show(r, out=sys.stdout):
    say = lambda s: print(s, file=out)
    shifted = f", count shifted by {r['shift']}" if r["shift"] else ""
    if "gain" in r:
        say(f"Wait after Present: frames of the on blocks are {r['gain']:.1f} ms younger on average{shifted}.")
    elif "held_on" in r:
        say(f"Held vertices: in {r['held_on']:.0%} of the detailed frames of on blocks, {r['held_off']:.0%} in off blocks{shifted}. "
            "Frames without the pass that starts the rule are alike on both sides.")
    else:
        say(f"Early vertex work: {r['early_on']:.0%} of the drawing passes in on blocks, {r['early_off']:.0%} in off blocks. "
            f"{r['agree']:.1%} of {r['detailed']} detailed frames match the blocks" + shifted +
            (f", {r['unclear']} unclear" if r["unclear"] else "") + ".")
    say(f"Left out {r['settle']} of {BLOCK} presents after each switch.\n")
    say(f"{'ms a frame':32} {'off':>8} {'on':>8} {'on - off':>9}   95 % interval       pairs")
    for x in r["rows"]:
        if "change" not in x:
            say(f"{x['title']:32} too few complete pairs ({x['pairs']})")
            continue
        clear = "" if x["low"] <= 0 <= x["high"] else "  clear"
        say(f"{x['title']:32} {x['off']:8.3f} {x['on']:8.3f} {x['change']:+9.3f}   {x['low']:+.3f} to {x['high']:+.3f}  {x['pairs']:5}{clear}")
    say("\nNegative means that on is faster, younger or more even. An interval across 0 shows no difference, not that there is none.")
    say("One launch and one scene. Repeat it before you trust a small number.")


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("capture", type=Path)
    p.add_argument("--range", default="0:", help="where you stood still: seconds a:b after the first present, tickets ta:tb, or local time HH:MM:SS-HH:MM:SS")
    p.add_argument("--settle", type=int, default=SETTLE, help=f"presents to leave out after each switch, default {SETTLE}")
    p.add_argument("--pacing", action="store_true", help="the recording was made with --option fresh-pacing-abba")
    p.add_argument("--even", action="store_true", help="the recording was made with --option even-starts-abba")
    p.add_argument("--json", type=Path, help="also write every pair to a new file")
    a = p.parse_args()
    try:
        if not 1 <= a.settle <= BLOCK // 2:
            raise ValueError(f"Leave out 1 to {BLOCK // 2} presents.")
        if a.pacing and a.even:
            raise ValueError("Choose --pacing or --even.")
        capture = passes.read(a.capture)
        r = compare(passes.pick(capture, a.range) if capture.frames else [], a.settle, a.pacing, a.even)
        show(r)
        if a.json:
            with open(a.json, "x") as f:
                json.dump(r, f, indent=1)
    except (OSError, ValueError) as e:
        sys.exit(f"abba.py: {e}")


if __name__ == "__main__":
    main()
