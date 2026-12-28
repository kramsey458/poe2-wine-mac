#!/usr/bin/env python3
"""Compare the off and on blocks of one recording made with an abba setting.

An abba setting is off, on, on, off in blocks of 240 presents. DXMT_LAB_LEAD
switches all early vertex work, DXMT_LAB_CLEAR_LEAD only that of passes behind
a clear. Each comparison uses two neighbouring blocks around one switch, and
the order alternates, so slow drift cancels. The interval comes from the spread
between those pairs, never from single frames, which are not independent.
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
UNKNOWN = passes.PAUSED | passes.LIMIT | passes.GPU_ERROR | passes.NO_BUFFER | passes.UNFINISHED
MEASURES = dict(mean=statistics.fmean, median=statistics.median, p95=lambda v: passes.quantile(sorted(v), .95),
                p99=lambda v: passes.quantile(sorted(v), .99))
ROWS = [(name, kind, f"{title}, {kind}") for name, title in (("gpu", "GPU elapsed"), ("interval", "Frame interval")) for kind in MEASURES]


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


def behind_clear(rows):
    """1 if the pass with the most draws right behind a clear began before all earlier pixels of that queue ended, else 0."""
    ended, cleared, most, early = {}, {}, 0, None
    for r in rows:
        drawing, start = r.kind == 0 and r.draws, r.times[0]
        if drawing and cleared.get(r.queue) and start and r.draws > most:
            most, early = r.draws, float(start < ended[r.queue])
        cleared[r.queue] = r.kind == 0 and not r.draws and not r.indirect
        ended[r.queue] = max(ended.get(r.queue, 0), r.times[3])
    return early


# What shows in the passes that a setting is on, and how to say it.
SWITCHES = {"lead-abba": (early_share, "Early vertex work", "of the drawing passes"),
            "clear-lead-abba": (behind_clear, "Early vertex work behind a clear", "of the largest passes behind a clear")}


def find_blocks(frames, option="lead-abba"):
    """How far the driver's count is from the recorder's, checked against the passes themselves."""
    mark, title, _ = SWITCHES[option]
    seen = [(f.head.ticket - 1, s) for f in frames if f.kept and passes.complete(f.head)
            for s in [mark(f.rows())] if s is not None]
    marks = [(n, s >= ON) for n, s in seen if s >= ON or s <= OFF]
    if len(marks) < 40:
        raise ValueError("Too few detailed frames to see the switch.")
    if len({on for _, on in marks}) < 2:
        raise ValueError(f"{title} never changed (always {'on' if marks[0][1] else 'off'}). Was this launch recorded with --option {option}?")
    fit = lambda shift: sum(switched_on(n + shift) == on for n, on in marks) / len(marks)
    shift = 0
    if fit(0) < .98:  # Another count, for example after a second swap chain.
        best = max(map(fit, range(CYCLE)))
        near = [s for s in range(CYCLE) if fit(s) == best]
        shift = near[len(near) // 2]
    if fit(shift) < .95:
        raise ValueError(f"The blocks do not follow the switch. Only {fit(shift):.0%} of {len(marks)} detailed frames agree.")
    side = lambda want: (statistics.median if option == "lead-abba" else statistics.fmean)([s for n, s in seen if switched_on(n + shift) == want])
    return dict(option=option, shift=shift, agree=fit(shift), detailed=len(marks), unclear=len(seen) - len(marks), early_on=side(True), early_off=side(False))


def gather(frames, shift, settle=SETTLE):
    """{block number: {name: [ms]}} without the first presents after each switch."""
    out, prior = {}, None
    for f in frames:
        h = f.head
        present = h.ticket - 1 + shift
        hidden = h.flags & passes.DROPPED  # Never displayed, so neither interval next to it is one frame long.
        whole = prior and not hidden and prior.ticket + 1 == h.ticket and prior.shown and h.shown > prior.shown
        if present % BLOCK >= settle:
            b = out.setdefault(present // BLOCK, dict(gpu=[], interval=[]))
            if h.first and h.last > h.first and not h.flags & UNKNOWN:
                b["gpu"].append((h.last - h.first) / 1e6)
            if whole:
                b["interval"].append((h.shown - prior.shown) / 1e6)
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
        a, c = map(MEASURES[kind], sides)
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


def compare(frames, settle=SETTLE, option="lead-abba"):
    found = find_blocks(frames, option)
    blocks = gather(frames, found["shift"], settle)
    out = []
    for name, kind, title in ROWS:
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
    _, title, share = SWITCHES[r["option"]]
    say(f"{title}: {r['early_on']:.0%} {share} in on blocks, {r['early_off']:.0%} in off blocks. "
        f"{r['agree']:.1%} of {r['detailed']} detailed frames match the blocks" + (f", count shifted by {r['shift']}" if r["shift"] else "") +
        (f", {r['unclear']} unclear" if r["unclear"] else "") + ".")
    say(f"Left out {r['settle']} of {BLOCK} presents after each switch.\n")
    say(f"{'ms a frame':24} {'off':>8} {'on':>8} {'on - off':>9}   95 % interval       pairs")
    for x in r["rows"]:
        if "change" not in x:
            say(f"{x['title']:24} too few complete pairs ({x['pairs']})")
            continue
        clear = "" if x["low"] <= 0 <= x["high"] else "  clear"
        say(f"{x['title']:24} {x['off']:8.3f} {x['on']:8.3f} {x['change']:+9.3f}   {x['low']:+.3f} to {x['high']:+.3f}  {x['pairs']:5}{clear}")
    say("\nNegative means that on is faster. An interval across 0 shows no difference, not that there is none.")
    say("One launch and one scene. Repeat it before you trust a small number.")


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("capture", type=Path)
    p.add_argument("--range", default="0:", help="where you stood still: seconds a:b after the first present, tickets ta:tb, or local time HH:MM:SS-HH:MM:SS")
    p.add_argument("--option", choices=sorted(SWITCHES), default="lead-abba", help="the option this launch was recorded with, default lead-abba")
    p.add_argument("--settle", type=int, default=SETTLE, help=f"presents to leave out after each switch, default {SETTLE}")
    p.add_argument("--json", type=Path, help="also write every pair to a new file")
    a = p.parse_args()
    try:
        if not 1 <= a.settle <= BLOCK // 2:
            raise ValueError(f"Leave out 1 to {BLOCK // 2} presents.")
        capture = passes.read(a.capture)
        r = compare(passes.pick(capture, a.range) if capture.frames else [], a.settle, a.option)
        show(r)
        if a.json:
            with open(a.json, "x") as f:
                json.dump(r, f, indent=1)
    except (OSError, ValueError) as e:
        sys.exit(f"abba.py: {e}")


if __name__ == "__main__":
    main()
