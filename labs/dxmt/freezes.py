#!/usr/bin/env python3
"""Name what a DX12 session waited for in every long gap between shown frames.

Reads the file that DXMT_LAB_STALLS writes. Patch 61 records it. The extra time
of a gap is what the presenting thread took longer than in its usual frames
nearby, plus what the GPU took longer, plus what the display took longer. Work
that is there in every frame explains no gap, so only the increase counts.

The word before each cause says how well it is supported:
  same_thread   the presenting thread was inside that call, so the frame had to wait
  via_list      this frame submitted a list that another thread closed just as the pause ended
  via_pipeline  this frame used a pipeline that another thread finished just as the pause ended
  via_lock      the presenting thread waited for a lock whose holder was in it
  gpu_wait      GPU work ended the pause, and the GPU was busy for the time named
  outside       the game's own code or its own wait
  undecided     the presenting thread waited, and the record cannot tell for what
  gpu, display  after the present: GPU time, or the display's own delay
Work on another thread without such a link is an overlap, never a cause.
A cause that covers less than half of the extra time is not named. Time that no
record explains stays unexplained.
"""
import argparse
import bisect
from collections import Counter, defaultdict, namedtuple
import json
from pathlib import Path
import statistics
import struct
import sys
import time

MAGIC = b"LABSTALL"
FILE = struct.Struct("<8s4I5Q")
NOTE = struct.Struct("<BBHI4Q4IQ")
CALL, OUTSIDE, SUM, LIST, ARM, FIRE, PACE, FRAME, FRAME_GPU, END = range(1, 11)
KINDS = ("bridge shader library render_pso compute_pso buffer texture heap residency release upload drawable layer commit "
         "encode gpu_wait cache state api_pipeline api_resource api_heap api_descriptors api_allocator grow api_list "
         "api_record api_execute api_present api_signal api_fence fence_wait slot_wait queue_lock memory_lock api_resize "
         "api_other").split()
# The outermost call names the cause. A wait inside it is named instead of the call.
GROUP = dict(
    shader="pipeline", library="pipeline", render_pso="pipeline", compute_pso="pipeline", api_pipeline="pipeline", state="other_call",
    buffer="resource", texture="resource", heap="resource", residency="resource", api_resource="resource", api_heap="resource",
    upload="resource", release="release", api_descriptors="descriptors", api_allocator="allocator", grow="allocator",
    api_list="recording", api_record="recording", api_execute="submit", commit="submit", encode="submit", api_signal="submit",
    api_present="present", layer="present", api_resize="resize", api_fence="fence_call", cache="cache")
WAITS = {"drawable": "drawable_wait", "gpu_wait": "gpu_wait", "fence_wait": "fence_wait", "slot_wait": "slot_wait",
         "queue_lock": "queue_lock", "memory_lock": "memory_lock"}
MEANING = dict(
    pipeline="shader conversion and pipeline creation", resource="creating buffers, textures or heaps", release="freeing objects",
    descriptors="descriptor work", allocator="command allocator creation or growth", recording="recording a list",
    submit="submitting lists", present="the present call itself", resize="swap chain resize", fence_call="fence calls",
    cache="shader cache access", other_call="other DXMT calls", drawable_wait="waiting for a free drawable",
    gpu_wait="waiting for a command buffer", fence_wait="a blocking fence wait inside DXMT", slot_wait="all 32 submission slots full",
    queue_lock="waiting for another thread's submission", memory_lock="waiting for another thread's allocation",
    short_calls="many DXMT calls under 1 ms", between_calls="the game's own work between short DXMT calls",
    game_working="the game computing, no DXMT call", game_waiting="the game waiting, no DXMT call",
    game_mixed="the game computing or waiting, no DXMT call", first_writes="the game filling an upload buffer it just created",
    fence_event="waiting for the GPU through a fence event", frame_pacing="waiting for the GPU through the frame latency object",
    idle_gpu_wait="waiting for a fence or an earlier frame while the GPU had nothing to do", gpu_work="GPU rendering",
    gpu_late="GPU work that started late, for no recorded reason", display="from the GPU's end to the display",
    not_shown="presents that never reached the display", several="no single cause covers half", unexplained="not explained")
GAME = {"game_working", "game_waiting", "game_mixed", "between_calls", "first_writes"}
MS = 1000000
LONG_MS = 25
PAUSES = {"game_working", "game_waiting", "game_mixed", "first_writes", "fence_event", "frame_pacing", "idle_gpu_wait"}
WAKE = MS         # a thread runs again within this time of what it waited for
SLOTS = 512       # threads the recorder has room for
NEAR = 41         # usual frames that a gap is compared with
SAMPLES = 9       # of those, the ones with details. The recorder keeps one frame in 64
Note = namedtuple("Note", "type kind thread frame begin end self detail cpu wall faults depth extra")
Piece = namedtuple("Piece", "proof cause ns detail")
Usual = namedtuple("Usual", "interval presents step busy parts")


class Frame:
    __slots__ = ("ticket", "thread", "request", "shown", "gpu_end", "busy", "cpu", "process", "faults", "pageins", "read",
                 "enter", "start", "first", "flags", "footprint", "lost", "notes_lost", "refused")

    def __init__(self, n):
        self.ticket, self.thread, self.request, self.shown, self.gpu_end = n.frame, n.thread, n.begin, n.end, n.self
        self.busy, self.cpu, self.process, self.faults, self.pageins, self.read = n.detail, n.cpu, n.wall, n.faults, n.depth, n.extra
        self.enter = self.start = self.first = self.flags = self.footprint = self.lost = self.notes_lost = self.refused = 0


class Recording:
    def __init__(self, path):
        data = Path(path).read_bytes()
        if len(data) < FILE.size or data[:8] != MAGIC:
            raise ValueError("This is not a stall recording.")
        head = FILE.unpack_from(data)
        if head[1] not in (1, 2) or head[2] != NOTE.size:
            raise ValueError("This recording has another version.")
        self.page, self.threshold, self.limit, self.opened, self.wall = head[4], head[6], head[7], head[8], head[9]
        self.counted = head[1] > 1  # Version 1 said nothing about threads without a slot.
        self.torn = (len(data) - FILE.size) % NOTE.size  # an abrupt exit in the last write
        self.frames, self.ended, self.full, self.wrong_clock = [], None, None, 0
        self.threads, self.lists, self.fires, self.paces, self.sums = defaultdict(list), defaultdict(list), [], [], defaultdict(list)
        self.by_ticket, arms, waiting = {}, {}, []
        for i, n in enumerate(map(Note._make, NOTE.iter_unpack(data[FILE.size:len(data) - self.torn]))):
            if n.type == FRAME:
                self.by_ticket[n.frame] = Frame(n)
                self.frames.append(self.by_ticket[n.frame])
                if self.limit and not self.full and FILE.size + i * NOTE.size >= self.limit:
                    self.full = n.frame  # The recorder writes only frame times from here on.
                self.keep(waiting, max(n.begin, n.end))
                waiting = []
            elif n.type == FRAME_GPU and n.frame in self.by_ticket:
                f = self.by_ticket[n.frame]
                f.enter, f.start, f.first, f.flags = n.begin, n.self, n.extra, n.cpu
                f.footprint, f.lost, f.notes_lost = n.wall, n.faults, n.depth
                f.refused = max(0, n.thread - SLOTS) if self.counted else 0
            elif n.type in (CALL, OUTSIDE, SUM):
                waiting.append(n)
            elif n.type == LIST:
                self.lists[n.frame].append(n)
            elif n.type == ARM:
                arms[n.detail] = n
            elif n.type == FIRE:
                self.fires.append(n)
            elif n.type == PACE:
                self.paces.append(n.begin)
            elif n.type == END:
                self.ended = n.begin
        self.keep(waiting, max((max(f.request, f.shown) for f in self.frames[-1:]), default=None))
        self.frames.sort(key=lambda f: f.ticket)
        self.fires = sorted((n.begin, arms[n.detail].thread, arms[n.detail].begin) for n in self.fires if n.detail in arms)
        self.paces.sort()
        self.internal, self.ends, self.long, self.windows = set(), {}, defaultdict(list), defaultdict(list)
        for thread, notes in self.threads.items():
            notes.sort(key=lambda n: n.end)
            self.ends[thread] = [n.end for n in notes]
            if any(n.depth >> 31 for n in notes):
                self.internal.add(thread)
            for n in notes:
                if n.type == CALL:
                    self.long[thread, n.frame].append(n)
        for (thread, _), notes in self.sums.items():
            self.windows[thread] += [n for n in notes if n.kind == 255]
        for notes in self.windows.values():
            notes.sort(key=lambda n: n.end)
        self.returns = {t: [n.end for n in notes] for t, notes in self.windows.items()}
        # Without a count in the file, a full table still shows that later threads had no slot.
        self.refused = max((f.refused for f in self.frames), default=0)
        self.crowded = max([0, *self.threads, *self.windows]) >= SLOTS
        self.gpu_ends = [f.gpu_end for f in self.frames]

    def keep(self, notes, before=None):
        """Notes with a possible time. The counter runs on while the Mac sleeps, so a note across that ends in the future."""
        for n in notes:
            if before and n.end > before + 5000 * MS:
                self.wrong_clock += 1
            elif n.type == SUM:
                self.sums[n.thread, n.frame].append(n)
            else:
                self.threads[n.thread].append(n)

    def gaps_in_notes(self, prev, cur):
        """(notes dropped around a gap, threads without a slot by then, whether details had stopped)."""
        # The count is read when a frame is on screen, so look one frame further on both sides.
        first, last = (self.by_ticket.get(t) for t in (prev.ticket - 2, cur.ticket + 1))
        lost = (last or cur).notes_lost - (first.notes_lost if first else 0)
        return max(0, lost), cur.refused, bool(self.full and cur.ticket >= self.full)

    def gpu(self, a, b):
        """The least time in a range that the GPU was busy for certain."""
        busy = 0
        for i in range(bisect.bisect_right(self.gpu_ends, a), len(self.frames)):
            f = self.frames[i]
            if not f.gpu_end or not f.busy:
                continue
            # Its work ran after its first commit and ended here. How it was spread is not recorded.
            begin = min(f.first or f.gpu_end, f.gpu_end - f.busy * 1000)
            if begin >= b and f.request > b:
                break
            busy += max(0, f.busy * 1000 - max(0, a - begin) - max(0, f.gpu_end - b))
        return min(busy, b - a)

    def clock(self, ns):
        return time.strftime("%H:%M:%S", time.localtime(self.wall + (ns - self.opened) / 1e9))

    def overlapping(self, thread, begin, end):
        """Long calls and pauses of a thread that touch a range. Calls at depth 0 follow each other."""
        out, notes = [], self.threads.get(thread, ())
        for i in range(bisect.bisect_right(self.ends.get(thread, ()), begin), len(notes)):
            n = notes[i]
            if n.begin < end:
                out.append(n)
            elif not n.depth & 0xffff:
                break
        return out

    def timeline(self, thread, begin, end):
        """[(begin, end, calls from outermost to innermost)] without holes."""
        out, stack, at = [], [], begin

        def upto(t):
            nonlocal at
            t = min(max(t, at), end)
            if t > at:
                out.append((at, t, tuple(stack)))
                at = t
        for n in sorted(self.overlapping(thread, begin, end), key=lambda n: (n.begin, n.depth & 0xffff)):
            while stack and stack[-1].end <= n.begin:
                upto(stack[-1].end)
                stack.pop()
            upto(n.begin)
            stack.append(n)
        while stack:
            upto(stack[-1].end)
            stack.pop()
        upto(end)
        return out


def kind(n):
    return KINDS[n.kind] if n.kind < len(KINDS) else "bridge"


def named(stack):
    for n in stack:
        if kind(n) in WAITS:
            return WAITS[kind(n)]
    return GROUP.get(kind(stack[0]), "other_call")


def shader(value):
    return "+".join(f"{v:08x}" for v in (value >> 32, value & 0xffffffff) if v)


def used(n):
    """The least and the most CPU time a thread can have used in a pause. The count covers a little more than the pause."""
    length, wall = n.end - n.begin, max(n.wall * 1000, n.end - n.begin)
    return max(0, n.cpu * 1000 - (wall - length)), min(n.cpu * 1000, length)


class Tally:
    """Time of one thread in a range, by cause. The parts add up to the range."""

    def __init__(self, recording, thread, begin, end):
        self.ns, self.leaf, self.calls, self.pauses, self.shaders = Counter(), defaultdict(Counter), Counter(), [], Counter()
        self.spans = defaultdict(list)
        seen = set()
        for a, b, stack in recording.timeline(thread, begin, end):
            if not stack:
                self.ns["short"] += b - a
            elif stack[-1].type == OUTSIDE:
                self.pauses.append((a, b, stack[-1]))
            else:
                cause = named(stack)
                self.ns[cause] += b - a
                self.spans[cause].append((a, b))
                self.leaf[cause][kind(stack[-1])] += b - a
                for n in stack:
                    if id(n) not in seen:
                        seen.add(id(n))
                        self.calls[cause] += n is stack[0]
                        if kind(n) == "api_pipeline" and n.detail:
                            self.shaders[shader(n.detail)] += n.end - n.begin
        self.thread = thread

    def detail(self, cause):
        out = {}
        if self.calls[cause]:
            out["calls"] = self.calls[cause]
        for k, v in self.leaf[cause].most_common(3):
            if v >= .1 * self.ns[cause] and len(self.leaf[cause]) > 1:
                out[k + "_ms"] = round(v / MS, 1)
        if cause == "pipeline" and self.shaders:
            out["slowest"] = self.shaders.most_common(1)[0][0]
        return out


def short(recording, thread, a, b, room):
    """The calls of a range that are too short for a record of their own.

    Returns the time inside them, the time between them that their number allows, their number, and the
    time by the outermost and by the innermost call. Anything beyond that in the room was not recorded.
    """
    total, count, group, leaf = 0, 0, Counter(), Counter()
    notes = recording.windows.get(thread, ())
    for i in range(bisect.bisect_right(recording.returns.get(thread, ()), a), len(notes)):
        n = notes[i]
        if n.begin >= b:
            break
        share = (min(b, n.end) - max(a, n.begin)) / (n.end - n.begin) if n.end > n.begin else 1
        long = recording.long.get((thread, n.frame), ())
        total += share * max(0, n.self - sum(c.end - c.begin for c in long if not c.depth & 0xffff))
        count += share * n.detail
        for k in recording.sums[thread, n.frame]:
            if k.kind != 255:
                mine = [c for c in long if c.kind == k.kind]
                group[GROUP.get(kind(k), WAITS.get(kind(k), "other_call"))] += share * max(
                    0, k.extra - sum(c.end - c.begin for c in mine if not c.depth & 0xffff))
                leaf[kind(k)] += share * max(0, k.self - sum(c.self for c in mine))
    most = int(count * recording.threshold)
    inside = min(room, int(total), most)
    return inside, min(room - inside, most), round(count), +group, +leaf


def inside(recording, thread, a, b):
    """Time that a thread spent in DXMT in a range, by cause, with its short calls."""
    tally = Tally(recording, thread, a, b)
    ns = Counter({k: v for k, v in tally.ns.items() if k != "short"})
    part, _, _, group, _ = short(recording, thread, a, b, tally.ns["short"])
    if part:
        ns[group.most_common(1)[0][0] if group else "short_calls"] += part
    return ns


def last_return(recording, thread, b):
    """When a thread last left DXMT before a time, as far as recorded."""
    at = 0
    i = bisect.bisect_right(recording.ends.get(thread, ()), b + MS // 20)
    while i and not at:
        i -= 1
        n = recording.threads[thread][i]
        at = n.end if n.type == CALL else 0
    i = bisect.bisect_right(recording.returns.get(thread, ()), b + MS // 20)
    return max(at, recording.windows[thread][i - 1].end if i else 0)


def suspect(recording, thread, a, b, late):
    """Another thread that was in DXMT for at least half of a wait and can have ended it. A hint, not a proof."""
    best = None
    for other in set(recording.threads) | set(recording.windows):
        if other == thread or other in recording.internal:
            continue
        work = inside(recording, other, a, b)
        if sum(work.values()) < (b - a) / 2 or best and sum(work.values()) <= best[0]:
            continue
        cause, left = work.most_common(1)[0][0], b - last_return(recording, other, b)
        ended = left <= WAKE + late
        if not ended:
            # It left DXMT earlier. Only a thread that went on computing can have passed something on.
            i = bisect.bisect_right(recording.ends.get(other, ()), b - left + WAKE)
            after = next((n for n in recording.threads.get(other, ())[i:] if n.type == OUTSIDE), None)
            open_call = any(n.type == CALL for n in recording.overlapping(other, b - WAKE, b))
            if after and not open_call and used(after)[1] < .8 * left:
                continue
        best = sum(work.values()), {"ended_with" if ended else "busy_in": cause, "by_thread": other}
    return best[1] if best else {}


def pause(recording, thread, a, b, n, lists, missing, fresh, deep):
    """[Piece] for a stretch in which a thread made no DXMT call."""
    least, most = used(n)
    if a > n.begin or b < n.end:  # Only a part of the pause is in the range.
        least, most = (round(v * (b - a) / (n.end - n.begin)) for v in (least, most))
    length, out = b - a, []
    # A thread that waited runs again right after what it waited for. It may then compute before its next call.
    late = least if least <= length / 3 else 0
    ended = lambda t: a < t <= b + MS // 2 and b - t <= WAKE + late

    def work(ns):
        if ns > 0:
            out.append(Piece("outside", "game_working", ns, {}))
    if least < .6 * length:
        links = [(l.end, l.detail, "via_list") for l in lists if l.thread == thread and l.detail not in (0, thread) and ended(l.end)]
        links += [(l.self, l.extra, "via_pipeline") for l in lists if l.detail == thread and l.extra not in (0, thread) and ended(l.self)]
        fired = [t for t, who, _ in recording.fires[bisect.bisect_right(recording.fires, (a,)):bisect.bisect_right(recording.fires, (b + MS // 2,))]
                 if who == thread and ended(t)]
        i = bisect.bisect_right(recording.paces, b)
        # Every frame releases the latency object, so its time must fit the CPU time after it.
        paced = [t for t in recording.paces[max(0, i - 1):i] if a < t and abs(b - t - least) <= WAKE]
        if links and max(links)[0] >= max(fired, default=0):
            at, other, proof = max(links)
            at = min(at, b)
            for p in parts(recording, other, a, at, (), missing, 0, deep + 1)[0]:
                out.append(Piece(p.proof if p.proof == "undecided" else proof, p.cause, p.ns, dict(p.detail, thread=other)))
            work(b - at)
            return out
        if fired or paced:
            at = min(max(fired or paced), b)
            busy = recording.gpu(a, at)
            if busy:
                out.append(Piece("gpu_wait", "fence_event" if fired else "frame_pacing", busy, {}))
            if at - a > busy:
                out.append(Piece("undecided", "idle_gpu_wait", at - a - busy, suspect(recording, thread, a, at, 0)))
            work(b - at)
            return out
    if least:
        # Process-wide counts name nobody. A buffer that this thread made for writing and the pages to match do.
        own = sum(c.detail & (1 << 63) - 1 for c in recording.overlapping(thread, a - 1000 * MS, a) if c.type == CALL and c.detail >> 63 and
                  kind(c) in ("api_resource", "api_heap")) >> 20 if fresh >= 32 else 0
        if own >= 32 and fresh >= own / 2 and min(own, fresh) * .15 * MS >= .4 * least:
            out.append(Piece("outside", "first_writes", least, dict(fresh_mib=round(fresh), created_mib=own)))
        else:
            work(least)
    if most > least:
        out.append(Piece("outside", "game_mixed", most - least, {}))
    if length > most:
        hint = suspect(recording, thread, a, b, late) if length - most >= WAKE else {}
        if missing and length - most >= WAKE:
            hint = dict(hint, not_recorded=missing)
        out.append(Piece("undecided" if hint else "outside", "game_waiting", length - most, hint))
    return out


def parts(recording, thread, a, b, lists=(), missing="", fresh=0, deep=0):
    """What a thread did in a range, as pieces that never overlap, and the time without any record."""
    tally, out = Tally(recording, thread, a, b), []
    for cause, ns in tally.ns.items():
        if cause == "short":
            continue
        proof, detail = "same_thread", tally.detail(cause)
        if cause in ("queue_lock", "memory_lock"):
            proof, detail = holder(recording, thread, a, b, cause, detail)
        if cause in WAITS.values():
            detail = dict(detail, gpu_busy_ms=round(sum(recording.gpu(x, y) for x, y in tally.spans[cause]) / MS, 1))
        out.append(Piece(proof, cause, ns, detail))
    if tally.ns["short"]:
        inner, between, count, group, leaf = short(recording, thread, a, b, tally.ns["short"])
        if between and missing != "notes":  # A dropped note could be the pause itself.
            out.append(Piece("outside", "between_calls", between, dict(calls=count)))
        if inner:
            name, ns = group.most_common(1)[0] if group else (None, 0)
            out.append(Piece("same_thread", name if ns >= inner / 2 else "short_calls", inner,
                             {"short_calls": count, **{k + "_ms": round(v / MS, 1) for k, v in leaf.most_common(3) if v >= inner / 10}}))
    for x, y, n in tally.pauses:
        if deep > 1:
            break  # A chain of three threads is not followed.
        out += pause(recording, thread, x, y, n, lists, missing, fresh, deep)
    merged = {}
    for p in sorted(out, key=lambda p: p.ns):
        old = merged.get((p.proof, p.cause))
        merged[p.proof, p.cause] = Piece(p.proof, p.cause, p.ns + (old.ns if old else 0), {**(old.detail if old else {}), **p.detail})
    out = sorted(merged.values(), key=lambda p: -p.ns)
    return out, max(0, b - a - sum(p.ns for p in out))


def holder(recording, thread, a, b, cause, detail):
    waits = [n for n in recording.overlapping(thread, a, b) if n.type == CALL and WAITS.get(kind(n)) == cause and n.detail]
    if not waits:
        return "same_thread", detail
    longest = max(waits, key=lambda n: n.end - n.begin)
    held = inside(recording, longest.detail, longest.begin, longest.end)
    if held:
        name, ns = held.most_common(1)[0]
        if ns >= (longest.end - longest.begin) / 2:
            return "via_lock", dict(detail, thread=longest.detail, holder=name)
    return "same_thread", dict(detail, thread=longest.detail)


class Habit:
    """What is usual around a frame. Long gaps never count as usual."""

    def __init__(self, recording, steps):
        self.recording, self.cache = recording, {}
        self.calm = [(p, c) for p, c in steps if c.shown - p.shown <= LONG_MS * MS] or steps
        self.tickets = [c.ticket for _, c in self.calm]

    def nearest(self, ticket):
        """Usual frames from the nearest to the farthest."""
        right = bisect.bisect_left(self.tickets, ticket)
        left = right - 1
        while left >= 0 or right < len(self.tickets):
            if right >= len(self.tickets) or left >= 0 and ticket - self.tickets[left] <= self.tickets[right] - ticket:
                yield self.calm[left]
                left -= 1
            else:
                yield self.calm[right]
                right += 1

    def details(self, p, c):
        """Time by cause for each present of one usual frame, or nothing if its notes were not kept."""
        if c.ticket not in self.cache:
            r, found = self.recording, None
            if c.thread and p.thread == c.thread and ((c.thread, c.ticket) in r.sums or r.overlapping(c.thread, p.request, c.request)):
                lists = [l for t in range(p.ticket + 1, c.ticket + 1) for l in r.lists.get(t, ())]
                pieces, blank = parts(r, c.thread, p.request, c.request, lists)
                if blank <= .2 * (c.request - p.request):
                    found = Counter()
                    for piece in pieces:
                        found[piece.cause] += piece.ns / (c.ticket - p.ticket)
            self.cache[c.ticket] = found
        return self.cache[c.ticket]

    def usual(self, cur):
        near, samples = [], []
        for i, (p, c) in enumerate(self.nearest(cur.ticket)):
            if i < NEAR:
                near.append((p, c))
            if c.thread == cur.thread and len(samples) < SAMPLES and self.details(p, c) is not None:
                samples.append(self.details(p, c))
            if i >= NEAR and (len(samples) == SAMPLES or i >= 64 * SAMPLES):
                break
        median = lambda f: statistics.median(f(p, c) for p, c in near)
        known = {k: statistics.median(d[k] for d in samples) for k in {k for d in samples for k in d}} if len(samples) >= 3 else None
        return Usual(median(lambda p, c: c.shown - p.shown), median(lambda p, c: c.ticket - p.ticket),
                     median(lambda p, c: (c.request - p.request) / (c.ticket - p.ticket)), median(lambda p, c: c.busy * 1000), known)


class Gap:
    def __init__(self, recording, prev, cur, habit):
        self.prev, self.cur, self.ns, self.recording = prev, cur, cur.shown - prev.shown, recording
        self.usual = usual = habit.usual(cur)
        self.excess = max(0, self.ns - round(usual.interval))
        a, b, thread, presents = prev.request, cur.request, cur.thread, cur.ticket - prev.ticket
        between = [f for f in (recording.by_ticket.get(t) for t in range(prev.ticket, cur.ticket + 1)) if f]
        lists = [l for t in range(prev.ticket + 1, cur.ticket + 1) for l in recording.lists.get(t, ())]
        self.lost, self.refused, self.full = recording.gaps_in_notes(prev, cur)
        crowded = self.refused or recording.crowded or any(not l.detail or l.thread and l.extra and not l.self for l in lists)
        missing = "notes" if self.lost or self.full else "threads" if crowded else ""
        self.moved = len({f.thread for f in between}) > 1
        self.read = max(0, cur.read - prev.read)
        self.pageins = cur.pageins - prev.pageins & 0xffffffff
        self.fresh = (cur.faults - prev.faults & 0xffffffff) * recording.page
        self.process_cpu = cur.process - prev.process & 0xffffffff
        self.submitters = sorted({l.thread for l in lists} - {thread, 0})

        # The presenting thread: only what grew since its usual frames, and never more than its step did.
        out, unknown = [], 0
        grown = max(0, b - a - presents * usual.step)
        if presents > usual.presents:
            out.append(Piece("display", "not_shown", round((presents - usual.presents) * usual.step), dict(presents=presents - 1)))
        if thread and not self.moved:
            pieces, _ = parts(recording, thread, a, b, lists, missing, self.fresh / (1 << 20))
            left, more, before = Counter({k: presents * v for k, v in (usual.parts or {}).items()}), [], []
            for p in pieces:
                # Without details of usual frames, any one part may have filled them. That is the least it grew by.
                before.append(min(p.ns, left[p.cause] if usual.parts is not None else presents * usual.step))
                left[p.cause] -= before[-1]
            # The same ordinary pause can get another name in another frame.
            spare = sum(max(0, left[k]) for k in PAUSES) if usual.parts is not None else 0
            for i, p in enumerate(pieces):
                if p.cause in PAUSES:
                    take = min(spare, p.ns - before[i])
                    before[i], spare = before[i] + take, spare - take
            for p, base in zip(pieces, before):
                if p.ns > base:
                    more.append(p._replace(ns=p.ns - base, detail=dict(p.detail, usual_ms=round(base / MS, 1)) if usual.parts and base >= MS / 2 else p.detail))
            total = sum(p.ns for p in more)
            out += [p._replace(ns=round(p.ns * min(1, grown / total))) for p in more]
            unknown = max(0, grown - total)
        else:
            unknown = grown
        # After the present: only what grew since the last shown frame can lengthen the gap.
        self.gpu = self.after = 0
        if cur.gpu_end and prev.gpu_end:
            self.gpu = (cur.gpu_end - b) - (prev.gpu_end - a)
            self.after = (cur.shown - cur.gpu_end) - (prev.shown - prev.gpu_end)
            out += self.late_gpu(between, usual) if self.gpu > 0 else []
            if self.after > 0:
                out.append(Piece("display", "display", self.after, {}))
        else:
            unknown += max(0, (cur.shown - b) - (prev.shown - a))
        self.pieces = sorted((p for p in out if p.ns >= MS / 10), key=lambda p: -p.ns)
        linked = {(p.detail.get("thread"), p.cause) for p in self.pieces}
        self.overlaps = [o for o in self.others(recording, thread, a, b) if (o[2], o[1]) not in linked]

        # Queued frames can hide a part of all this. Nobody knows which part, so every share shrinks alike.
        total = sum(p.ns for p in self.pieces) + unknown
        scale = min(1, self.excess / total) if total else 0
        self.share = [(p, round(p.ns * scale)) for p in self.pieces]
        self.left = max(0, self.excess - sum(ns for _, ns in self.share))
        top = self.share[0] if self.share else None
        self.cause, self.proof, self.side = "unexplained", "none", "unknown"
        if top and top[1] >= self.excess / 2:
            self.cause, self.proof, self.side = top[0].cause, top[0].proof, side(top[0])
        elif self.left < self.excess / 2:
            self.cause = "several"

    def late_gpu(self, between, usual):
        """Why the GPU finished this frame later after its present than the last shown one."""
        prev, cur, out = self.prev, self.cur, []
        behind = lambda f: max(0, getattr(self.recording.by_ticket.get(f.ticket - 1), "gpu_end", 0) - f.request)
        work = sum(f.busy for f in between[1:]) * 1000 - (len(between) - 1) * usual.busy
        work = round(min(self.gpu, max(0, work) + max(0, behind(cur) - behind(prev))))
        if work > 0:
            out.append(Piece("gpu", "gpu_work", work, dict(gpu_busy_ms=round(cur.busy / 1000, 1))))
        rest = self.gpu - work
        # Metal can hold the presenting thread after the present was counted. The GPU has nothing to do then.
        call = next((n for n in self.recording.overlapping(cur.thread, cur.request, cur.request + 1) if n.type == CALL and not n.depth & 0xffff), None)
        if call and rest > 0:
            tally = Tally(self.recording, cur.thread, cur.request, min(call.end, cur.gpu_end))
            for cause, ns in tally.ns.items():
                if cause != "short" and rest > 0:
                    out.append(Piece("same_thread", cause, min(ns, rest), dict(tally.detail(cause), after_present=1)))
                    rest -= out[-1].ns
        if rest > 0:
            out.append(Piece("undecided", "gpu_late", rest, dict(gpu_busy_ms=round(cur.busy / 1000, 1))))
        return out

    @staticmethod
    def others(recording, thread, a, b):
        out = []
        for other in set(recording.threads) | set(recording.windows):
            if other != thread and other not in recording.internal:
                out += [(ns, cause, other) for cause, ns in inside(recording, other, a, b).items() if ns >= 2 * MS]
        return sorted(out, reverse=True)[:4]

    def doubts(self):
        """What the recorder missed around this gap, in words."""
        out = [f"{self.lost} notes were dropped here"] if self.lost else []
        out += [f"{self.refused} threads had no slot and were not recorded"] if self.refused else []
        out += ["the size limit was reached, so there are no details"] if self.full else []
        out += ["the presenting thread changed, so its work cannot be compared"] if self.moved else []
        out += ["the presenting thread was not recorded"] if not self.cur.thread else []
        return out

    def words(self, p):
        extra = " ".join(f"{k}={v}" for k, v in p.detail.items())
        return f"{p.ns / MS:.1f} ms {p.proof}:{p.cause}" + (f" ({extra})" if extra else "")

    def line(self):
        """The one-line form that passes.py also reads."""
        named = self.proof != "none"
        parts = [f"LABGAP n={self.cur.ticket} cause={self.cause} proof={self.proof} gap_ms={self.ns / MS:.1f} extra_ms={self.excess / MS:.1f}"]
        if named:
            top = self.pieces[0]
            parts += [f"cause_ms={top.ns / MS:.1f}"] + [f"{k}={v}" for k, v in top.detail.items()]
            if self.read >= 1 << 20 and top.cause in GAME:
                parts.append(f"disk_read_mib={self.read >> 20}")
        parts += [f"also_{p.cause}_ms={p.ns / MS:.1f}" for p in self.pieces[named:3] if p.ns >= 2 * MS]
        if self.left >= MS:
            parts.append(f"unexplained_ms={self.left / MS:.1f}")
        parts += [f"overlap_{c}_ms={ns / MS:.1f}" for ns, c, _ in self.overlaps[:1]]
        if self.lost or self.refused or self.full:
            parts.append("incomplete=1")
        return " ".join(parts)

    def data(self, recording):
        return dict(ticket=self.cur.ticket, at_s=(self.cur.request - recording.frames[0].request) / 1e9, clock=recording.clock(self.cur.request),
                    gap_ms=self.ns / MS, usual_ms=self.usual.interval / MS, excess_ms=self.excess / MS, cause=self.cause, proof=self.proof, side=self.side,
                    present_step_ms=(self.cur.request - self.prev.request) / MS, gpu_change_ms=self.gpu / MS, display_change_ms=self.after / MS,
                    parts=[dict(proof=p.proof, cause=p.cause, side=side(p), ms=p.ns / MS, counted_ms=ns / MS, **p.detail) for p, ns in self.share],
                    unexplained_ms=self.left / MS, overlaps=[dict(cause=c, ms=ns / MS, thread=t) for ns, c, t in self.overlaps],
                    disk_read_mib=self.read / (1 << 20), fresh_memory_mib=self.fresh / (1 << 20), pageins=self.pageins, not_recorded=self.doubts(),
                    process_cpu_ms=self.process_cpu / 1000, submitting_threads=self.submitters, present_thread=self.cur.thread)


def pairs(frames):
    """Neighbouring shown frames. A ticket that was never recorded hides a display time, so nothing is measured across it."""
    prior = ticket = None
    for f in frames:
        if ticket is not None and f.ticket != ticket + 1:
            prior = None
        ticket = f.ticket
        if not f.shown:
            continue  # Never displayed. The gap across it is real.
        if prior is not None and f.shown > prior.shown and f.request > prior.request:
            yield prior, f
        prior = f


def scenes(recording, steps):
    """A guess for each second: heavy loading is a scene change, much more GPU work than usual a fight."""
    start, table = recording.frames[0].request, defaultdict(lambda: [0, 0, []])
    for p, c in steps:
        row = table[(c.request - start) // 1000000000]
        row[0] += max(0, c.read - p.read)
        row[1] += abs(c.footprint - p.footprint)
        row[2].append(c.busy)
    if not table:
        return lambda f: "quiet"
    usual = sorted(statistics.median(r[2]) for r in table.values())[len(table) // 4]
    label = {}
    for s, (read, memory, busy) in table.items():
        label[s] = "scene" if read >= 16 << 20 or memory >= 192 else "fight" if statistics.median(busy) >= 1.3 * usual else "quiet"
    near = {s for s in label if any(label.get(s + d) == "scene" for d in (-1, 0, 1))}
    return lambda f: "scene" if (f.request - start) // 1000000000 in near else label.get((f.request - start) // 1000000000, "quiet")


def ranges(text):
    out = []
    for part in text.split(","):
        a, _, b = part.partition("-")
        out.append((float(a), float(b)))
        if out[-1][1] <= out[-1][0]:
            raise argparse.ArgumentTypeError("Give seconds such as 60-95,120-140.")
    return out


def rates(steps):
    gaps, seen = [(c.shown - p.shown) / MS for p, c in steps], sum(c.shown - p.shown for p, c in steps)
    minutes = seen / 6e10
    if not minutes:
        return None
    return dict(minutes=minutes, frames=len(gaps), median_ms=statistics.median(gaps), longest_ms=max(gaps),
                **{f"over_{k}_ms_per_minute": sum(g > k for g in gaps) / minutes for k in (25, 50, 100)},
                excess_over_20_ms_per_minute=sum(max(0, g - 20) for g in gaps) / minutes)


def analyse(recording, fight=None, scene=None):
    if len(recording.frames) < 3:
        raise ValueError("The recording has fewer than three frames.")
    steps = list(pairs(recording.frames))
    if not steps:
        raise ValueError("The recording has no pair of shown frames.")
    normal = statistics.median(c.shown - p.shown for p, c in steps)
    if fight or scene:
        start, given = recording.frames[0].request, dict(fight=fight or (), scene=scene or ())
        where = lambda f: next((k for k, v in given.items() if any(a <= (f.request - start) / 1e9 < b for a, b in v)), "quiet")
    else:
        where = scenes(recording, steps)
    gaps, groups, habit = [], defaultdict(list), Habit(recording, steps)
    for p, c in steps:
        place = where(c)
        groups[place].append((p, c))
        if c.shown - p.shown > LONG_MS * MS:
            g = Gap(recording, p, c, habit)
            g.place = place
            gaps.append(g)
    totals, hints = defaultdict(lambda: [0, 0]), Counter()
    for g in gaps:
        for p, ns in g.share:
            totals[side(p), p.proof, p.cause][0] += ns
            if p.proof == "undecided":
                hints[p.detail.get("ended_with") or p.detail.get("busy_in") or "", "ended_with" in p.detail] += ns / MS
        if g.left > 0:
            totals["unknown", "none", "unexplained"][0] += g.left
        totals[g.side, g.proof, g.cause][1] += 1
    tickets = [f.ticket for f in recording.frames]
    return dict(normal_ms=normal / MS, guessed=not (fight or scene), gaps=gaps,
                totals=sorted(((k, v[0] / MS, v[1]) for k, v in totals.items()), key=lambda x: -x[1]),
                hints=sorted(((*k, v) for k, v in hints.items() if k[0]), key=lambda x: -x[2]), rates={k: rates(groups[k]) for k in ("fight", "scene", "quiet") if groups[k]}, all=rates(steps),
                missing=tickets[-1] - tickets[0] + 1 - len(tickets), notes_lost=max(f.notes_lost for f in recording.frames),
                hidden=sum(not f.shown for f in recording.frames), not_recorded=doubts(recording, tickets[-1] - tickets[0] + 1 - len(tickets), sum(g.moved for g in gaps)))


def doubts(recording, missing, moved):
    """What this recording cannot show, in words."""
    lost, out = max(f.notes_lost for f in recording.frames), []
    if recording.refused:
        out.append(f"{recording.refused} threads found all {SLOTS} slots taken. What they did is missing, so waits of the game are undecided from then on.")
    elif recording.crowded:
        out.append(f"All {SLOTS} thread slots were used. Any later thread is missing, so waits of the game are undecided.")
    elif not recording.counted:
        out.append(f"This driver did not say whether more than {SLOTS} threads called it. Any beyond that are missing.")
    if lost:
        out.append(f"{lost} notes were dropped because the writer fell behind.")
    if missing:
        out.append(f"{missing} presents have no times. No gap is measured across them.")
    if moved:
        out.append(f"The presenting thread changed in {moved} gaps. Its work is unexplained there.")
    if recording.full:
        out.append(f"The size limit was reached at frame {recording.full}, {recording.clock(recording.by_ticket[recording.full].request)}. "
                   "Later gaps have no details and stay unexplained.")
    if recording.wrong_clock:
        out.append(f"{recording.wrong_clock} notes ended in the future and were left out. The Mac probably slept.")
    if recording.ended:
        out.append(f"The recording ended at {recording.clock(recording.ended)}, when a second window or queue presented.")
    if recording.torn:
        out.append("The file ends inside a note. The game stopped abruptly.")
    return out


def side(p):
    """Where a part of a gap was spent. The cause decides, whichever thread it was on."""
    if p.proof == "undecided":
        return "undecided"
    if p.cause in GAME:
        return "outside DXMT"
    if p.proof == "display":
        return "after the frame"
    if p.cause in ("fence_event", "frame_pacing", "gpu_work") or p.cause in WAITS.values() and p.detail.get("gpu_busy_ms", 0) * MS >= p.ns / 2:
        return "GPU"
    return "inside DXMT"


def report(recording, r, top=12, out=sys.stdout):
    say = lambda *a: print(*a, file=out)
    all_ = r["all"]
    say(f"{all_['frames']} display intervals over {all_['minutes']:.1f} minutes. Usual interval {r['normal_ms']:.1f} ms. "
        f"{len(r['gaps'])} gaps over {LONG_MS} ms.")
    for line in r["not_recorded"] or ["Every thread, note and present was recorded."]:
        say("NOT RECORDED: " * bool(r["not_recorded"]) + line)
    say("\nWorst gaps. Each part is the increase over the usual frames nearby. Queued frames can hide some of it.")
    for g in sorted(r["gaps"], key=lambda g: -g.ns)[:top]:
        say(f"\n{g.ns / MS:7.1f} ms  frame {g.cur.ticket}  {recording.clock(g.cur.request)}  {g.place:5}  "
            f"{g.side}: {g.proof}:{g.cause}  {MEANING.get(g.cause, '')}")
        for p in g.pieces[:4]:
            if p.ns >= MS:
                say("           " + g.words(p))
        if g.left >= MS:
            say(f"           {g.left / MS:.1f} ms unexplained")
        if g.overlaps:
            say("           overlap only: " + ", ".join(f"{c} {ns / MS:.1f} ms on thread {t}" for ns, c, t in g.overlaps))
        notes = [f"{g.read / (1 << 20):.0f} MiB read from disk"] if g.read >= 1 << 20 else []
        notes += [f"{g.pageins} page-ins"] if g.pageins >= 64 else []
        notes += [f"{g.fresh / (1 << 20):.0f} MiB of memory touched for the first time by some thread"] if g.fresh >= 32 << 20 else []
        notes += [f"submitted by threads {g.submitters}"] if g.submitters else []
        notes += g.doubts()
        if notes:
            say("           " + ", ".join(notes))
    say(f"\nExtra time in gaps over {LONG_MS} ms, by cause. The second column counts the gaps named after it")
    say(f"{'ms':>9} {'gaps':>5}  where            cause")
    for (where, proof, cause), ms, count in r["totals"]:
        say(f"{ms:9.1f} {count:5}  {where:15}  {proof}:{cause}  {MEANING.get(cause, '')}")
    for cause, ended, ms in r["hints"]:
        say(f"Up to {ms:.1f} ms of the undecided time passed while another thread was in DXMT ({MEANING.get(cause, cause)})"
            f"{' and ended as that did' if ended else ''}. The game may have waited for it.")
    say(f"\nPer minute{' (fights and scene changes are guessed from GPU load and loading)' if r['guessed'] else ''}")
    say(f"{'':7}{'minutes':>8}{'>25 ms':>8}{'>50 ms':>8}{'>100 ms':>8}{'longest':>9}{'past 20 ms':>12}")
    for name, v in [*r["rates"].items(), ("all", all_)]:
        say(f"{name:7}{v['minutes']:8.2f}{v['over_25_ms_per_minute']:8.1f}{v['over_50_ms_per_minute']:8.1f}{v['over_100_ms_per_minute']:8.1f}"
            f"{v['longest_ms']:9.1f}{v['excess_over_20_ms_per_minute']:12.1f}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("recording", type=Path)
    parser.add_argument("--fight", type=ranges, metavar="A-B", help="seconds from the start of the recording, separated by commas")
    parser.add_argument("--scene", type=ranges, metavar="A-B", help="the same for scene changes")
    parser.add_argument("--top", type=int, default=12)
    form = parser.add_mutually_exclusive_group()
    form.add_argument("--json", action="store_true")
    form.add_argument("--lines", action="store_true", help="one LABGAP line for each gap, as passes.py reads them")
    a = parser.parse_args()
    try:
        recording = Recording(a.recording)
        result = analyse(recording, a.fight, a.scene)
    except (OSError, ValueError) as error:
        raise SystemExit(str(error))
    if a.lines:
        for g in result["gaps"]:
            print(g.line())
    elif a.json:
        print(json.dumps({**result, "gaps": [dict(g.data(recording), place=g.place) for g in result["gaps"]],
                          "totals": [dict(side=k[0], proof=k[1], cause=k[2], ms=ms, gaps=n) for k, ms, n in result["totals"]]}, indent=1))
    else:
        report(recording, result, a.top)


if __name__ == "__main__":
    main()
