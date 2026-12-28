#!/usr/bin/env python3
"""Say how evenly a recording moved: slow frames, uneven starts, and a world that stood still. See Motion.md.

fight.py explains what a frame costs. This reads the same Passes file and asks what the motion looked like.

start   The game made the first GPU command buffer of a frame. It read its own clock before that, and no recording
        says when. So this stands for the game's time, but it is not the same.
shown   The picture appeared, as macOS reports it.
age     From start to shown. If it changes from one frame to the next, a moving object was drawn for one moment
        and shown at another. That is what an uneven start looks like on screen, even if the pictures come evenly.
"""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import random
import statistics
import sys

if __name__ == "__main__":
    sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import passes  # noqa: E402

MS = 1000000
BLOCK = 5            # Seconds
HEAVY_MS = 13        # Median GPU time from which a block counts as heavy. A choice, see --heavy.
FEWEST = 30          # Frames a second. A block with fewer shown ones is a load or a hidden window.
AROUND = 6           # Steps on either side that say what is usual
LATE_MS = 2.5
OTHERS = 1.5, 4      # Tolerances that are printed too, so that nobody trusts a result that hangs on one of them
OFF_MS = 4           # About half a refresh at 120 Hz
LONG_MS = passes.LONG_MS
UNEVEN, SOME = .03, .01  # Shares of late starts. A choice: no test with viewers stands behind them.
STILL = .0005        # Share of the drawn pixels that changed in 0.1 s
RESTING = .002       # Below this, a scene is at rest. Torches and the like still move.
EFFECTS = .015       # Share of the pixels of blended effects that changes in 0.1 s of a fight. Walking alone gives a third of it or less.
SCREEN = .1          # A change this big at once is a menu, a map or a load. They cover most of the screen.
SCENE_S = 3          # Seconds on either side that say whether the scene rests by itself
SHORTEST_S = .15
LISTED = 4           # Standstills outside fights that are shown, those in the liveliest scenes first
BEATS = range(6, 41)  # Frames
TRIES, MOST = 200, 40  # MOST: groups of 400 frames that are searched for a beat, those with the most late starts


def quantile(values, q):
    v = sorted(values)
    return v[min(len(v) - 1, int(q * len(v)))] if v else 0.0


# ---- Starts ----

def lateness(steps, tolerance=LATE_MS):
    """[(ms late, made up?) or None] for each step between two starts. None: not late, or nobody knows.

    What is usual comes from pairs of steps. If short and long steps take turns, single ones would say that either kind
    is usual, but each pair has the true pace. A late start is made up if the next one or two come early enough to
    win back at least half of it. If they do not, the game did not start unevenly. It simply got slower.
    """
    pairs = [(a + b) / 2 if a and b else None for a, b in zip(steps, steps[1:])]
    out = []
    for i, step in enumerate(steps):
        near = [p for j in range(max(0, i - AROUND), min(len(pairs), i + AROUND)) if j not in (i - 1, i) and (p := pairs[j])]
        usual = statistics.median(near) if step and len(near) >= AROUND else None
        if usual is None or step - usual <= tolerance:
            out.append(None)
            continue
        after, won = [s - usual for s in steps[i + 1:i + 3] if s], 0
        if after:
            won = -min(after[0], sum(after))
        out.append((step - usual, won >= (step - usual) / 2))
    return out


def beat(sets, lengths):
    """(strength, length) of the steadiest beat in some groups of moments: standard errors above an even spread over eight parts of the beat."""
    best = 0, 0
    for n in lengths:
        total = 0
        for moments in sets:
            total += 8 / len(moments) * sum(k * k for k in Counter([int(x % n * 8 / n) for x in moments]).values()) - len(moments)
        best = max(best, ((total - 7 * len(sets)) / (14 * len(sets)) ** .5, n))
    return best


def cycle(groups, seed=1):
    """The steadiest beat of late starts as dict(frames, strength, chance, clock), or None if there are too few.

    groups: [(first ticket, last ticket, [(ticket, ms) of each late start])] of a few seconds each, because a beat can change.
    chance  Each start is moved by up to 20 frames. That keeps busy moments and removes any beat. This is the share of such
            tries in which some beat was at least as strong.
    clock   The best strength if the starts are counted in time. If something counts frames, that is much weaker.
    """
    groups = sorted((g for g in groups if len(g[2]) >= 8), key=lambda g: -len(g[2]))[:MOST]
    if sum(len(late) for *_, late in groups) < 30:
        return None
    strength, frames = beat([[t for t, _ in late] for *_, late in groups], BEATS)
    rnd, beaten = random.Random(seed), 0
    for _ in range(TRIES):
        moved = [[min(b, max(a, t + rnd.randint(-20, 20))) for t, _ in late] for a, b, late in groups]
        beaten += beat(moved, BEATS)[0] >= strength
    # The same range of beats in time, in finer steps, since a clock need not fit a whole number of frames.
    pace = statistics.median((late[-1][1] - late[0][1]) / (late[-1][0] - late[0][0]) for *_, late in groups)
    clock = beat([[ms / pace for _, ms in late] for *_, late in groups], [BEATS[0] + k / 10 for k in range(10 * len(BEATS))])[0]
    return dict(frames=frames, strength=strength, chance=(beaten + 1) / (TRIES + 1), clock=clock)


# ---- A world that stands still ----

def drawn(frame):
    """{(blended, shader): samples on screen}. The number of a pass is left out, because one more pass moves all after it."""
    covered = frame.covered()
    if covered is None:
        return None
    out = defaultdict(int)
    for (_, state, shader, *_), n in zip(frame.psos(), covered):
        out[state, shader] += n
    return out


def changes(capture):
    """[(from, to, share of all drawn pixels, share of the pixels of effects)] that changed in 0.1 s between detailed frames.

    from and to are places in capture.frames.

    Only frames that were kept by count. The recorder also keeps slow frames, and those can be neighbours. So little
    changes between neighbours that every slow frame would look like a world that stands still.
    """
    draws = [f.head.draws for f in capture.frames if f.head.draws]
    least = statistics.median(draws) / 2 if draws else 0  # Loading screens and menus draw much less than a scene.
    out, prior = [], None
    for i, f in enumerate(capture.frames):
        if f.head.ticket % capture.every or f.head.draws < least:
            continue
        now = drawn(f)
        if now is None:
            prior = None
            continue
        if prior and f.head.ticket - capture.frames[prior[0]].head.ticket == capture.every:
            seconds = (f.head.begin - capture.frames[prior[0]].head.begin) / 1e9
            moved, effects = 0, 0
            for k in {*now, *prior[1]}:
                n = abs(now.get(k, 0) - prior[1].get(k, 0))
                moved += n
                effects += n if k[0] & 1 else 0
            if 0 < seconds < 1:
                rate = .1 / seconds
                out.append((prior[0], i, rate * moved / max(1, sum(now.values())), rate * effects / max(1, sum(v for k, v in now.items() if k[0] & 1))))
        prior = i, now
    return out


def standstills(capture, moved=None):
    """Moments in which frames kept coming but showed the same world.

    kind  fight   The scene around never rested, and effects moved in it. They do that without the player.
          screen  A menu, a map or a load came or went at the same time.
          calm    Anything else. The player may simply have stopped. A camera that stops looks the same as a world that does.
    A standstill is at least as long as from its first to its last equal sample, and shorter than from the sample before to
    the one after.
    """
    moved = changes(capture) if moved is None else moved
    at = lambda i: capture.frames[i].head.begin
    out, i = [], 0
    while i < len(moved):
        if moved[i][2] >= STILL:
            i += 1
            continue
        j = i
        while j + 1 < len(moved) and moved[j + 1][2] < STILL and moved[j + 1][0] == moved[j][1]:
            j += 1
        a, b = moved[i][0], moved[j][1]
        low, high = i, j
        while low and at(a) - at(moved[low - 1][0]) < SCENE_S * 1e9:
            low -= 1
        while high + 1 < len(moved) and at(moved[high + 1][1]) - at(b) < SCENE_S * 1e9:
            high += 1
        # The samples on either side hold the moment of the stop itself, so they say nothing about the scene.
        near = moved[low:max(low, i - 1)] + moved[j + 2:high + 1]
        if at(b) - at(a) >= SHORTEST_S * 1e9 and near:
            before = moved[i - 1][0] if i and moved[i - 1][1] == a else a
            after = moved[j + 1][1] if j + 1 < len(moved) and moved[j + 1][0] == b else b
            resting, effects = sum(n[2] < RESTING for n in near) / len(near), statistics.median(n[3] for n in near)
            beside = [n[2] for n in moved[max(0, i - 2):i] + moved[j + 1:j + 3] if at(a) - at(n[1]) < 3e8 and at(n[0]) - at(b) < 3e8]
            # A gap between the samples also means that the scene went away for a moment.
            screen = before == a or after == b or max(beside, default=0) >= SCREEN
            seconds = (at(b) - at(a)) / 1e9
            out.append(dict(begin=at(a), end=at(b), seconds=seconds, at_most=(at(after) - at(before)) / 1e9, samples=j - i + 1,
                            clock=capture.clock(at(a)), ticket=capture.frames[a].head.ticket, resting=resting,
                            usual=statistics.median(n[2] for n in near), changed=max(n[2] for n in moved[i:j + 1]),
                            next=moved[j + 1][2] if after != b else None, fps=(b - a) / seconds, effects=effects,
                            kind="screen" if screen else "fight" if len(near) >= 20 and resting < .1 and effects >= EFFECTS else "calm"))
        i = j + 1
    return out


# ---- One stretch ----

class Motion:
    def __init__(self, capture):
        self.capture, self.heads = capture, [f.head for f in capture.frames]
        h, follows = self.heads, [False] + [b.ticket == a.ticket + 1 and b.begin > a.begin for a, b in zip(self.heads, self.heads[1:])]
        self.steps = [(h[i].begin - h[i - 1].begin) / 1e6 if ok else None for i, ok in enumerate(follows)]
        self.late = lateness(self.steps)
        self.off = [(b.shown - a.shown - b.begin + a.begin) / 1e6 if ok and a.shown and b.shown else None
                    for a, b, ok in zip([None] + h, h, follows)]
        self.moved = changes(capture)
        self.still = standstills(capture, self.moved)
        self.counted = bool(self.moved)

    def started_late(self, i):
        return bool(self.late[i] and self.late[i][1])

    def blocks(self):
        """[(places of the frames, shown share)] of each five seconds."""
        out = defaultdict(list)
        for i, h in enumerate(self.heads):
            out[(h.begin - self.heads[0].begin) // (BLOCK * 1000 * MS)].append(i)
        return [(v, sum(bool(self.heads[i].shown) for i in v) / len(v)) for _, v in sorted(out.items())]

    def heavy(self, limit=HEAVY_MS):
        """The blocks with a high GPU time, and how many others there are to compare them with."""
        real = [v for v, shown in self.blocks() if shown >= .9 and len(v) >= FEWEST * BLOCK]
        sides = [], []
        for v in real:
            sides[statistics.median(self.heads[i].busy for i in v) < limit * MS].append(v)
        return sides

    def describe(self, runs):
        """Numbers for some stretches of frames, each a list of neighbouring places."""
        runs = [r for r in runs if len(r) > 1]
        every = [i for r in runs for i in r]
        if len(every) < 60:
            raise ValueError("Fewer than 60 frames in this stretch.")
        h, shown = self.heads, []
        for r in runs:
            seen = [h[i].shown for i in r if h[i].shown]
            shown += [(b - a) / 1e6 for a, b in zip(seen, seen[1:]) if b > a]
        steps, off = [i for i in every if self.steps[i]], [abs(self.off[i]) for i in every if self.off[i] is not None]
        if not shown or not steps:
            raise ValueError("No frame of this stretch was shown. The window was hidden, or the recording has no display times.")
        late = {i for i in steps if self.started_late(i)}
        age = [(h[i].shown - h[i].begin) / 1e6 for i in every if h[i].shown > h[i].begin]
        share = lambda some, of: sum(1 for i in of if i in some) / len(of) if of else 0.0
        # The recorder writes details of every n-th frame. Slow frames are kept too, but because they were late, not the other way round.
        n = self.capture.every
        after = [i for i in steps if n > 1 and h[i - 1].ticket % n == 0]
        other = [i for i in steps if n > 1 and h[i - 1].ticket % n]
        p = share(late, steps)
        noise = (p * (1 - p) * (1 / len(after) + 1 / len(other))) ** .5 if after and other else 0
        chunks = [r[k:k + 400] for r in runs for k in range(0, len(r), 400)]
        tolerant = lambda ms: sum(self.steps[i] is not None and x is not None and x[1] for r in runs
                                  for i, x in zip(r, lateness([self.steps[i] for i in r], ms))) / len(steps)
        spans = [(h[r[0]].begin, h[r[-1]].begin) for r in runs]
        return dict(
            seconds=sum(b - a for a, b in spans) / 1e9, frames=len(every), hidden=sum(not h[i].shown for i in every),
            fps=1000 * len(shown) / sum(shown), step={k: quantile(shown, q) for k, q in (("p50", .5), ("p95", .95), ("p99", .99))},
            worst=max(shown), long=sum(x > LONG_MS for x in shown), very_long=sum(x > 2 * LONG_MS for x in shown),
            gpu_ms=statistics.median(h[i].busy for i in every) / 1e6,
            late=p, late_ms=statistics.median(self.late[i][0] for i in late) if late else 0.0,
            slower=sum(bool(self.late[i] and not self.late[i][1]) for i in steps) / len(steps),
            tolerance={ms: tolerant(ms) for ms in OTHERS},
            off={k: quantile(off, q) for k, q in (("p50", .5), ("p95", .95), ("p99", .99))}, far_off=sum(x > OFF_MS for x in off) / max(1, len(off)),
            far_off_at_late=sum(i in late or i - 1 in late for i in every if self.off[i] is not None and abs(self.off[i]) > OFF_MS),
            far_offs=sum(x > OFF_MS for x in off),
            age={k: quantile(age, q) for k, q in (("p50", .5), ("p95", .95))},
            sampled=dict(after=share(late, after), other=share(late, other), sigma=(share(late, after) - share(late, other)) / noise if noise else 0.0),
            cycle=cycle([(h[c[0]].ticket, h[c[-1]].ticket, [(h[i].ticket, h[i].begin / 1e6) for i in c if i in late]) for c in chunks]),
            still=[s for s in self.still if any(a <= s["begin"] < b for a, b in spans)])


# ---- Words ----

def words(r, counted, say):
    percent = lambda x: f"{100 * x:.1f} %"
    minutes = r["seconds"] / 60
    say(f"  Speed    {r['fps']:.0f} pictures a second. Half of the steps were {r['step']['p50']:.1f} ms or shorter, one in 100 was {r['step']['p99']:.1f} ms or longer.")
    if r["long"]:
        say(f"           Steps over {LONG_MS} ms: {r['long']}, or {r['long'] / minutes:.0f} a minute, the longest {r['worst']:.0f} ms. "
            + (f"Freezes, over {2 * LONG_MS} ms: {r['very_long']}. freezes.py names what each one waited for." if r["very_long"] else "These are slow frames, not freezes."))
    if r["late"] >= SOME:
        say(f"  Starts   {'UNEVEN' if r['late'] >= UNEVEN else 'A little uneven'}. {percent(r['late'])} of the frames started late, half of them by {r['late_ms']:.1f} ms or more, and the game made it up at once.")
        say("           Things that move jump back and forth a little, although the pictures come evenly. A higher frame rate does not cure that.")
    else:
        say(f"  Starts   Even. {percent(r['late'])} of the frames started late.")
    c = r["cycle"]
    if c and c["chance"] < .01 and r["late"] >= SOME:
        say(f"           They follow the frame count, most strongly in steps of {c['frames']} frames. " + (
            "Counted in time that beat is much weaker. So something in the game or the renderer causes them that counts frames, not a clock or the network."
            if c["strength"] > 2 * c["clock"] else "This stretch was too steady to tell whether something counts frames or time."))
    aside = (r["far_offs"] - r["far_off_at_late"]) / r["frames"]
    if aside >= SOME:
        say(f"  Pictures {'UNEVEN' if aside >= UNEVEN else 'A little uneven'}. {percent(aside)} appeared over {OFF_MS} ms too early or too late although the game started evenly. "
            "Then look behind the game: at the GPU, or at the way to the display.")
    if abs(r["sampled"]["sigma"]) > 3:
        say(f"           CAREFUL: right after a frame with details {percent(r['sampled']['after'])} started late, else {percent(r['sampled']['other'])}. The recorder may cause a part of it.")
    if not counted:
        say("  World    Not known. Record with --option pixels to see whether the world stood still.")
        return
    kinds = {k: [s for s in r["still"] if s["kind"] == k] for k in ("fight", "calm", "screen")}
    times = lambda v: "once" if len(v) == 1 else f"{len(v)} times"
    if kinds["fight"]:
        say(f"  World    STOOD STILL {times(kinds['fight'])} in the middle of a fight, effects included, although frames kept coming: "
            + ", ".join(f"{s['seconds']:.1f} s at {s['clock']}" for s in sorted(kinds["fight"], key=lambda s: -s["seconds"])[:6]) + ".")
        say("           The game drew the same moment again and again. It may have waited for its server, or it was paused. This file cannot tell. See network.py.")
    else:
        say("  World    Never stood still in the middle of a fight.")
    if kinds["calm"]:
        say(f"           In calm scenes nothing moved {times(kinds['calm'])}. The player may simply have stood still, so that does not count.")


def numbers(r, say):
    say(f"  {r['seconds']:.0f} s, {r['frames']} frames, {r['hidden']} not shown, GPU p50 {r['gpu_ms']:.1f} ms")
    say(f"  shown steps    p50 {r['step']['p50']:.1f}  p95 {r['step']['p95']:.1f}  p99 {r['step']['p99']:.1f}  worst {r['worst']:.1f} ms, over {LONG_MS} ms {r['long']}, over {2 * LONG_MS} ms {r['very_long']}")
    say(f"  late starts    {100 * r['late']:.1f} % over {LATE_MS} ms (" + ", ".join(f"{100 * v:.1f} % over {k} ms" for k, v in r["tolerance"].items())
        + f"), late and not made up {100 * r['slower']:.1f} %")
    say(f"  game to shown  the time between two pictures differs from the time between their starts by p50 {r['off']['p50']:.2f}  p95 {r['off']['p95']:.2f}  p99 {r['off']['p99']:.2f} ms, "
        f"over {OFF_MS} ms in {100 * r['far_off']:.1f} %" + (f" ({r['far_off_at_late']} of these {r['far_offs']} at a late start)" if r["far_offs"] else ""))
    say(f"  frame age      p50 {r['age']['p50']:.1f}  p95 {r['age']['p95']:.1f} ms from start to shown")
    say(f"  recorder       late starts after a frame with details {100 * r['sampled']['after']:.1f} %, else {100 * r['sampled']['other']:.1f} % ({r['sampled']['sigma']:+.1f} standard errors)")
    if r["cycle"]:
        c = r["cycle"]
        say(f"  beat           every {c['frames']} frames with strength {c['strength']:.1f}, chance {c['chance']:.3f}, counted in time {c['clock']:.1f}")
    listed = [s for s in r["still"] if s["kind"] == "fight"] + sorted((s for s in r["still"] if s["kind"] != "fight"), key=lambda s: s["resting"])[:LISTED]
    for s in listed:
        say(f"  stood still    {s['clock']}  {s['kind']:6} {s['seconds']:.2f} to {s['at_most']:.2f} s at {s['fps']:.0f} FPS. Pixels changed in 0.1 s: at most {100 * s['changed']:.3f} %, usually {100 * s['usual']:.2f} %"
            + (f", right after {100 * s['next']:.2f} %" if s["next"] is not None else "") + f". Around it: at rest {100 * s['resting']:.0f} % of the time, effects change by {100 * s['effects']:.1f} %")
    if len(r["still"]) > len(listed):
        say(f"  stood still    {len(r['still']) - len(listed)} more in calm scenes or beside a menu or load, see --json")


def timeline(motion, say):
    say(f"{'from':>9} {'FPS':>5} {'GPU':>5} {'p99':>6} {'>25':>4} {'late':>6} {'off':>6}  stood still")
    for v, shown in motion.blocks():
        try:
            r = motion.describe([v]) if shown >= .5 else None
        except ValueError:
            r = None
        clock = motion.capture.clock(motion.heads[v[0]].begin) or f"{(motion.heads[v[0]].begin - motion.heads[0].begin) / 1e9:.0f} s"
        say(f"{clock:>9} {r['fps']:5.0f} {r['gpu_ms']:5.1f} {r['step']['p99']:6.1f} {r['long']:4} {100 * r['late']:5.1f}% {100 * r['far_off']:5.1f}%  "
            + " ".join(f"{s['seconds']:.1f} s" for s in r["still"] if s["kind"] == "fight") if r else f"{clock:>9}  loading or hidden")


def longest(path):
    """The game's own file of one launch, not that of its patcher. passes.usable would also read the freeze record, which takes a while."""
    found, bad = [], []
    for p in passes.family(path):
        try:
            found.append(passes.read(p))
        except ValueError as e:
            bad.append(f"{p.name}: {e}")
    found = [c for c in found if c.frames]
    if not found:
        raise ValueError("No usable recording. " + "; ".join(bad))
    return max(found, key=lambda c: len(c.frames))


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("capture", type=Path, help="Passes-….bin of one launch")
    p.add_argument("--range", action="append", default=[], metavar="[NAME=]RANGE",
                   help="a stretch to describe, repeatable: seconds a:b after the first frame, tickets ta:tb, or local time HH:MM:SS-HH:MM:SS")
    p.add_argument("--heavy", type=float, default=HEAVY_MS, help=f"median GPU ms from which five seconds count as heavy (default {HEAVY_MS})")
    p.add_argument("--timeline", action="store_true", help="also list the recording in steps of five seconds")
    p.add_argument("--json", type=Path, help="also write every number to a new file")
    a = p.parse_args()
    try:
        motion = Motion(longest(a.capture))
        place, parts, out = {f.head.ticket: i for i, f in enumerate(motion.capture.frames)}, [], {}
        for text in a.range:
            name, _, span = text.rpartition("=")
            parts.append((name or span, [[place[f.head.ticket] for f in passes.pick(motion.capture, span)]]))
        heavy, rest = motion.heavy(a.heavy)
        parts.append((f"all heavy play, {len(heavy)} blocks of {BLOCK} s with a median GPU time of {a.heavy:g} ms or more", heavy))
        parts.append((f"everything else that was shown, {len(rest)} blocks", rest))
        for name, runs in parts:
            print(f"\n{name}")
            try:
                out[name] = r = motion.describe(runs)
            except ValueError as e:
                print(f"  {e}")
                continue
            words(r, motion.counted, print)
            print()
            numbers(r, print)
        if a.timeline:
            print()
            timeline(motion, print)
        if a.json:
            with a.json.open("x") as f:
                json.dump(out, f, indent=1)
    except (OSError, ValueError) as e:
        sys.exit(f"motion.py: {e}")


if __name__ == "__main__":
    main()
