#!/usr/bin/env python3
"""Show what makes the worst frames of a fight expensive.

passes.py compares means. This reads the same recording but looks at frames near
the median, the 95th and the 99th percentile of GPU time, and compares each with
a median quiet frame. Percentiles use every frame. Pass details come from the
frames that the recorder kept, weighted so that frames kept for being slow do
not count twice.
"""
import argparse
import bisect
from collections import Counter, defaultdict, namedtuple
import itertools
import json
import math
import operator
from pathlib import Path
import random
import statistics
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import abba
import passes as P

# Slices of the frames, sorted by GPU time, that stand for each percentile.
BANDS = (("p50", .40, .60), ("p95", .93, .97), ("p99", .985, 1.0))
CAP = 250
FEW = 8
FILLED = .8  # Share of a display interval without rest from which the GPU counts as its reason.
STEP_MS = 9  # macOS can show pictures in steps of 1/120 s, so an interval can be that much longer than the work.
COUNTED = .8  # Share of the detailed frames that need pixel counts. A frame can miss them if it changes shaders too often.
BREAK_MS = .045  # One more full-size pass break cost 0.04 to 0.05 in a synthetic fixture.
# covered: samples on screen, past the depth test and not discarded. 0 if the recorder did not count them.
Side = namedtuple("Side", "passes pixels draws instances vertices blended vertex_ms pixel_ms covered")
ZERO = Side(*(0.0,) * 9)
DRAWN = ("effects", "small effects", "scene", "other")  # Passes whose coverage can change with the scene.
CAUSES = ("passes", "pixels", "draws", "rest", "clock")


def total(side):
    return side.vertex_ms + side.pixel_ms


def band(frames, low, high):
    """(kept frames with weights, mean GPU ms of all frames, all frames) in one slice of the sorted GPU times."""
    ranked = sorted((f for f in frames if f.head.busy), key=lambda f: f.head.busy)
    part = ranked[int(low * len(ranked)):max(int(low * len(ranked)) + 1, math.ceil(high * len(ranked)))]
    picked = []
    for slow in (False, True):
        # Every slow frame has details, others only by count. Each stands for its own kind.
        kind = [f for f in part if bool(f.head.flags & P.SLOW) == slow]
        kept = [f for f in kind if f.kept and P.complete(f.head)]
        if len(kept) > CAP:
            kept = [kept[i * len(kept) // CAP] for i in range(CAP)]
        picked += [(f, len(kind) / len(kept) / len(part)) for f in kept]
    scale = sum(w for _, w in picked)
    return [(f, w / scale) for f, w in picked], statistics.fmean(f.head.busy for f in part) / 1e6 if part else 0.0, part


def tally(frame, names):
    """Work and time of each pass group on the queue that presents."""
    rows = frame.rows()
    main = Counter(r.queue for r in rows).most_common(1)[0][0] if rows else 0
    split = [r._replace(times=(*r.times[:2], 0, 0)) for r in rows] + [r._replace(times=(0, 0, *r.times[2:])) for r in rows]
    time, out, covered = P.shares(split, main), defaultdict(lambda: [0.0] * 9), [0] * len(rows)
    for p, n in zip(frame.psos(), frame.covered() or ()):
        covered[p[0]] += n
    for i, r in enumerate(rows):
        if r.queue == main:
            v = out[names.key(r)]
            for k, x in enumerate((1, max(r.width * r.height * max(r.samples, 1), 1), max(r.draws, 1), r.instances, r.vertices, r.blended,
                                   time[i] / 1e6, time[len(rows) + i] / 1e6, covered[i])):
                v[k] += x
    return {k: Side(*v) for k, v in out.items()}


def layers(work):
    """How often one frame draws over the area of these passes. Several passes on the same targets add up."""
    return work["covered"] * work["passes"] / work["pixels"] if work["pixels"] else 0


def mean(picked, names):
    out = defaultdict(lambda: [0.0] * 9)
    for f, weight in picked:
        for key, side in tally(f, names).items():
            for i, x in enumerate(side):
                out[key][i] += weight * x
    return defaultdict(lambda: ZERO, {k: Side(*v) for k, v in out.items()})


def outside(picked, ends):
    """(ms inside the frame's GPU time in which none of its passes ran, ms of it that belong to the frame before)"""
    gap = shared = 0.0
    for f, weight in picked:
        rows = f.rows()
        main = Counter(r.queue for r in rows).most_common(1)[0][0] if rows else 0
        hidden = max(0, f.head.busy - P.union([s for r in rows if r.queue == main for s in P.stages(r)]))
        gap += weight * hidden / 1e6
        shared += weight * min(hidden, max(0, ends.get(f.head.ticket - 1, 0) - f.head.first)) / 1e6
    return gap, shared


def clock(before, after):
    """(slowdown of passes whose work did not change, their ms) or (1, 0).

    A screen filter shades the same pixels in every frame. If all of them got
    slower together, the GPU clock or memory did, not the scene.
    """
    ratios = []
    for key, a in before.items():
        b = after.get(key, ZERO)
        same = lambda x, y: abs(x - y) <= .01 * x
        if (key[0] == 0 and total(a) > .02 and a.draws <= 2.02 * a.passes and not key[3][8] and
                same(a.passes, b.passes) and same(a.pixels, b.pixels) and same(a.draws, b.draws)):
            ratios.append((total(b) / total(a), total(a)))
    whole, seen = sum(w for _, w in ratios), 0
    if whole < .3 or len(ratios) < 3:
        return 1.0, 0.0
    for ratio, weight in sorted(ratios):
        seen += weight
        if 2 * seen >= whole:
            return ratio, whole


def causes(a, b, slower):
    """Exact split of the growth of one pass group. rest is layers, shader cost and anything else per drawn pixel."""
    old, new = total(a), total(b)
    if not old or not new:
        return dict(zip(CAUSES, (new - old, 0.0, 0.0, 0.0, 0.0)))
    ratio = math.log(new / old)
    scale = (new - old) / ratio if abs(ratio) > 1e-12 else old
    f = lambda s: (s.passes, s.pixels / s.passes, s.draws / s.passes, total(s) * s.passes / (s.pixels * s.draws))
    logs = [math.log(y / x) for x, y in zip(f(a), f(b))]
    logs[3] -= math.log(slower)
    return dict(zip(CAUSES, (scale * v for v in (*logs, math.log(slower)))))


def coverage(a, b, slower):
    """Exact split of the same growth by covered pixels: ms from more of them, from dearer ones, from the clock."""
    if not (a.covered and b.covered and total(a) and total(b)):
        return None
    ratio = math.log(total(b) / total(a))
    scale = (total(b) - total(a)) / ratio if abs(ratio) > 1e-12 else total(a)
    more = math.log(b.covered / a.covered)
    return dict(more=scale * more, dearer=scale * (ratio - more - math.log(slower)), clock=scale * math.log(slower))


def kinds(sides):
    """{pass group: what sort of work it is}, judged from its shape and draws in any slice."""
    whole = defaultdict(lambda: ZERO)
    for side in sides:
        for k, v in side.items():
            whole[k] = Side(*(x + y for x, y in zip(whole[k], v)))
    area = lambda k: k[8][0] * k[8][1]
    drawn = [k for k, v in whole.items() if k[0] == 0 and any(k[3][:8]) and k[3][8] and v.draws > 4 * v.passes]
    main = max(map(area, drawn), default=0)
    out = {}
    for k, v in whole.items():
        color, depth, each = any(k[3][:8]), bool(k[3][8] or k[3][9]), v.draws / v.passes
        mixed = v.blended >= .8 * v.draws
        if k[0]:
            out[k] = "copies" if k[0] == 2 else "compute"
        elif depth and not color:
            out[k] = "depth" if each > 2 else "filters"
        elif depth and mixed and area(k) >= .9 * main:
            out[k] = "effects"
        elif depth and mixed:
            out[k] = "small effects"
        elif depth and each > 4:
            out[k] = "scene"
        elif each > 4:
            out[k] = "interface" if mixed else "other"
        else:
            out[k] = "filters"
    return out, main


def explained(frames, key, names, floor=.03):
    """How far the counts of draws and vertices explain the time of one pass group from frame to frame (r squared).

    Near one: more or other draws. Near zero: the same draws covered more of the
    screen, or lay in more layers. Only a recording with pixel counts tells.
    """
    rows = []
    for f in frames:
        v = tally(f, names).get(key)
        if v:
            rows.append((total(v), v.draws, v.instances, v.vertices))
    if len(rows) < 30:
        return None
    columns = [[r[i] for r in rows] for i in range(4)]
    means = [statistics.fmean(c) for c in columns]
    scale = [statistics.pstdev(c) for c in columns]
    if scale[0] < floor * means[0]:
        return None
    z = [[(x - m) / s for x in c] if s > 1e-9 * max(abs(m), 1) else None for c, m, s in zip(columns, means, scale)]
    left, used = z[0], []
    for c in z[1:]:  # Gram-Schmidt. Constant or dependent counts drop out.
        if c is None:
            continue
        for u in used:
            dot = sum(x * y for x, y in zip(c, u))
            c = [x - dot * y for x, y in zip(c, u)]
        size = math.sqrt(sum(x * x for x in c))
        if size < 1e-6 * math.sqrt(len(c)):
            continue
        used.append([x / size for x in c])
        dot = sum(x * y for x, y in zip(left, used[-1]))
        left = [x - dot * y for x, y in zip(left, used[-1])]
    return max(0.0, 1 - sum(x * x for x in left) / len(left))


def shaders(slices, wanted, names):
    """Draws, instances, vertices and covered pixels a frame of each pixel shader inside the wanted pass groups, per slice."""
    out = []
    for picked in slices:
        side = defaultdict(lambda: [0.0] * 4)
        for f, weight in picked:
            rows = f.rows()
            psos = f.psos()
            for (row, _, shader, _, draws, instances, vertices), covered in zip(psos, f.covered() or [0] * len(psos)):
                key = names.key(rows[row])
                if key in wanted:
                    for i, x in enumerate((draws, instances, vertices, covered / max(rows[row].samples, 1))):
                        side[key, shader][i] += weight * x
        out.append(side)
    keys = set().union(*out)
    rows = [dict(key=k, name=P.label(k[0]), shader=f"{k[1]:08x}", **{n: [s[k][i] if k in s else 0.0 for s in out]
                                                                  for i, n in enumerate(("draws", "instances", "vertices", "covered"))}) for k in keys]
    # Order by how far the pixels, or else the instances, at p95 pass those of the quiet frame, relative to their pass.
    size, by = defaultdict(float), "covered" if any(r["covered"][2] for r in rows) else "instances"
    for r in rows:
        size[r["key"][0]] += max(r[by])
    rows.sort(key=lambda r: -(r[by][2] - r[by][0]) / max(size[r["key"][0]], 1))
    return rows


def rested(prior, h):
    """ms in which the GPU worked neither for this frame nor for the one before, since that one ended."""
    inside = h.last - h.first - h.busy - max(0, prior.last - h.first)
    return (max(0, h.first - prior.last) + max(0, inside)) / 1e6


def late(frames):
    """In how many of the longest 5 % of display intervals did the GPU hardly rest?

    Its time alone cannot tell. 18 ms of work in every frame leave no rest, but some of these pictures appear after 25 ms.
    """
    steps, prior = [], None
    for f in frames:
        h = f.head
        if h.shown and prior and h.ticket == prior.ticket + 1 and h.shown > prior.shown:
            step, known = (h.shown - prior.shown) / 1e6, prior.last and h.first
            # The picture may also have waited on its way to the display while the GPU worked on.
            waited = (h.shown - h.last - prior.shown + prior.last) / 1e6
            steps.append((step, h, known and rested(prior, h) <= (1 - FILLED) * step and waited <= STEP_MS))
        prior = h if h.shown else None
    if len(steps) < 40:
        return None
    steps.sort(key=lambda s: -s[0])
    worst = steps[:max(1, len(steps) // 20)]
    return dict(frames=len(worst), from_ms=worst[-1][0], longest_ms=worst[0][0], gpu_ms=statistics.median(h.busy for _, h, _ in worst) / 1e6,
                filled=sum(bool(full) for *_, full in worst))


# kind: (what it is, what to try, how to judge it)
TARGETS = {
    "effects": ("Full-size blended effects",
                "If more covered pixels lead, record a fight with `--option effect-tiles-abba` (patch 68) and read it with --abba. "
                "If dearer pixels lead, record the same standing effect twice, plain and with `--option near-zero-reads` (patch 57).",
                "The covered-pixel table decides. Without it, record again with `--option pixels`. If the draws column leads, count draws before touching shaders."),
    "small effects": ("Effects drawn at a reduced size",
                      "Same as for full-size effects. Small tiles helped such passes most in a fixture, even with one layer.",
                      "Only this pass may change. If its pixels grew, the game changed its own quality level."),
    "scene": ("Characters, ground and objects",
              "Look at the draws column. If draws lead, compare `depth` passes, which draw the same objects. If the rest leads, more of the screen shows lit objects.",
              "Draws in the depth and scene passes rise together when more characters are on screen."),
    "vertex": ("Vertex work of all passes",
               "Compare vertices a draw at p95. Vertex work overlaps pixel work, so it costs less than its own time suggests.",
               "Compare with frames that lack the largest vertex draws. The difference of the whole frame is the real cost, and it can be far smaller than the time of the stage."),
    "depth": ("Shadow maps and depth",
              "If passes lead, a light started casting shadows. If draws lead, see characters and objects.",
              "Count of depth passes a frame, in the table above."),
    "compute": ("Compute, such as particle simulation",
                "Record with DXMT_LAB_COMPUTE=abba, which alternates grouped dispatches in one launch.",
                "Compare the compute passes between blocks of 240 presents."),
    "filters": ("Screen filters",
                "Their work is fixed, so growth here means new filters (passes column) or a slower clock.",
                "New names in the table with 0 ms in the quiet frame."),
    "interface": ("Interface and text", "Hide the interface in the same fight for a few seconds.", "This pass should disappear."),
    "copies": ("Copies and uploads", "Read the copy list of `passes.py` for the same range.", "Copied megapixels a frame."),
    "other": ("Other passes", "Read the pass names in the table.", "-"),
    "breaks": ("More full-size passes",
               "Compare DXMT_LAB_TILES=1 with 0. Look for effects that alternate with copies of the screen.",
               f"A fixture measured about {BREAK_MS:.3f} ms for each extra full-size pass, so ten of them are half a millisecond."),
    "gaps": ("GPU time outside every pass",
             "Close other programs that draw, such as a video, and record again. Without them, look for waits between command buffers in `freezes.py`.",
             "Time inside a frame in which none of its passes ran. Another program on the GPU or a wait can cause it, a dearer shader cannot."),
    "clock": ("Slower GPU clock or memory",
              "Repeat the quiet scene right after the fight. If it is slower than before the fight, heat or power is the limit.",
              "The clock factor of that second quiet part. No renderer patch fixes this, but every saved millisecond also lowers heat."),
}


def chosen(capture, part):
    """A range as text, or the frames themselves."""
    return P.pick(capture, part) if isinstance(part, str) else part or capture.frames


def analyse(capture, quiet=None, fight=None, other=None, top=24):
    source = other or capture
    if quiet or fight or other:
        if not fight or not (quiet or other):
            raise ValueError("Give both --quiet and --fight.")
        before, after = chosen(source, quiet), chosen(capture, fight)
    else:
        before, after = P.divide(capture)
    slices = [band(before, *BANDS[0][1:])] + [band(after, *b[1:]) for b in BANDS]
    labels = ["quiet p50"] + ["fight " + b[0] for b in BANDS]
    for name, (picked, *_) in zip(labels, slices):
        if not picked:
            raise ValueError(f"No frame with pass details near {name}. Choose a longer range.")
    # A few frames without counts must not hide the counts of all others.
    having = [[(f, w) for f, w in picked if f.covered() is not None] for picked, *_ in slices]
    counted, without = all(sum(w for _, w in v) >= COUNTED for v in having), 0
    if counted:
        without = sum(len(s[0]) - len(v) for s, v in zip(slices, having))
        slices = [([(f, w / sum(w for _, w in v)) for f, w in v], *rest) for v, (_, *rest) in zip(having, slices)]
    names = P.Signatures([f.rows() for picked, *_ in slices for f, _ in picked])
    sides = [mean(picked, names) for picked, *_ in slices]
    base = sides[0]
    kind, main = kinds(sides)
    speeds = [clock(base, s) for s in sides[1:]]
    rows = []
    for key in kind:
        a = base[key]
        grown = [total(s[key]) - total(a) for s in sides[1:]]
        rows.append(dict(key=key, name=P.label(key), kind=kind[key], ms=[total(s[key]) for s in sides], growth=grown,
                         vertex=[s[key].vertex_ms for s in sides], work=[s[key]._asdict() for s in sides],
                         causes=[causes(a, s[key], v[0]) for s, v in zip(sides[1:], speeds)],
                         coverage=[coverage(a, s[key], v[0]) if counted else None for s, v in zip(sides[1:], speeds)]))
    rows.sort(key=lambda r: -r["growth"][1])
    gpu = [s[1] for s in slices]
    ends = [{f.head.ticket: f.head.last for f in c.frames} for c in (source, capture)]
    gaps = [outside(s[0], ends[i > 0]) for i, s in enumerate(slices)]

    # Every millisecond of growth at p95 belongs to exactly one target.
    lists, detail = [], sampled(capture, after)
    for at in range(3):
        found = Counter()
        for r in rows:
            slow = r["causes"][at]["clock"]
            work = r["growth"][at] - slow
            # The vertex part of the growth, without its share of the clock.
            vertex = r["vertex"][at + 1] - r["vertex"][0] * (speeds[at][0] if r["ms"][0] else 1)
            vertex = min(max(vertex, 0), max(work, 0))
            found["clock"] += slow
            found["vertex"] += vertex
            found[r["kind"]] += work - vertex
        full = lambda side: sum(v.passes for k, v in side.items() if k[0] == 0 and k[8][0] * k[8][1] >= .9 * main > 0)
        found["gaps"] = gaps[at + 1][0] - gaps[at + 1][1] - gaps[0][0] + gaps[0][1]
        found["breaks"] = max(0.0, full(sides[at + 1]) - full(base)) * BREAK_MS  # Part of the others, not added to them.
        lists.append(found)
    order = sorted((k for k, v in lists[1].items() if v > .05), key=lambda k: -lists[1][k])
    fits = {r["key"]: explained(detail, r["key"], names) for r in rows[:6] if r["growth"][1] > .1 and r["kind"] in DRAWN}
    wanted = {r["key"] for r in rows[:8] if r["growth"][1] > .05 and r["kind"] in (*DRAWN, "compute")}
    q = lambda frames: [P.quantile(sorted(f.head.busy for f in frames if f.head.busy), x) / 1e6 for x in (.5, .95, .99)]
    result = dict(
        file=capture.name, ranges=[dict(name=n, frames=len(v), clock=c.clock(v[0].head.request) and [c.clock(f.head.request) for f in (v[0], v[-1])],
                                        seconds=[(f.head.request - c.frames[0].head.request) / 1e9 for f in (v[0], v[-1])], gpu_ms=q(v),
                                        intervals=P.intervals(v)) for n, v, c in (("quiet", before, source), ("fight", after, capture))],
        counted=counted, without=without, detailed=[len(s[0]) for s in slices], gpu_ms=gpu, gap_ms=[g - s for g, s in gaps], before_ms=[s for _, s in gaps], clock=[v[0] for v in speeds], fixed_ms=[v[1] for v in speeds],
        rows=rows, late=late(after), shaders=shaders([s[0] for s in slices], wanted, names)[:top],
        targets=[dict(kind=k, title=TARGETS[k][0], ms=[v[k] for v in lists], experiment=TARGETS[k][1], judge=TARGETS[k][2],
                      passes=[r["name"] for r in rows if r["kind"] == k and r["growth"][1] > .02][:3]) for k in order[:5]],
        smaller=[(TARGETS[k][0], lists[1][k]) for k in order[5:]],
        fits=[dict(name=P.label(k), r2=v) for k, v in fits.items()])
    return result


def sampled(capture, frames, cap=400):
    return P.sampled(capture, frames, cap)


def timeline(capture, step=5):
    """One line for each few seconds, to choose ranges by."""
    slots, start = defaultdict(list), capture.frames[0].head.request
    for f in capture.frames:
        if f.head.busy:
            slots[(f.head.request - start) // (step * 10 ** 9)].append(f)
    out = []
    for slot, frames in sorted(slots.items()):
        busy = sorted(f.head.busy for f in frames)
        blended = [sum(r.blended for r in f.rows() if r.formats[8]) for f in frames if f.kept]
        m = lambda get: statistics.median(get(f.head) for f in frames)
        out.append(dict(at_s=int(slot * step), clock=capture.clock(frames[0].head.request), frames=len(frames), gpu_ms=[P.quantile(busy, x) / 1e6 for x in (.5, .95, 1)],
                        draws=m(lambda h: h.draws), instances=m(lambda h: h.instances), dispatches=m(lambda h: h.dispatches),
                        effects=statistics.median(blended) if blended else None))
    return out


def show_timeline(rows, say):
    say(f"{'from':>6} {'clock':>8} {'frames':>6} | GPU ms {'p50':>5} {'p95':>5} {'max':>6} | {'draws':>6} {'instances':>9} {'dispatches':>10} {'effect draws':>12}")
    for r in rows:
        a, b, c = r["gpu_ms"]
        say(f"{r['at_s']:5d}s {r['clock'] or '':>8} {r['frames']:6d} |        {a:5.1f} {b:5.1f} {c:6.1f} | {r['draws']:6.0f} {r['instances']:9.0f} "
            f"{r['dispatches']:10.0f} {'-' if r['effects'] is None else format(r['effects'], '.0f'):>12} {'#' * round(a)}")


def show(r, top, say):
    for v in r["ranges"]:
        i = v["intervals"]
        shown = (f"Intervals p50 {i['median_ms']:.1f}, p95 {i['p95_ms']:.1f}, p99 {i['p99_ms']:.1f}, max {i['max_ms']:.1f} ms."
                 if i["count"] else "macOS reported no display times, so the game was covered or hidden.")
        say(f"{v['name'].capitalize()}: {v['seconds'][0]:.0f}-{v['seconds'][1]:.0f} s{' (' + '-'.join(v['clock']) + ')' if v['clock'] else ''}, {v['frames']} frames. "
            f"GPU ms p50 {v['gpu_ms'][0]:.2f}, p95 {v['gpu_ms'][1]:.2f}, p99 {v['gpu_ms'][2]:.2f}. {shown}")
    d = r["detailed"]
    say(f"Frames with pass details: quiet median {d[0]}, fight p50 {d[1]}, p95 {d[2]}, p99 {d[3]}.")
    if min(d) < FEW:
        say(f"WARNING: fewer than {FEW} detailed frames in one column. Read that column as a hint.")
    if r["late"]:
        v = r["late"]
        say(f"The {v['frames']} longest display intervals of the fight took {v['from_ms']:.1f} ms or more. The GPU hardly rested in {v['filled']} of them. "
            f"Their median GPU time was {v['gpu_ms']:.2f} ms.")
        if 2 * v["filled"] < v["frames"]:
            say("  Most long intervals are therefore not GPU cost. Read freezes.py for them.")

    say("\nGPU ms a frame, and growth over a median quiet frame")
    head = " ".join(f"{c:>6}" for c in CAUSES)
    say(f"{'quiet':>7} | {'+ p50':>7} {'+ p95':>7} {'+ p99':>7} | at p95: {head} | draws, instances quiet > p95, pass")
    fmt = lambda v: f"{v:+7.2f}"
    say(f"{r['gpu_ms'][0]:7.2f} | {' '.join(fmt(g - r['gpu_ms'][0]) for g in r['gpu_ms'][1:])} |         "
        f"{' '.join(format(sum(x['causes'][1][c] for x in r['rows']), '+6.2f') for c in CAUSES)} | whole frame")
    for x in [x for x in r["rows"] if max(map(abs, x["growth"])) >= .02][:top]:
        a, b = x["work"][0], x["work"][2]
        say(f"{x['ms'][0]:7.2f} | {' '.join(map(fmt, x['growth']))} |         {' '.join(format(x['causes'][1][c], '+6.2f') for c in CAUSES)} | "
            f"{a['draws']:.0f}>{b['draws']:.0f}, {a['instances']:.0f}>{b['instances']:.0f}, {x['name']} [{x['kind']}]")
    for field, text in (("before_ms", "still busy with the frame before"), ("gap_ms", "none of its passes ran")):
        say(f"{r[field][0]:7.2f} | {' '.join(fmt(h - r[field][0]) for h in r[field][1:])} |{'':44}| {text}")
    if r["fixed_ms"][1]:
        say(f"Passes with unchanged work ran {r['clock'][0]:.3f}, {r['clock'][1]:.3f} and {r['clock'][2]:.3f} times as long at p50, p95 and p99. "
            "That is the clock column. It includes heat, power and other programs on the GPU.")
    else:
        say("Too few passes with unchanged work to separate the GPU clock. It is part of the rest column.")
    say("passes, pixels and draws: growth of those counts. rest: more layers, more covered pixels or a dearer shader."
        + ("" if r["counted"] else " Only a recording with --option pixels can separate these."))

    for f in r["fits"]:
        if f["r2"] is not None:
            say(f"  {f['name']}: counts of draws, instances and vertices explain {f['r2']:.0%} of its change between frames"
                + (". The other part is layers and covered pixels." if f["r2"] < .5 and not r["counted"] else "."))
    if r["counted"]:
        say("\nCovered pixels. layers: how often a frame draws over the area, all passes of the line together. ns: GPU time for each covered pixel.")
        say(f"{'layers: quiet':>14} {'p50':>6} {'p95':>6} {'p99':>6} | {'ns: quiet':>10} {'p95':>6} | growth at p95: {'more':>6} {'dearer':>6} {'clock':>6} | pass")
        for x in [x for x in r["rows"] if x["work"][2]["covered"] and abs(x["growth"][1]) >= .02 and x["kind"] in DRAWN][:top]:
            deep = [layers(w) for w in x["work"]]
            ns = [m * 1e6 / w["covered"] if w["covered"] else 0 for m, w in zip(x["ms"], x["work"])]
            c = x["coverage"][1]
            say(f"{deep[0]:14.2f} {deep[1]:6.2f} {deep[2]:6.2f} {deep[3]:6.2f} | {ns[0]:10.2f} {ns[2]:6.2f} | {'':14} "
                + (f"{c['more']:+6.2f} {c['dearer']:+6.2f} {c['clock']:+6.2f}" if c else f"{x['growth'][1]:+6.2f} {'new':>6} {'':6}") + f" | {x['name']}")
        if r["without"]:
            say(f"{r['without']} detailed frames have no counts. They are left out of every table.")
        say("Pixels that fail the depth test or are discarded are not counted. If a fight has more of them, the others look dearer.")
        wide = [s for s in r["shaders"] if s["covered"][2] > s["covered"][0] + 1000]
        if wide:
            say("\nShaders with the largest rise in covered pixels, in thousands a frame")
            say(f"{'quiet':>8} {'p50':>8} {'p95':>8} {'p99':>8} | shader, pass")
            for s in wide:
                say(" ".join(f"{v / 1000:8.0f}" for v in s["covered"]) + f" | {s['shader']} {s['name']}")
    risen = [s for s in r["shaders"] if s["instances"][2] > s["instances"][0] + .05]
    if risen:
        say("\nPixel and compute shaders with the largest rise in instances. Counts, not cost: this GPU cannot time one draw.")
        say(f"{'instances: quiet':>17} {'p50':>7} {'p95':>7} {'p99':>7} | {'draws':>5} {'p95':>5} | shader, pass")
        for s in risen:
            say(f"{s['instances'][0]:17.1f} {s['instances'][1]:7.1f} {s['instances'][2]:7.1f} {s['instances'][3]:7.1f} | "
                f"{s['draws'][0]:5.1f} {s['draws'][2]:5.1f} | {s['shader']} {s['name']}")

    say("\nMost likely targets, by growth at p95")
    for n, t in enumerate(r["targets"], 1):
        say(f"{n}. {t['title']}: {t['ms'][0]:+.2f} ms at p50, {t['ms'][1]:+.2f} at p95, {t['ms'][2]:+.2f} at p99."
            + (f" ({'; '.join(t['passes'])})" if t["passes"] else ""))
        say(f"   Try: {t['experiment']}")
        say(f"   Judge: {t['judge']}")
    if not r["targets"]:
        say("Nothing grew by more than 0.05 ms.")
    if r["smaller"]:
        say("Smaller: " + ", ".join(f"{name.lower()} {ms:+.2f}" for name, ms in r["smaller"]))


# The driver gives small tiles to one half of every 24 presents. GPU work of a frame can overlap the frame before it,
# but none earlier. So the first frame of a half may have run beside the other half, and so may the last one.
# One more is left out at the start.
PAIR, HALF, LEAD, TAIL = 24, 12, 2, 1
GROUP = 8  # Pairs that share one comparison of the detailed frames, which are too rare for one pair.
POINTS = (("mean", None), ("p50", .5), ("p95", .95), ("p99", .99))
POWER = 1.96 + .84  # Standard errors that a real change needs to show in four of five recordings.


def turn(present):
    """The driver's own rule, EffectTiles::turn in patch 68. present counts from 0."""
    mask = (1 << 64) - 1
    h = (present // PAIR + 1) * 0x9e3779b97f4a7c15 & mask
    h = (h ^ h >> 29) * 0xbf58476d1ce4e5b9 & mask
    return bool((present // HALF ^ h >> 63) & 1)


def tiled(row):
    """A pass that patch 68 gave small tiles. Patches before it only do that without a depth target."""
    return row.kind == 0 and row.formats[8] and row.flags & P.SMALL_TILES


def early(rows):
    """Vertices that start in front of a pass without draws, usually a clear. Only patch 76 lets them."""
    return any(a.kind == b.kind == 0 and not a.draws and b.draws and b.flags & P.EARLY for a, b in zip(rows, rows[1:]))


def line_up(marked, what="small tiles"):
    """How far the driver's count of presents is from the recorder's, from the frames that show the option at work."""
    fit = lambda shift, some: sum(turn(f.head.ticket - 1 + shift) for f in some) / len(some)
    if fit(0, marked) >= .98:
        return 0
    few = marked[::max(1, len(marked) // 200)]  # Another count, for example after a second swap chain.
    best = max(range(-4 * PAIR * 60, 4 * PAIR * 60 + 1), key=lambda s: (fit(s, few), -abs(s)))
    if fit(best, marked) < .98:
        raise ValueError(f"The {what} do not follow the order of patch 68. This recording did not alternate them, or an older build made it.")
    return best


def points(pairs, draws=1000, seed=1):
    """(off, on, low, high, standard error) for the mean and each percentile, from [(off, on)] lists of frames.

    Whole pairs are drawn again, never single frames. Those are not independent.
    """
    rng, n = random.Random(seed), len(pairs)
    sides = []
    for k in (0, 1):
        ranked = sorted((v, i) for i, pair in enumerate(pairs) for v in pair[k])
        sides.append(([v for v, _ in ranked], [i for _, i in ranked], [sum(pair[k]) for pair in pairs]))
    def read(side, weights):
        values, owner, sums = side
        until = list(itertools.accumulate(map(weights.__getitem__, owner)))
        size = until[-1]
        return [sum(map(operator.mul, sums, weights)) / size] + [values[bisect.bisect_right(until, q * (size - 1))] for _, q in POINTS[1:]]
    level = [read(side, [1] * n) for side in sides]
    drawn = []
    for _ in range(draws):
        weights = [0] * n
        for i in rng.choices(range(n), k=n):
            weights[i] += 1
        drawn.append([b - a for a, b in zip(*(read(side, weights) for side in sides))])
    out = []
    for a, b, d in zip(*level, zip(*drawn)):
        d, error, cut = sorted(d), statistics.stdev(d), int(.025 * draws)
        out.append((a, b, min(b - a - 1.96 * error, d[cut]), max(b - a + 1.96 * error, d[-1 - cut]), error))
    return out


def switching(frames, shift=0):
    """Do the frames right after a switch take longer? Half of the borders between two pairs switch nothing, so they show what is normal.

    Only these borders count. The middle of a pair always switches, and a game that repeats some work every few frames would favour one kind.
    """
    step = {b.head.ticket - 1 + shift: (b.head.request - a.head.request) / 1e6 for a, b in zip(frames, frames[1:]) if b.head.ticket == a.head.ticket + 1}
    if len(step) < 20 * PAIR:
        return None
    usual = statistics.median(step.values())
    blocks = defaultdict(dict)
    for f in frames:
        at = f.head.ticket - 1 + shift
        blocks[at // HALF][at % HALF] = f
    found = {}
    for name, get in (("frame", lambda f: min(step.get(f.head.ticket - 1 + shift, usual), 2.5 * usual)), ("gpu", lambda f: f.head.busy / 1e6)):
        sides = {True: [], False: []}
        for n, block in blocks.items():
            if n * HALF % PAIR == 0 and len(block) == HALF and len(blocks.get(n - 1, ())) == HALF:
                at = n * HALF
                rest = statistics.fmean(get(block[i]) for i in range(LEAD, HALF - TAIL))
                sides[turn(at) != turn(at - 1)].append(statistics.fmean(get(block[i]) for i in range(LEAD)) - rest)
        if min(map(len, sides.values())) < 10:
            return None
        cost = statistics.fmean(sides[True]) - statistics.fmean(sides[False])
        error = math.sqrt(sum(statistics.variance(v) / len(v) for v in sides.values()))
        found[name] = dict(cost=cost, low=cost - 1.96 * error, high=cost + 1.96 * error, switches=len(sides[True]), others=len(sides[False]))
    late = lambda want: [v > 2 * usual for at, v in step.items() if at % PAIR < LEAD and (turn(at) != turn(at - at % PAIR - 1)) == want]
    found["late"] = [(sum(v), len(v)) for v in (late(True), late(False))]
    return found


def alternate(capture, part=None, dry=False, waits=False):
    """Compare the two halves of a launch in which patch 68 took turns between its tiles, or patch 76 between its waits.

    A fight changes within a second. The halves are so short that neighbours see nearly the same scene.
    """
    frames = [f for f in chosen(capture, part) if f.head.busy]
    kept = [f for f in frames if f.kept and P.complete(f.head)]
    marked = [f for f in kept if (early(f.rows()) if waits else any(map(tiled, f.rows())))]
    what = "early vertices" if waits else "small tiles"
    if dry and marked:
        raise ValueError(f"This recording has {what}, so it is no dry run.")
    if not dry and len(marked) < 30:
        raise ValueError(f"Only {len(marked)} detailed frames have " + ("early vertices behind a clear. Record with --option vertex-waits-abba." if waits else
                         "effects with small tiles. Record with --option effect-tiles-abba, or choose a range with effects."))
    shift = 0 if dry else line_up(marked, what)
    at = lambda f: f.head.ticket - 1 + shift
    halves = defaultdict(lambda: ([], []))
    for f in frames:
        if LEAD <= at(f) % HALF < HALF - TAIL:
            halves[at(f) // PAIR][turn(at(f))].append(f)
    full = {n: v for n, v in halves.items() if min(map(len, v)) >= (HALF - LEAD - TAIL) * 2 / 3}
    if len(full) < 40:
        raise ValueError(f"Only {len(full)} complete pairs of {PAIR} frames. Choose a range of 20 seconds or more.")
    ms = {n: tuple([f.head.busy / 1e6 for f in side] for side in v) for n, v in full.items()}
    rows = [dict(name=name, default=a, small=b, change=b - a, low=low, high=high, limit=POWER * error)
            for (name, _), (a, b, low, high, error) in zip(POINTS, points(list(ms.values())))]
    def paired(name, sides):
        change, low, high = abba.interval([b - a for a, b in sides])
        rows.append(dict(name=name, default=statistics.fmean(a for a, _ in sides), small=statistics.fmean(b for _, b in sides),
                         change=change, low=low, high=high, limit=POWER * statistics.stdev([b - a for a, b in sides]) / math.sqrt(len(sides))))
    means = sorted((tuple(map(statistics.fmean, v)) for v in ms.values()), key=lambda v: -sum(v))
    # Ranked by both halves together, so neither tile size can choose its own moments.
    paired("heavy", means[:max(8, len(means) // 10)])

    # Earlier vertices move work between passes, so no pass can serve as a witness.
    # Frames kept for being slow would favour the slower side. Only the regular sample is fair.
    regular = [f for v in full.values() for side in v for f in side if f.kept and P.complete(f.head) and f.head.ticket % capture.every == 0]
    names = P.Signatures([f.rows() for f in regular + marked])
    changed = set() if waits else {names.key(r) for f in marked for r in f.rows() if tiled(r)}
    groups = defaultdict(lambda: ([], []))
    for f in regular:
        own = other = pixels = 0.0
        for key, side in tally(f, names).items():
            if key in changed:
                own, pixels = own + total(side), pixels + side.covered
            else:
                other += total(side)
        groups[at(f) // (PAIR * GROUP)][turn(at(f))].append((own, other, None if f.covered() is None else pixels))
    usable = [v for v in groups.values() if min(map(len, v)) >= 3]
    if changed and len(usable) >= abba.PAIRS:
        for name, get in (("own", lambda v: v[0]), ("other", lambda v: v[1])):
            paired(name, [tuple(statistics.fmean(map(get, side)) for side in v) for v in usable])
        having = [[[x for x in side if x[2]] for side in v] for v in usable]
        if sum(len(side) for v in having for side in v) >= COUNTED * sum(len(side) for v in usable for side in v) and all(map(all, having)):
            paired("ns", [tuple(1e6 * sum(x[0] for x in side) / sum(x[2] for x in side) for side in v) for v in having])
    return dict(pairs=len(full), frames=sum(len(side) for v in full.values() for side in v), shift=shift, dry=dry, what=what,
                passes=sorted(P.label(k) for k in changed), rows=rows, switching=switching(frames, shift))


TITLES = dict(mean="GPU time of a frame, mean", p50="GPU time, median", p95="GPU time, 95th percentile", p99="GPU time, 99th percentile",
              heavy="the heaviest tenth of the moments", own="passes that can get small tiles", other="all other passes",
              ns="ns for each covered pixel of those passes")


def judge(row):
    return "faster" if row["high"] < 0 else "slower" if row["low"] > 0 else None


def words(r):
    """The result in plain words. A result that shows nothing always says what it could have shown."""
    rows = {x["name"]: x for x in r["rows"]}
    out = []
    for name, title in (("mean", "On average"), ("p50", "Median frames"), ("heavy", "The heaviest tenth of the moments"), ("p95", "Slow frames (p95)"), ("p99", "The slowest frames (p99)")):
        x, seen = rows[name], judge(rows[name])
        if seen:
            out.append(f"{title}: {r['what']} were {seen}, by {abs(x['change']):.2f} ms of {x['default']:.2f} "
                       f"(95 % interval {x['low']:+.2f} to {x['high']:+.2f})."
                       + ("" if seen == judge(rows["mean"]) else " The average does not agree, so this line alone may be CHANCE. Believe it only if a second recording shows it too."))
        else:
            out.append(f"{title}: no difference SEEN, which is not the same as none. The change is between {x['low']:+.2f} and {x['high']:+.2f} ms.")
    other = rows.get("other")
    if other and judge(other) and abs(other["change"]) > rows["mean"]["limit"] / 4:  # Less than that decides nothing.
        out.append("CAUTION: passes that this option cannot change differed as well. The two halves did not see the same scene or the same GPU clock, so trust nothing above.")
    out.append("What this recording could detect, in four of five cases: a change of "
               + ", ".join(f"{rows[k]['limit']:.2f} ms at {k}" for k in ("mean", "p50", "p95", "p99")).replace(" at mean", " on average") + ". Anything smaller can hide.")
    s = r["switching"]
    if not s:
        out.append("Too few complete blocks to tell whether switching itself costs time.")
    else:
        x, late = s["frame"], s["late"]
        out.append(("Switching itself COSTS TIME: " if x["low"] > 0 else "Switching itself showed no cost: ")
                   + f"the {LEAD} frames after a switch took {x['cost']:+.2f} ms ({x['low']:+.2f} to {x['high']:+.2f}) compared with borders where nothing switched. "
                   f"Late frames there: {late[0][0]} of {late[0][1]} with a switch, {late[1][0]} of {late[1][1]} without.")
    return out


def show_alternate(r, say):
    say(f"{r['pairs']} pairs of {HALF} + {HALF} frames, one half with default and one with {r['what']}. "
        f"{r['frames']} frames count. The first {LEAD} and the last {TAIL} of each half do not, because their GPU work can overlap the other half.")
    if r["dry"]:
        say("DRY RUN: nothing changed between the halves. Every difference below is an error of the method.")
    for name in r["passes"]:
        say(f"  {name}")
    say(f"{'default':>8} {r['what'].split()[0]:>8} {'change':>8} {'95 % interval':>17} {'detects':>8} | ms, unless named")
    for x in r["rows"]:
        say(f"{x['default']:8.3f} {x['small']:8.3f} {x['change']:+8.3f} {x['low']:+8.3f} {x['high']:+8.3f} {x['limit']:8.3f} | {TITLES[x['name']]}")
    say("")
    for line in words(r):
        say(line)


def longest(path):
    good, bad = P.usable(path)
    if not good:
        raise ValueError("; ".join(f"{n}: {why}" for n, why in bad) or f"No recording at {path}.")
    if good[0].legacy:
        good[0].slow_us = 0
    return good[0]


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("capture", type=Path, help="Passes-….bin of one launch")
    p.add_argument("--quiet", help="seconds a:b after the first present, tickets ta:tb, or local time HH:MM:SS-HH:MM:SS")
    p.add_argument("--fight", help="same form as --quiet")
    p.add_argument("--other", type=Path, help="read the quiet side from a second recording")
    p.add_argument("--timeline", action="store_true", help="only list the recording in steps of 5 seconds, to choose ranges")
    p.add_argument("--abba", action="store_true", help="compare the tile sizes of a recording made with --option effect-tiles-abba. Use --fight for the range")
    p.add_argument("--waits", action="store_true", help="with --abba: read a recording made with --option vertex-waits-abba")
    p.add_argument("--dry", action="store_true", help="with --abba: read a recording made with --option effect-tiles-dry, in which nothing changed")
    p.add_argument("--top", type=int, default=18, help="rows of the pass table")
    p.add_argument("--json", type=Path, help="also write every number to a new file")
    a = p.parse_args()
    try:
        capture = longest(a.capture)
        if a.timeline:
            show_timeline(timeline(capture), print)
            return
        if a.abba:
            r = alternate(capture, a.fight, a.dry, a.waits)
            show_alternate(r, print)
        else:
            r = analyse(capture, a.quiet, a.fight, longest(a.other) if a.other else None)
            show(r, a.top, print)
        if a.json:
            for row in r["rows"] + r.get("shaders", []):
                row.pop("key", None)
            with open(a.json, "x") as f:
                json.dump(r, f, indent=1)
    except (OSError, ValueError) as e:
        sys.exit(f"fight.py: {e}")


if __name__ == "__main__":
    main()
