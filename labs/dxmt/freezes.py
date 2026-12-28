#!/usr/bin/env python3
"""Name what a DX12 session waited for in every long gap between shown frames.

Reads the file that DXMT_LAB_STALLS writes. Patch 61 records it. A gap is split
along the thread that presents, from the previous shown frame's present to this
one, then into GPU work and the time from the GPU's end to the display.

The word before each cause says how well it is supported:
  same_thread   the presenting thread was inside that call, so the frame had to wait
  via_list      this frame submitted a list that another thread closed after it
  via_pipeline  this frame used a pipeline that another thread finished after it
  via_lock      the presenting thread waited for a lock whose holder was in it
  gpu_wait      an event for GPU work woke the presenting thread
  outside       the presenting thread made no DXMT call. A renderer patch cannot shorten it, unless
                ended_with says that another thread finished DXMT work just as the game woke up.
                The game may have waited for that thread, but its own locks are not recorded
  gpu, display  after the present: GPU time, or the display's own delay
Work on another thread without such a link is an overlap, never a cause.
A gap whose causes cover less than half of its extra time stays unexplained.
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
    game_mixed="the game, no DXMT call", first_writes="the game filling fresh memory", fence_event="waiting for the GPU through a fence event",
    frame_pacing="waiting for the frame latency object", gpu_work="GPU rendering", gpu_late="GPU work that started late",
    display="from the GPU's end to the display", unexplained="not explained")
MS = 1000000
LONG_MS = 25
Note = namedtuple("Note", "type kind thread frame begin end self detail cpu wall faults depth extra")
Piece = namedtuple("Piece", "proof cause ns detail")


class Frame:
    __slots__ = ("ticket", "thread", "request", "shown", "gpu_end", "busy", "cpu", "process", "faults", "pageins", "read",
                 "enter", "start", "first", "flags", "footprint", "lost", "notes_lost")

    def __init__(self, n):
        self.ticket, self.thread, self.request, self.shown, self.gpu_end = n.frame, n.thread, n.begin, n.end, n.self
        self.busy, self.cpu, self.process, self.faults, self.pageins, self.read = n.detail, n.cpu, n.wall, n.faults, n.depth, n.extra
        self.enter = self.start = self.first = self.flags = self.footprint = self.lost = self.notes_lost = 0


class Recording:
    def __init__(self, path):
        data = Path(path).read_bytes()
        if len(data) < FILE.size or data[:8] != MAGIC:
            raise ValueError("This is not a stall recording.")
        head = FILE.unpack_from(data)
        if head[1] != 1 or head[2] != NOTE.size:
            raise ValueError("This recording has another version.")
        self.page, self.threshold, self.opened, self.wall = head[4], head[6], head[8], head[9]
        self.torn = (len(data) - FILE.size) % NOTE.size  # an abrupt exit in the last write
        self.frames, self.ended = [], None
        self.threads, self.lists, self.fires, self.paces, self.sums = defaultdict(list), defaultdict(list), [], [], defaultdict(list)
        arms, by_ticket = {}, {}
        for n in map(Note._make, NOTE.iter_unpack(data[FILE.size:len(data) - self.torn])):
            if n.type == FRAME:
                by_ticket[n.frame] = Frame(n)
                self.frames.append(by_ticket[n.frame])
            elif n.type == FRAME_GPU and n.frame in by_ticket:
                f = by_ticket[n.frame]
                f.enter, f.start, f.first, f.flags = n.begin, n.self, n.extra, n.cpu
                f.footprint, f.lost, f.notes_lost = n.wall, n.faults, n.depth
            elif n.type in (CALL, OUTSIDE):
                self.threads[n.thread].append(n)
            elif n.type == SUM:
                self.sums[n.thread, n.frame].append(n)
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
        self.frames.sort(key=lambda f: f.ticket)
        self.fires = sorted((n.begin, arms[n.detail].thread, arms[n.detail].begin) for n in self.fires if n.detail in arms)
        self.paces.sort()
        self.internal, self.ends, self.longest = set(), {}, {}
        for thread, notes in self.threads.items():
            notes.sort(key=lambda n: n.end)
            self.ends[thread] = [n.end for n in notes]
            if any(n.depth >> 31 for n in notes):
                self.internal.add(thread)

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


def usage(n):
    """Whether a thread computed, waited or both during one pause. The CPU time covers a little more than the pause."""
    length, wall = (n.end - n.begin) / 1000, max(n.wall, (n.end - n.begin) / 1000)
    least, most = max(0, n.cpu - (wall - length)), min(n.cpu, length)
    return "working" if least >= .6 * length else "waiting" if most <= .3 * length else "mixed"


class Tally:
    """Time of one thread in a range, by cause. The parts add up to the range."""

    def __init__(self, recording, thread, begin, end):
        self.ns, self.leaf, self.calls, self.pauses, self.shaders = Counter(), defaultdict(Counter), Counter(), [], Counter()
        seen = set()
        for a, b, stack in recording.timeline(thread, begin, end):
            if not stack:
                self.ns["short"] += b - a
            elif stack[-1].type == OUTSIDE:
                self.pauses.append((a, b, stack[-1]))
            else:
                cause = named(stack)
                self.ns[cause] += b - a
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


def ended_with(recording, thread, a, b):
    """DXMT work that filled at least half of a pause on another thread and ended as the pause did. A hint, not a proof."""
    best = None
    for other, ends in recording.ends.items():
        i = bisect.bisect_right(ends, b + MS // 20) - 1
        if other == thread or other in recording.internal or i < 0 or ends[i] < b - MS // 2:
            continue
        last = recording.threads[other][i]
        work = Counter({c: ns for c, ns in Tally(recording, other, a, b).ns.items() if c != "short"})
        if last.type == CALL and work:
            cause, ns = work.most_common(1)[0]
            if ns >= (b - a) / 2 and (not best or ns > best[0]):
                best = ns, dict(ended_with=cause, by_thread=other)
    return best[1] if best else {}


def split_pause(recording, prev, cur, thread, a, b, n, lists):
    """What ended one pause of the presenting thread."""
    state, length, out = usage(n), b - a, []
    slack = MS // 2
    # The last list or pipeline of this frame that was not ready when the pause began.
    links = [(l.end, l.detail, "via_list") for l in lists if l.thread == thread and l.detail not in (0, thread) and a < l.end <= b + slack]
    links += [(l.self, l.extra, "via_pipeline") for l in lists if l.detail == thread and l.extra not in (0, thread) and a < l.self <= b + slack]
    if state != "working" and links:
        at, other, proof = max(links)
        at = min(at, b)
        tally = Tally(recording, other, a, at)
        for cause, ns in tally.ns.items():
            if cause != "short":
                out.append(Piece(proof, cause, ns, dict(thread=other, **tally.detail(cause))))
        # That thread worked for the game, or short calls hide the rest.
        rest = at - a - sum(p.ns for p in out)
        if rest:
            worker = Counter()
            for x, y, m in tally.pauses:
                worker["game_" + usage(m)] += y - x
            worker["short_calls"] += tally.ns["short"]
            out += [Piece(proof, c, v, dict(thread=other)) for c, v in worker.items() if v]
        if b > at:
            out.append(Piece("outside", "game_" + state, b - at, {}))
        return out
    fired = [(t, armed) for t, who, armed in recording.fires[bisect.bisect_left(recording.fires, (a,)):bisect.bisect_right(recording.fires, (b + 1,))]
             if who == thread and b - t <= 2 * MS]
    if state == "waiting" and fired:
        return [Piece("gpu_wait", "fence_event", length, dict(gpu_busy_ms=round(cur.busy / 1000, 1)))]
    if state == "waiting":
        i = bisect.bisect_right(recording.paces, b)
        if i and a <= recording.paces[i - 1] and b - recording.paces[i - 1] <= MS:
            return [Piece("gpu_wait", "frame_pacing", length, dict(gpu_busy_ms=round(cur.busy / 1000, 1)))]
        return [Piece("outside", "game_waiting", length, ended_with(recording, thread, a, b))]
    # 256 MiB of first writes took about 40 ms here. The count is for the whole process.
    fresh = (cur.faults - prev.faults & 0xffffffff) * recording.page / (1 << 20)
    if fresh >= 32 and fresh * .15 * MS >= .4 * length:
        return [Piece("outside", "first_writes", length, dict(fresh_mib=round(fresh)))]
    return [Piece("outside", "game_" + state, length, {})]


class Gap:
    def __init__(self, recording, prev, cur, normal):
        self.prev, self.cur, self.ns = prev, cur, cur.shown - prev.shown
        self.excess = max(0, self.ns - normal)
        a, b, thread = prev.request, cur.request, cur.thread
        lists = [l for t in range(prev.ticket + 1, cur.ticket + 1) for l in recording.lists.get(t, ())]
        pieces, tally = [], Tally(recording, thread, a, b)
        self.moved = prev.thread != cur.thread
        for cause, ns in tally.ns.items():
            if cause == "short":
                continue
            proof, detail = "same_thread", tally.detail(cause)
            if cause in ("queue_lock", "memory_lock"):
                proof, detail = self.holder(recording, thread, a, b, cause, detail)
            pieces.append(Piece(proof, cause, ns, detail))
        if tally.ns["short"]:
            # Calls under a millisecond, and the game's work between them. Totals tell them apart.
            inside, count, short, leaf = self.short(recording, thread, a, b, tally)
            # Each stretch between two calls was under the threshold, or it would have its own record.
            # So the number of calls bounds what they can explain. Anything longer went unrecorded.
            between = min(tally.ns["short"] - inside, count * recording.threshold)
            pieces.append(Piece("outside", "between_calls", between, dict(calls=count)))
            name, ns = short.most_common(1)[0] if short else (None, 0)
            pieces.append(Piece("same_thread", name if ns >= inside / 2 else "short_calls", inside,
                                {"short_calls": count, **{k + "_ms": round(v / MS, 1) for k, v in leaf.most_common(3) if v >= inside / 10}}))
        for x, y, n in tally.pauses:
            pieces += split_pause(recording, prev, cur, thread, x, y, n, lists)
        merged = {}
        for p in pieces:
            old = merged.get((p.proof, p.cause))
            merged[p.proof, p.cause] = Piece(p.proof, p.cause, p.ns + (old.ns if old else 0), {**p.detail, **(old.detail if old else {})})
        # After the present: only what grew since the last shown frame can lengthen the gap.
        self.gpu = self.after = 0
        if cur.gpu_end and prev.gpu_end:
            self.gpu = (cur.gpu_end - cur.request) - (prev.gpu_end - prev.request)
            self.after = (cur.shown - cur.gpu_end) - (prev.shown - prev.gpu_end)
            if self.gpu > 0:
                work = cur.busy * 1000 >= self.gpu / 2
                merged["gpu", 0] = Piece("gpu", "gpu_work" if work else "gpu_late", self.gpu, dict(gpu_busy_ms=round(cur.busy / 1000, 1)))
            if self.after > 0:
                merged["display", 0] = Piece("display", "display", self.after, {})
        self.pieces = sorted((p for p in merged.values() if p.ns >= MS / 10), key=lambda p: -p.ns)
        linked = {(p.detail.get("thread"), p.cause) for p in self.pieces}
        self.overlaps = [o for o in self.others(recording, thread, a, b) if (o[2], o[1]) not in linked]
        self.read = max(0, cur.read - prev.read)
        self.pageins = cur.pageins - prev.pageins & 0xffffffff
        self.fresh = (cur.faults - prev.faults & 0xffffffff) * recording.page
        self.process_cpu = cur.process - prev.process & 0xffffffff
        self.submitters = sorted({l.thread for l in lists} - {thread, 0})
        # Give the extra time to the longest parts first. What is left has no cause.
        self.share, left = [], self.excess
        for p in self.pieces:
            if left <= 0:
                break
            self.share.append((p, min(left, p.ns)))
            left -= min(left, p.ns)
        top = self.pieces[0] if self.pieces else None
        self.cause = top.cause if top and top.ns >= self.excess / 2 else "unexplained"
        self.proof = top.proof if self.cause != "unexplained" else "none"
        self.left = left

    def short(self, recording, thread, a, b, tally):
        """Time and number of the calls too short for a record of their own, by the outermost and by the innermost call."""
        total, count, group, leaf = 0, 0, Counter(), Counter()
        for t in range(self.prev.ticket + 1, self.cur.ticket + 1):
            for n in recording.sums.get((thread, t), ()):
                if n.kind == 255:
                    total, count = total + n.self, count + n.detail
                else:
                    group[GROUP.get(kind(n), WAITS.get(kind(n), "other_call"))] += n.extra
                    leaf[kind(n)] += n.self
        for n in recording.overlapping(thread, a, b):
            if n.type == CALL:
                leaf[kind(n)] -= n.self
                if not n.depth & 0xffff:
                    group[GROUP.get(kind(n), WAITS.get(kind(n), "other_call"))] -= n.end - n.begin
        inside = min(tally.ns["short"], max(0, total - sum(v for k, v in tally.ns.items() if k != "short")))
        positive = lambda c: Counter({k: v for k, v in c.items() if v > 0})
        return inside, count, positive(group), positive(leaf)

    @staticmethod
    def holder(recording, thread, a, b, cause, detail):
        waits = [n for n in recording.overlapping(thread, a, b) if n.type == CALL and WAITS.get(kind(n)) == cause and n.detail]
        if not waits:
            return "same_thread", detail
        longest = max(waits, key=lambda n: n.end - n.begin)
        held = Tally(recording, longest.detail, longest.begin, longest.end)
        if held.ns:
            name, ns = held.ns.most_common(1)[0]
            if name != "short" and ns >= (longest.end - longest.begin) / 2:
                return "via_lock", dict(detail, thread=longest.detail, holder=name)
        return "same_thread", dict(detail, thread=longest.detail)

    @staticmethod
    def others(recording, thread, a, b):
        out = []
        for other in recording.threads:
            if other == thread or other in recording.internal:
                continue
            tally = Tally(recording, other, a, b)
            out += [(ns, cause, other) for cause, ns in tally.ns.items() if cause != "short" and ns >= 2 * MS]
        return sorted(out, reverse=True)[:4]

    def words(self, p):
        extra = " ".join(f"{k}={v}" for k, v in p.detail.items())
        return f"{p.ns / MS:.1f} ms {p.proof}:{p.cause}" + (f" ({extra})" if extra else "")

    def line(self):
        """The one-line form that passes.py also reads."""
        top = self.pieces[0] if self.pieces else None
        parts = [f"LABGAP n={self.cur.ticket} cause={self.cause} proof={self.proof} gap_ms={self.ns / MS:.1f} extra_ms={self.excess / MS:.1f}"]
        if top:
            if self.cause != "unexplained":
                parts.append(f"cause_ms={top.ns / MS:.1f}")
            parts += [f"{k}={v}" for k, v in (top.detail if self.cause != "unexplained" else {}).items()]
            parts += [f"also_{p.cause}_ms={p.ns / MS:.1f}" for p in self.pieces[self.cause != "unexplained":3] if p.ns >= 2 * MS]
        if self.left >= MS:
            parts.append(f"unexplained_ms={self.left / MS:.1f}")
        parts += [f"overlap_{c}_ms={ns / MS:.1f}" for ns, c, _ in self.overlaps[:1]]
        return " ".join(parts)

    def data(self, recording):
        return dict(ticket=self.cur.ticket, at_s=(self.cur.request - recording.frames[0].request) / 1e9, clock=recording.clock(self.cur.request),
                    gap_ms=self.ns / MS, excess_ms=self.excess / MS, cause=self.cause, proof=self.proof,
                    present_step_ms=(self.cur.request - self.prev.request) / MS, gpu_change_ms=self.gpu / MS, display_change_ms=self.after / MS,
                    parts=[dict(proof=p.proof, cause=p.cause, ms=p.ns / MS, **p.detail) for p in self.pieces],
                    unexplained_ms=self.left / MS, overlaps=[dict(cause=c, ms=ns / MS, thread=t) for ns, c, t in self.overlaps],
                    disk_read_mib=self.read / (1 << 20), fresh_memory_mib=self.fresh / (1 << 20), pageins=self.pageins,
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
    gaps, groups = [], defaultdict(list)
    for p, c in steps:
        place = where(c)
        groups[place].append((p, c))
        if c.shown - p.shown > LONG_MS * MS:
            g = Gap(recording, p, c, normal)
            g.place = place
            gaps.append(g)
    totals, woken = defaultdict(lambda: [0, 0]), Counter()
    for g in gaps:
        for p, ns in g.share:
            totals[p.proof, p.cause][0] += ns
            if "ended_with" in p.detail:
                woken[p.detail["ended_with"]] += ns / MS
        if g.left > 0:
            totals["none", "unexplained"][0] += g.left
        totals[g.proof, g.cause][1] += 1
    tickets = [f.ticket for f in recording.frames]
    return dict(normal_ms=normal / MS, guessed=not (fight or scene), gaps=gaps,
                totals=sorted(((k, v[0] / MS, v[1]) for k, v in totals.items()), key=lambda x: -x[1]),
                woken=dict(woken), rates={k: rates(groups[k]) for k in ("fight", "scene", "quiet") if groups[k]}, all=rates(steps),
                missing=tickets[-1] - tickets[0] + 1 - len(tickets), notes_lost=max(f.notes_lost for f in recording.frames),
                hidden=sum(not f.shown for f in recording.frames))


def side(proof):
    return {"outside": "outside DXMT", "display": "after the frame", "gpu": "GPU", "gpu_wait": "GPU", "none": "unknown"}.get(proof, "inside DXMT")


def report(recording, r, top=12, out=sys.stdout):
    say = lambda *a: print(*a, file=out)
    all_ = r["all"]
    say(f"{all_['frames']} display intervals over {all_['minutes']:.1f} minutes. Usual interval {r['normal_ms']:.1f} ms. "
        f"{len(r['gaps'])} gaps over {LONG_MS} ms.")
    if r["missing"] or r["notes_lost"]:
        say(f"Losses: {r['missing']} presents without times, {r['notes_lost']} notes.")
    if recording.ended:
        say(f"Recording ended at {recording.clock(recording.ended)}: a second window or queue presented.")
    say("\nWorst gaps. The parts run along the presenting thread and can add up to more than the gap when queued frames hid some.")
    for g in sorted(r["gaps"], key=lambda g: -g.ns)[:top]:
        say(f"\n{g.ns / MS:7.1f} ms  frame {g.cur.ticket}  {recording.clock(g.cur.request)}  {g.place:5}  "
            f"{side(g.proof)}: {g.proof}:{g.cause}  {MEANING.get(g.cause, '')}")
        for p in g.pieces[:4]:
            if p.ns >= MS:
                say("           " + g.words(p))
        if g.left >= MS:
            say(f"           {g.left / MS:.1f} ms unexplained")
        if g.overlaps:
            say("           overlap only: " + ", ".join(f"{c} {ns / MS:.1f} ms on thread {t}" for ns, c, t in g.overlaps))
        notes = [f"{g.read / (1 << 20):.0f} MiB read from disk"] if g.read >= 1 << 20 else []
        notes += [f"{g.fresh / (1 << 20):.0f} MiB of fresh memory"] if g.fresh >= 32 << 20 else []
        notes += [f"submitted by threads {g.submitters}"] if g.submitters else []
        notes += ["the presenting thread changed"] if g.moved else []
        if notes:
            say("           " + ", ".join(notes))
    say(f"\nExtra time in gaps over {LONG_MS} ms, by cause")
    say(f"{'ms':>9} {'gaps':>5}  where            cause")
    for (proof, cause), ms, count in r["totals"]:
        say(f"{ms:9.1f} {count:5}  {side(proof):15}  {proof}:{cause}  {MEANING.get(cause, '')}")
    for cause, ms in r["woken"].items():
        say(f"Up to {ms:.1f} ms of game_waiting ended just as another thread finished {MEANING.get(cause, cause)}. The game may have waited for it.")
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
                          "totals": [dict(proof=k[0], cause=k[1], ms=ms, gaps=n) for k, ms, n in result["totals"]]}, indent=1))
    else:
        report(recording, result, a.top)


if __name__ == "__main__":
    main()
