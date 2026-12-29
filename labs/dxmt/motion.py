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
import bisect
from collections import Counter, defaultdict
import json
import math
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
FIGHT = .02          # Effects that change this much in 0.1 s make five seconds a fight. Unlike a GPU time, no faster build moves it.
GAPS = 20, 25, 33, 50
DRAWS, SWAPS = 200, 999  # Random draws for the range of a change, and random swaps that say how often luck does as much
SURE = .01           # Shared by the rows behind one word, such as SMOOTHER
ALIKE = 1.25         # Two scenes whose amount of work differs by more than this are not the same scene
DIRECT_MS, COMPOSED_MS = 4, 6  # From GPU end to screen: 1.3 ms if macOS shows the game's picture itself, about 14 while it draws the screen anew
RAMP_S = 1, 4.5      # That long it does so while it moves the brightness: 2 s, or up to 4 if it turns round. Anything longer stays in.
RAMP_SHARE = .5      # In a ramp 6 to 9 of 10 pictures come late. The others still take the short way.
READ_MIB, NEW_MIB, CUT_MS, SOME_MIB = 100, 300, 100, 50  # A second of loading: that much read or allocated, or a long step and a little of both
SETTLE_S = 5         # After a load the game can hold itself back. Longer than this is not blamed on the load.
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

    def ramps(self):
        """[(first, last)] places of the stretches in which macOS drew the screen anew, as it does while it moves the brightness.

        Then most pictures reach the screen about 14 ms after the GPU is done, and in steps of 8.3 ms. A game that never took
        the short way has no such stretches.
        """
        seen = [i for i, h in enumerate(self.heads) if h.shown and h.last]
        wait = [(self.heads[i].shown - self.heads[i].last) / 1e6 for i in seen]
        if not seen or statistics.median(wait) > DIRECT_MS:
            return []
        at, slow, out = [self.heads[i].shown for i in seen], [0], []
        for x in wait:
            slow.append(slow[-1] + (x > COMPOSED_MS))
        for k, t in enumerate(at):
            a, b = bisect.bisect_left(at, t - 250 * MS), bisect.bisect_right(at, t + 250 * MS)
            if b - a >= 10 and slow[b] - slow[a] >= RAMP_SHARE * (b - a):
                if out and t - at[out[-1][1]] < 500 * MS:
                    out[-1][1] = k
                else:
                    out.append([k, k])
        spread = []
        for a, b in out:
            if RAMP_S[0] <= (at[b] - at[a]) / 1e9 <= RAMP_S[1]:
                near = [k for k in range(bisect.bisect_left(at, at[a] - 250 * MS), bisect.bisect_right(at, at[b] + 250 * MS)) if wait[k] > COMPOSED_MS]
                spread.append((seen[near[0]], seen[near[-1]]))
        return spread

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


# ---- Side by side ----

ROWS = (  # name, key, share or None for the mean, digits, title, from which change on it matters, better is (1 more, -1 less, 0 neither)
    ("fps", "step", None, 1, "pictures a second", 1, 1), ("gpu", "busy", .5, 1, "GPU time of a frame", 0, 0),
    ("idle", "idle", None, 2, "GPU without work, % of the time", .5, -1),
    ("age", "age", .5, 1, "age, first GPU command to screen", .5, -1), ("age95", "age", .95, 1, "  in one of 20 frames over", 1, -1),
    ("done", "done", .5, 1, "age, first GPU command to GPU end", .5, -1), ("done95", "done", .95, 1, "  in one of 20 frames over", 1, -1),
    ("before", "before", .5, 1, "the game's work before that command", .5, -1),
    ("jump", "jump", .5, 2, "change between two steps, p50", .2, -1), ("jump95", "jump", .95, 1, "  p95", .5, -1), ("jump99", "jump", .99, 1, "  p99", .5, -1),
    ("error", "error", .95, 1, "motion error, p95", .5, -1), ("late", "late", None, 1, "late starts, %", 1, -1),
    *((f"gap{ms}", f"gap{ms}", None, 1, f"gaps over {ms} ms, each minute", 0, -1) for ms in GAPS))


def notes(path):
    """The notes of each file that the recorder of stalls wrote in the same launch."""
    import freezes
    for p in passes.family(path.with_name(path.name.replace("Passes-", "Stalls-", 1))) if path.name.startswith("Passes-") else []:
        try:
            data = p.read_bytes()
        except OSError:
            continue
        if len(data) >= freezes.FILE.size and data[:8] == freezes.MAGIC:
            body = memoryview(data)[freezes.FILE.size:]
            yield freezes.NOTE.iter_unpack(body[:len(body) // freezes.NOTE.size * freezes.NOTE.size])


def returned(path, heads):
    """{place: time} when Present gave the game back its thread, for the frames after a long Present.

    The recorder of passes does not know it. That of stalls keeps each call over 5 ms, and shorter ones near slow frames.
    """
    import freezes
    present, best = freezes.KINDS.index("api_present"), {}
    for file in notes(path):
        calls = sorted((n[4], n[5]) for n in file if n[0] == freezes.CALL and n[1] == present)
        begins, found = [a for a, _ in calls], {}
        for i, (h, after) in enumerate(zip(heads, heads[1:])):
            k = bisect.bisect_right(begins, h.request) - 1
            if k >= 0 and h.request <= calls[k][1] <= after.begin:
                found[i + 1] = calls[k][1]
        best = max(best, found, key=len)
    return best


def loads(path, motion):
    """[(first, last)] places of the seconds in which the game loaded, and of the slow ones right after. None without the file of stalls.

    A long step alone is no load, because a freeze looks the same. The disk or new memory must say so as well.
    """
    import freezes
    heads, best = motion.heads, {}
    place = {h.ticket: i for i, h in enumerate(heads)}
    for file in notes(path):
        found = {}
        for n in file:  # The patcher counts its frames from 1 as well, so the time must fit too.
            if n[0] == freezes.FRAME and n[3] in place and abs(n[4] - heads[place[n[3]]].request) < MS:
                found[place[n[3]]] = [n[12] / 2 ** 20, 0]
            elif n[0] == freezes.FRAME_GPU and place.get(n[3]) in found:
                found[place[n[3]]][1] = n[9]
        best = max(best, found, key=len)
    if not best:
        return None
    second, seconds = lambda i: (heads[i].begin - heads[0].begin) // (1000 * MS), {}
    for a, b in zip(sorted(best), sorted(best)[1:]):
        s = seconds.setdefault(second(b), [0, 0, 0, a, b])
        s[0] += max(0, best[b][0] - best[a][0])
        s[1] += abs(best[b][1] - best[a][1]) if best[a][1] and best[b][1] else 0
        s[2], s[4] = max(s[2], (heads[b].begin - heads[a].begin) / 1e6), b
    out = []
    for k, (read, new, step, a, b) in sorted(seconds.items()):
        before = seconds.get(k - 1, (0, 0))
        if read >= READ_MIB or new >= NEW_MIB or step > CUT_MS and read + new + before[0] + before[1] >= SOME_MIB:
            if out and heads[a].begin - heads[out[-1][1]].begin <= 1000 * MS:
                out[-1][1] = b
            else:
                out.append([a, b])
    usual = statistics.median([x for x in motion.steps if x] or [0])
    for o in out:
        end = heads[o[1]].begin + SETTLE_S * 1000 * MS
        while o[1] + 20 < len(heads) and heads[o[1]].begin < end:
            near = range(o[1] + 1, o[1] + 21)
            step = statistics.median(motion.steps[i] or 0 for i in near)
            if step < 1.3 * usual or step < 1.5 * statistics.median(heads[i].busy for i in near) / 1e6:
                break
            o[1] += 10
    return [tuple(o) for o in out]


def aside(motion, loaded):
    """{place: "loads" or "ramps"} of the frames that say nothing about two builds."""
    out = {}
    for kind, stretches in (("ramps", motion.ramps()), ("loads", loaded or [])):
        out.update((i, kind) for a, b in stretches for i in range(a, b + 1))
    return out


def rest(run, out):
    """The parts of a run between the frames that were left out."""
    parts = [[]]
    for i in run:
        if i in out:
            parts.append([])
        else:
            parts[-1].append(i)
    return [p for p in parts if p]


def left_out(motion, out):
    """{kind: (times, seconds, gaps over 25 ms)}. The step to the first frame after a stretch began inside it, so it counts too."""
    found = {}
    for kind in ("loads", "ramps"):
        places = [i for i, k in sorted(out.items()) if k == kind]
        times = sum(i - 1 not in out or out[i - 1] != kind for i in places)
        after = [i + 1 for i in places if i + 1 < len(motion.heads) and i + 1 not in out]
        step = lambda i: (motion.heads[i].shown - motion.heads[i - 1].shown) / 1e6 if i and motion.steps[i] and motion.heads[i].shown and motion.heads[i - 1].shown else 0
        found[kind] = times, sum(motion.steps[i] or 0 for i in places) / 1000, sum(step(i) > LONG_MS for i in places + after)
    return found


def scene(motion, run, heavy=HEAVY_MS):
    """standing, walking or heavy play, by what moved on the screen. Without counted pixels only the GPU time can tell."""
    if not motion.counted:
        return "heavy play" if statistics.median(motion.heads[i].busy for i in run) >= heavy * MS else "the rest"
    inside = [m for m in motion.moved if run[0] <= m[0] and m[1] <= run[-1]]
    if len(inside) < 5:
        return None
    return ("heavy play" if statistics.median(m[3] for m in inside) >= FIGHT else
            "standing" if statistics.median(m[2] for m in inside) < RESTING else "walking")


def piece(motion, run, back):
    """The measurements of one run of neighbouring frames: sorted lists, and sums for the rest."""
    h, out, n = motion.heads, {k: [] for k in ("draws", "busy", "done", "age", "before", "jump", "error", "effects")}, Counter()
    for i in run:
        if h[i].draws:
            out["draws"].append(h[i].draws)
        out["busy"].append(h[i].busy / 1e6)
        if h[i].last > h[i].begin:
            out["done"].append((h[i].last - h[i].begin) / 1e6)
        if h[i].shown > h[i].begin:
            out["age"].append((h[i].shown - h[i].begin) / 1e6)
        if i in back:
            out["before"].append((h[i].begin - back[i]) / 1e6)
        if i == run[0] or not motion.steps[i]:
            continue
        n["starts"] += 1
        n["late"] += motion.started_late(i)
        n["began"] += motion.steps[i]
        n["idle"] += max(0, h[i].first - h[i - 1].last) / 1e6
        if motion.off[i] is None:
            continue
        step = (h[i].shown - h[i - 1].shown) / 1e6
        n["shown"] += 1
        n["time"] += step
        for ms in GAPS:
            n[f"gap{ms}"] += step > ms
        out["error"].append(abs(motion.off[i]))
        if i - 1 != run[0] and motion.off[i - 1] is not None:
            out["jump"].append(abs(step - (h[i - 1].shown - h[i - 2].shown) / 1e6))
    if motion.counted:
        out["effects"] = [100 * m[3] for m in motion.moved if run[0] <= m[0] and m[1] <= run[-1]]
    return dict({k: sorted(v) for k, v in out.items()}, n=n)


def sums(pieces, rows=ROWS):
    """{row: number} of some pieces taken together."""
    n, out, pool = Counter(), {}, {}
    for p in pieces:
        n.update(p["n"])
    for name, key, q, *_ in rows:
        if q:
            if key not in pool:
                pool[key] = sorted(x for p in pieces for x in p[key])
            if v := pool[key]:
                out[name] = v[min(len(v) - 1, int(q * len(v)))]
        elif n["time"] and n["began"]:
            out[name] = (1000 * n["shown"] / n["time"] if name == "fps" else 100 * n["idle"] / n["began"] if name == "idle" else
                         100 * n["late"] / n["starts"] if name == "late" else 60000 * n[key] / n["time"])
    return out


def ranks(values):
    """The place of each value in their order, from 1. Equal ones share the middle of their places."""
    values = list(values)
    v = sorted(values)
    return [(bisect.bisect_left(v, x) + bisect.bisect_right(v, x) + 1) / 2 for x in values]


def beside(a, b, paired=False, seed=1):
    """{row: (first, second, low, high, luck)} of two lists of pieces. paired: a[i] and b[i] were played right after each other.

    low, high  The change in 90 % of random draws of pieces. It depends that much on which seconds were played.
    luck       Each piece has its own value of the row, and only the order of these values counts, so that one load or death
               does not decide. This is the share of random swaps of pieces between the sides that set them at least as far
               apart. Pairs are swapped within themselves, so that a slow drift of the scene does not count. The test is fair,
               but it cannot know whether two launches showed the same scene.
    """
    one, two, rnd, spread = sums(a), sums(b), random.Random(seed), defaultdict(list)
    for _ in range(DRAWS):
        x = [rnd.randrange(len(a)) for _ in a]
        y = x if paired else [rnd.randrange(len(b)) for _ in b]
        x, y = sums([a[i] for i in x]), sums([b[i] for i in y])
        for k in x.keys() & y.keys():
            spread[k].append(y[k] - x[k])
    each, out = [[sums([p]) for p in side] for side in (a, b)], {}

    def luck(name):
        if paired:
            v = [y[name] - x[name] for x, y in zip(*each) if name in x and name in y]
            v = [math.copysign(r, x) if x else 0 for r, x in zip(ranks(map(abs, v)), v)]
            far = lambda v: abs(sum(v))
            swaps = ([x if rnd.random() < .5 else -x for x in v] for _ in range(SWAPS))
        else:
            x, y = ([p[name] for p in side if name in p] for side in each)
            v = ranks(x + y)
            far = lambda v: abs(statistics.fmean(v[len(x):]) - statistics.fmean(v[:len(x)]))
            swaps = (rnd.sample(v, len(v)) for _ in range(SWAPS))
        seen = far(v)
        return (sum(far(w) >= seen - 1e-9 for w in swaps) + 1) / (SWAPS + 1)

    for name, *_, good in ROWS:
        if name in one and name in two:
            v = sorted(spread[name])
            out[name] = (one[name], two[name], v[len(v) // 20], v[-1 - len(v) // 20], luck(name) if good else None)
    return out


def enough(a, b, paired=False):
    """Whether the best possible result would be rare enough to count."""
    ways = 2 ** len(a) if paired else math.comb(len(a) + len(b), len(a))
    return min(len(a), len(b)) > 1 and 2 / ways < SURE / 3


def verdicts(r):
    """[(what, words)]. A change counts if luck seldom does as much and if it is big enough to matter."""
    out = []
    for what, names, better, worse in (("Speed", ("fps",), "FASTER", "SLOWER"), ("Input delay", ("age", "age95", "before"), "SHORTER", "LONGER"),
                                       ("Smoothness", ("jump95", "error", "late"), "SMOOTHER", "LESS SMOOTH"), ("Gaps", ("gap25", "gap33", "gap50"), "FEWER", "MORE")):
        found = []
        for name, _, _, _, title, least, good in ROWS:
            if name in names and name in r:
                a, b, _, _, luck = r[name]
                if luck <= SURE / len(names) and abs(b - a) >= least:
                    found.append((good * (b - a) > 0, f"{title.strip()} {a:.1f} to {b:.1f}"))
        sides = {x[0] for x in found}
        out.append((what, "no clear difference" if not found else (better if sides == {True} else worse if sides == {False} else "MIXED") + ": " + ", ".join(x[1] for x in found)))
    return out


def grouped(motion, runs, back, heavy=HEAVY_MS, out_of=()):
    out = defaultdict(list)
    for run in (part for run in runs for part in rest(run, out_of)):
        if whole(motion, run) and (kind := scene(motion, run, heavy)):
            out[kind].append(piece(motion, run, back))
    return out


def whole(motion, run):
    return len(run) >= 60 and sum(bool(motion.heads[i].shown) for i in run) >= .9 * len(run)


def turns(motion, back, heavy=HEAVY_MS, out_of=()):
    """(off, on) as grouped(), for a launch in which the renderer switched something in blocks of 240 frames.

    Neighbours around one switch are a pair. Without the first 60 frames of each block, and only if both show the same kind of scene.
    A load or a ramp in one of them takes the whole pair out.
    """
    import abba
    sides, runs = (defaultdict(list), defaultdict(list)), defaultdict(list)
    for i, h in enumerate(motion.heads):
        if (h.ticket - 1) % abba.BLOCK >= abba.SETTLE:
            runs[(h.ticket - 1) // abba.BLOCK].append(i)
    for block in range(0, max(runs, default=0), 2):
        two = [runs.get(block, []), runs.get(block + 1, [])]
        if all(whole(motion, run) and not any(i in out_of for i in run) for run in two):
            kinds = {scene(motion, run, heavy) for run in two}
            if len(kinds) == 1 and None not in kinds:
                for k, run in enumerate(two):
                    sides[abba.switched_on((block + k) * abba.BLOCK)][min(kinds)].append(piece(motion, run, back))
    return sides


def table(name, a, b, titles, say, paired=False):
    """Print one group and return its numbers."""
    seconds, r = [sum(p["n"]["time"] for p in side) / 1000 for side in (a, b)], beside(a, b, paired)
    said, scenes = verdicts(r) if enough(a, b, paired) else [], {}
    say(f"\n{name}: {seconds[0]:.0f} s {titles[0]}, {seconds[1]:.0f} s {titles[1]}")
    for what, words in said:
        say(f"  {what:11} {words}")
    if not said:
        say("  Too little play to tell a change from luck. The numbers are only what was seen.")
    for key, title in (("draws", "draws of a frame"), ("effects", "effects that change in 0.1 s, %")):
        v = [[x for p in side for x in p[key]] for side in (a, b)]
        if all(v):
            scenes[title] = x, y = [statistics.median(w) for w in v]
            if max(x, y) > ALIKE * min(x, y) and (key == "draws" or max(x, y) >= 100 * FIGHT):
                say(f"  CAREFUL     Not the same scene: {title.replace(', %', '')} {x:.4g} and {y:.4g}. A part of every change can come from that.")
    say(f"\n  {'':36} {titles[0]:>9} {titles[1]:>9} {'change':>9}   {'90 % of draws':18} luck")
    for key, _, _, digits, title, *_ in ROWS:
        if key in r:
            x, y, low, high, luck = r[key]
            say(f"  {title:36} {x:9.{digits}f} {y:9.{digits}f} {y - x:+9.{digits}f}   {f'{low:+.{digits}f} to {high:+.{digits}f}':18} {'' if luck is None else f'{luck:.3f}'}".rstrip())
    for title, (x, y) in scenes.items():
        say(f"  {title:36} {x:9.4g} {y:9.4g}")
    known = [sum(len(p["before"]) for p in side) / max(1, sum(len(p["age"]) for p in side)) for side in (a, b)]
    say(f"  The game's work before the first GPU command is known for {100 * known[0]:.0f} and {100 * known[1]:.0f} % of the frames"
        + (", those after a long Present." if any(known) else ". Record with --option stalls."))
    return dict(seconds=seconds, rows=r, scenes=scenes, words=dict(said))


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


def ranges(motion, texts):
    """[(name, places)] of what the user asked for."""
    place, out = {f.head.ticket: i for i, f in enumerate(motion.capture.frames)}, []
    for text in texts:
        name, _, span = text.rpartition("=")
        out.append((name or span, [place[f.head.ticket] for f in passes.pick(motion.capture, span)]))
    return out


def pair(motion, a, say):
    """Two recordings, or the two kinds of blocks in one."""
    back, loaded = returned(a.capture, motion.heads), loads(a.capture, motion)
    old = Motion(longest(a.before)) if a.before else None
    if old:
        behind, before = returned(a.before, old.heads), loads(a.before, old)
        if loaded is None or before is None:
            loaded = before = None  # Both sides are cut in the same way or not at all.
        cut_old = aside(old, before)
    cut = aside(motion, loaded)
    if a.turns:
        titles, sides = ("off", "on"), turns(motion, back, a.heavy, cut)
        say("Off and on blocks of 240 frames in one launch. If the renderer switched in other steps, as effect-tiles-abba does, this comparison means nothing.")
    else:
        titles = "before", "now"
        if a.range:
            split = lambda m, texts, b, out_of: {n: [piece(m, run[k:k + 300], b) for run in rest(whole_run, out_of) for k in range(0, len(run), 300) if len(run[k:k + 300]) >= 60]
                                                 for n, whole_run in ranges(m, texts)}
            sides = [split(old, a.before_range, behind, cut_old), split(motion, a.range, back, cut)]
        else:
            if old.counted != motion.counted:
                raise ValueError("Only one of the two was recorded with --option pixels, so their scenes cannot be told apart in the same way. Give ranges.")
            sides = [grouped(m, [v for v, _ in m.blocks()], b, a.heavy, c) for m, b, c in ((old, behind, cut_old), (motion, back, cut))]
        say("Two launches. Nobody can tell from the files whether both sides show the same scene. Two launches of one build show how much that alone changes.")
    amounts = {"before": left_out(old, cut_old), "now": left_out(motion, cut)} if old else {"launch": left_out(motion, cut)}
    if loaded is None:
        for v in amounts.values():
            del v["loads"]  # Nobody looked for them. That is not the same as none.
    say("\nLeft out of everything below, in the whole launch:")
    for kind, title in (("ramps", "Brightness ramps of macOS:"), ("loads", "Loads:")):
        if kind == "loads" and loaded is None:
            say("  Loads are still inside. To find them, " + ("both launches need" if old else "the launch needs") + " --option stalls.")
        else:
            say(f"  {title:28}" + ", ".join(f"{'once' if n == 1 else f'{n} times'}, {s:.0f} s, {g} gaps over {LONG_MS} ms{'' if side == 'launch' else ' ' + side}" for side, (n, s, g) in ((k, v[kind]) for k, v in amounts.items())))
    names = [n for n in ("standing", "walking", "heavy play", "the rest") if any(n in s for s in sides)] or list(sides[0])
    if not names:
        raise ValueError("No five seconds of play were shown.")
    out = dict(left_out=amounts)
    for name in names:
        if not all(s.get(name) for s in sides):
            say(f"\n{name}: only on one side, so there is nothing to compare.")
            continue
        out[name] = table(name, sides[0][name], sides[1][name], titles, say, a.turns)
    if not motion.counted:
        say("\nWithout --option pixels, heavy play is told by its GPU time. A faster build then moves the easier fights out of that group.")
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("capture", type=Path, help="Passes-….bin of one launch")
    p.add_argument("--range", action="append", default=[], metavar="[NAME=]RANGE",
                   help="a stretch to describe, repeatable: seconds a:b after the first frame, tickets ta:tb, or local time HH:MM:SS-HH:MM:SS")
    p.add_argument("--heavy", type=float, default=HEAVY_MS, help=f"median GPU ms from which five seconds count as heavy (default {HEAVY_MS})")
    p.add_argument("--before", type=Path, metavar="FILE", help="compare with this older recording: standing, walking and heavy play side by side")
    p.add_argument("--before-range", action="append", default=[], metavar="NAME=RANGE", help="the stretch of the older recording for the --range of the same name")
    p.add_argument("--turns", action="store_true", help="compare the off and on blocks of one launch made with an abba option")
    p.add_argument("--timeline", action="store_true", help="also list the recording in steps of five seconds")
    p.add_argument("--json", type=Path, help="also write every number to a new file")
    a = p.parse_args()
    if a.turns and (a.before or a.range) or a.before_range and not a.before:
        p.error("--turns stands alone, and --before-range needs --before.")
    if a.before and sorted(x.rpartition("=")[0] for x in a.range) != sorted(x.rpartition("=")[0] for x in a.before_range):
        p.error("With --before, give each --range a --before-range of the same name, or neither.")
    try:
        motion, parts, out = Motion(longest(a.capture)), [], {}
        if a.before or a.turns:
            out = pair(motion, a, print)
        for name, run in [] if out else ranges(motion, a.range):
            parts.append((name, [run]))
        if not out:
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
