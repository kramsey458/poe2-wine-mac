#!/usr/bin/env python3
"""Say in plain words what one recorded fight shows.

First the freezes and what they waited for, then whether small tiles helped,
then what made the slow frames slow. With --plain it also compares the cost of
compressed color targets with a launch that did not use them.
"""
import argparse
from collections import Counter, defaultdict
from pathlib import Path
import statistics
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import fight
import freezes
import passes as P

BUSIER = 1.3   # Times the GPU time of a quiet second that makes a second part of a fight. freezes.py uses the same.
BRIDGE, SHORT = 3, 5  # Seconds. Calmer moments up to the first belong to the fight, and shorter bursts are none.
FROZEN = 10  # Seconds without frames that one freeze may last. They are no calmer moment, so they do not end a fight.
JOIN, EDGE = 15, 5  # Seconds. Freezes count with the fight in calmer moments up to the first between two parts, and up to the second before and after.
ENOUGH = 20
BY_ONE = 1.5   # A pass with one draw on average does the same work in a fight and out of it.


def seconds(capture):
    """{second: its frames} of the actual scene, without menus and loading screens."""
    start, out = capture.frames[0].head.request, defaultdict(list)
    drawn = [f for f in capture.frames if f.head.busy and f.head.draws]
    typical = statistics.median(f.head.draws for f in drawn) if drawn else 0
    for f in drawn:
        if 2 * f.head.draws >= typical:
            out[(f.head.request - start) // 10 ** 9].append(f)
    return {s: v for s, v in out.items() if len(v) >= 5}


def find(capture):
    """(quiet frames, fight frames, [(first, last second)] of the fight), guessed from the GPU time of each second."""
    table = seconds(capture)
    if len(table) < 8:
        raise ValueError("The recording is too short.")
    cost = {s: statistics.median(f.head.busy for f in v) for s, v in table.items()}
    usual = sorted(cost.values())[len(cost) // 4]
    every = Counter((f.head.request - capture.frames[0].head.request) // 10 ** 9 for f in capture.frames)

    def one(a, b):
        frozen = sum(every[s] < 5 for s in range(a + 1, b))
        return frozen <= FROZEN and b - a - 1 - frozen <= BRIDGE

    spans = []
    for s in sorted(s for s, v in cost.items() if v >= BUSIER * usual):
        if spans and one(spans[-1][1], s):
            spans[-1][1] = s
        else:
            spans.append([s, s])
    spans = [(a, b + 1) for a, b in spans if b + 1 - a >= SHORT]
    return split(capture, table, spans, 1.1 * usual)


def split(capture, table, spans, calm=None):
    inside = lambda s: any(a <= s < b for a, b in spans)
    quiet = [f for s, v in sorted(table.items()) if not inside(s) for f in v]
    if calm:
        still = [f for s, v in sorted(table.items()) if not inside(s) and statistics.median(f.head.busy for f in v) <= calm for f in v]
        quiet = still or quiet
    start = capture.frames[0].head.request
    return quiet, [f for f in capture.frames if f.head.busy and inside((f.head.request - start) / 1e9)], spans


def always_small(frames):
    """Whether every pass that ever got small tiles had them in nearly every frame."""
    kept = [f for f in frames if f.kept and P.complete(f.head)]
    names = P.Signatures([f.rows() for f in kept])
    tiled = lambda f: {names.key(r): bool(fight.tiled(r)) for r in f.rows() if r.formats[8] and r.blended}
    seen = [tiled(f) for f in kept]
    count = Counter(k for s in seen for k, small in s.items() if small)
    if not count:
        return False
    key, small = count.most_common(1)[0]
    return small >= .9 * sum(key in s for s in seen)


def around(spans):
    """Where freezes count with the fight. The second of a freeze has few and light frames, so it often looks like the end of the fight."""
    out = []
    for a, b in sorted(spans):
        if out and a - out[-1][1] <= JOIN:
            out[-1][1] = max(b, out[-1][1])
        else:
            out.append([a, b])
    return [(a - EDGE, b + EDGE) for a, b in out]


def freeze_lines(path, capture, spans):
    if not path:
        return ["No gap log belongs to this recording, so the causes of freezes are unknown. Record with --option stalls."]
    recording = freezes.Recording(path)
    # The two files start at different moments. Both count the same presents.
    first = next((f for f in capture.frames if f.head.ticket in recording.by_ticket), None)
    if not first:
        return ["The gap log does not match this recording."]
    shift = (recording.by_ticket[first.head.ticket].request - recording.frames[0].request - first.head.request + capture.frames[0].head.request) / 1e9
    r = freezes.analyse(recording, [(a + shift, b + shift) for a, b in around(spans)] or None)
    place = "fight" if spans else "all"
    rate = (r["rates"] if spans else r).get(place)
    if not rate:
        return ["No display times were recorded in the fight. The game was covered or hidden, so freezes cannot be judged."]
    gaps = sorted((g for g in r["gaps"] if not spans or g.place == "fight"), key=lambda g: -g.ns)
    long_ = [sum(g.ns > k * 10 ** 6 for g in gaps) for k in (25, 50, 100)]
    second = lambda g: (g.cur.request - recording.frames[0].request) / 1e9 - shift
    beside_it = lambda g: spans and not any(a <= second(g) < b for a, b in spans)
    out = [f"{rate['minutes']:.1f} minutes{f', with the moments between its parts and {EDGE} seconds around' if spans else ''}, {rate['frames']} frames shown. {long_[0]} came more than 25 ms after the one before, {long_[1]} more than 50 ms, {long_[2]} more than 100 ms."]
    away = [g for g in r["gaps"] if g not in gaps and g.ns > 50 * 10 ** 6]
    if away:
        worst = max(away, key=lambda g: g.ns)
        away = [f"Far from the fight, {len(away)} more came over 50 ms after the one before, the longest {worst.ns / 1e6:.0f} ms at {recording.clock(worst.cur.request)}. Loading screens count too."]
    if not gaps:
        return out + ["No freeze in this range."] + away
    lost = defaultdict(float)
    for g in gaps:
        for p, ns in g.share:
            lost[freezes.MEANING.get(p.cause, p.cause)] += ns / 1e6
        lost["not explained"] += max(0, g.left) / 1e6
    whole = sum(lost.values()) or 1
    out.append("The extra time went to: " + ", ".join(f"{k} {v / whole:.0%}" for k, v in sorted(lost.items(), key=lambda x: -x[1])[:4] if v / whole >= .05) + ".")
    for g in gaps[:3]:
        out.append(f"  {g.ns / 1e6:.0f} ms at {recording.clock(g.cur.request)}: {freezes.MEANING.get(g.cause, g.cause)} ({g.side}){', in a calmer moment beside the fight' if beside_it(g) else ''}")
    out += away
    if r["not_recorded"]:
        out.append("The gap log is not complete. Run freezes.py for what is missing.")
    return out


def slow_lines(capture, quiet, busy):
    r = fight.analyse(capture, quiet, busy)
    base, *grown = r["gpu_ms"]
    out = [f"A median quiet frame needs {base:.1f} ms of the GPU. In the fight the median is {grown[0]:.1f}, slow frames (p95) need {grown[1]:.1f} and the slowest (p99) {grown[2]:.1f}."]
    for t in r["targets"][:3]:
        out.append(f"  {t['title']}: {t['ms'][1]:+.1f} ms at p95, {t['ms'][2]:+.1f} at p99" + (f". Mostly {t['passes'][0]}" if t["passes"] else "") + ".")
    for x in [x for x in r["rows"] if x["kind"] in fight.DRAWN and x["growth"][1] >= .05 and x["coverage"][1]][:2]:
        layers, c = [fight.layers(w) for w in x["work"]], x["coverage"][1]
        out.append(f"  Why {x['name']} grew by {x['growth'][1]:.2f} ms at p95: more covered pixels {c['more']:+.2f}, dearer pixels {c['dearer']:+.2f}, "
                   f"GPU speed {c['clock']:+.2f}. It was drawn over {layers[0]:.1f} times in a quiet frame and {layers[2]:.1f} times at p95.")
    if not r["counted"]:
        out.append("Without --option pixels nobody can tell whether a pass covers more or uses dearer shaders.")
    if r["late"]:
        out.append(f"The GPU hardly rested before {r['late']['filled']} of the {r['late']['frames']} frames that took longest to appear."
                   + (" So most of them were late for another reason. See the freezes above." if 2 * r["late"]["filled"] < r["late"]["frames"] else ""))
    if min(r["detailed"]) < fight.FEW:
        out.append("Few detailed frames in one of these groups. Read it as a hint.")
    return out


def packed(plain, tested):
    """Cost of the passes that do the same work in every frame, with and without compressed color targets."""
    sides = []
    for c in (plain, tested):
        frames = [f for v in seconds(c).values() for f in v if f.kept and P.complete(f.head) and f.head.ticket % c.every == 0]
        if len(frames) < 50:
            raise ValueError("Too few detailed frames in one of the two recordings.")
        sides.append(frames)
    names = P.Signatures([f.rows() for v in sides for f in v])
    cost = []
    for frames in sides:
        table = defaultdict(list)
        for f in frames:
            for key, side in fight.tally(f, names).items():
                table[key].append((side.passes, side.draws, fight.total(side)))
        cost.append({k: v for k, v in table.items() if len(v) >= .9 * len(frames)})
    rows = []
    for key in cost[0].keys() & cost[1].keys():
        if key[0] or any(statistics.fmean(d / max(n, 1) for n, d, _ in side[key]) > BY_ONE for side in cost):
            continue
        counts = [statistics.median(n for n, _, _ in side[key]) for side in cost]
        if counts[0] == counts[1]:
            a, b = (statistics.median(ms for _, _, ms in side[key]) for side in cost)
            rows.append((P.label(key), P.PACKED in key[3][:8], a, b))
    return sorted(rows, key=lambda x: x[2] - x[3], reverse=True)


def packed_lines(rows):
    side = lambda want: [sum(x[i] for x in rows if x[1] == want) for i in (2, 3)]
    (a, b), (c, d) = side(True), side(False)
    if not a or not c:
        return ["The two recordings share too few passes to compare."]
    out = [f"Screen passes that write these targets: {a:.2f} ms without, {b:.2f} with compression ({b - a:+.2f}). "
           f"Screen passes that cannot change: {c:.2f} and {d:.2f} ({d - c:+.2f})."]
    out.append(f"The second number is the error between two launches. Scaled to the first group it is {abs(d / c - 1) * a:.2f} ms. "
               + ("The saving is larger than that." if a - b > 2 * abs(d / c - 1) * a and b < a else "The difference is NOT clearly larger, so this shows no saving."))
    out.append("Two fights are never the same, so this compares only passes that do equal work in both. Image and motion need your eyes.")
    return out


def beside(path):
    """The gap log of the same launch."""
    other = path.with_name("Stalls-" + path.name[len("Passes-"):]) if path.name.startswith("Passes-") else None
    return other if other and other.is_file() else None


def verdict(path, spans=None, plain=None, say=print):
    capture = fight.longest(path)
    quiet, busy, spans = split(capture, seconds(capture), spans) if spans else find(capture)
    clock = lambda s: capture.clock(capture.frames[0].head.request + int(s * 10 ** 9)) or f"{s:.0f} s"
    known = sum(b - a for a, b in spans) >= ENOUGH and quiet
    say(f"{path.name}")
    if known:
        say("THE FIGHT: " + ", ".join(f"{clock(a)} to {clock(b)}" for a, b in spans) + f", {sum(b - a for a, b in spans):.0f} seconds. "
            "Wrong? Give it with --fight, in seconds: " + ",".join(f"{a:.0f}-{b:.0f}" for a, b in spans))
    else:
        say(f"NO FIGHT of {ENOUGH} seconds found. GPU time never stayed {BUSIER} times above the quiet level. Everything below is about the whole scene, so it does NOT answer the question about fights.")
        spans, busy = [], [f for v in seconds(capture).values() for f in v]
    say("\n1. FREEZES")
    for line in freeze_lines(beside(path), capture, spans):
        say("   " + line)
    say("\n2. SMALL TILES FOR EFFECTS (patch 68)")
    try:
        always = always_small(busy)
        if always:
            raise ValueError("They were on the whole time, so this recording has nothing to compare them with.")
        r = fight.alternate(capture, busy)
        say(f"   {r['pairs']} pairs of {fight.HALF} frames with and {fight.HALF} without.")
        for line in fight.words(r):
            say("   " + line)
    except ValueError as e:
        say(f"   No answer. {e}")
    say("\n3. WHAT MADE FRAMES SLOW")
    try:
        lines = slow_lines(capture, quiet, busy) if known else ["Needs a fight and a quiet part in one recording."]
    except ValueError as e:
        lines = [f"No answer. {e}"]
    for line in lines:
        say("   " + line)
    if plain:
        say("\n4. COMPRESSED COLOR TARGETS (patch 56), against " + plain.name)
        for line in packed_lines(packed(fight.longest(plain), capture)):
            say("   " + line)


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("capture", type=Path, help="Passes-….bin of one launch. The gap log next to it is read too")
    p.add_argument("--fight", type=freezes.ranges, metavar="A-B", help="seconds from the start of the recording, separated by commas")
    p.add_argument("--plain", type=Path, help="recording without --option packed-color, to compare one that has it")
    a = p.parse_args()
    try:
        verdict(a.capture, a.fight, a.plain)
    except (OSError, ValueError) as e:
        sys.exit(f"verdict.py: {e}")


if __name__ == "__main__":
    main()
