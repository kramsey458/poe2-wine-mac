#!/usr/bin/env python3
"""Explain which render passes grow between a quiet scene and a fight.

Reads the numeric file written by DXMT_LAB_PASSES, or the older LABPASS text.
GPU time that several passes share is divided equally between them, so the
passes of a frame add up to the time in which any of them ran.
"""
import argparse
from collections import Counter, defaultdict, namedtuple
import json
import math
import mmap
from pathlib import Path
import re
import statistics
import struct
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import freezes
FILE = struct.Struct("<8s10I3Q")
HEAD = struct.Struct("<2I12Q18I")
BUFFER = struct.Struct("<4Q2I")
ROW = struct.Struct("<4B2H4B2I10H6IQ2I4Q")
PSO = struct.Struct("<2H5I")
COPY = struct.Struct("<5H2BIQ")
FATE = struct.Struct("<6I")
MAGIC, VERSION, FRAME = b"LABPASS2", 1, 0x46534150
RUN = re.compile(rb"^LABRUN (\S+) ([\w./= -]+)$", re.M)
HINTS = re.compile(rb"LABHINTS presents=(\d+) discards=(\d+) aliases=(\d+)")
AMBIGUOUS = b"LABHITCH ambiguous=1"
# Why a gap happened: the present ticket of the late frame, one word for the
# cause and optional numbers. freezes.py writes these from the record of patch 61.
CAUSE = re.compile(rb"LABGAP n=(\d+) cause=([\w+.-]+)((?: \w+=[\w.+-]+)*)")
KEPT, SLOW, PAUSED, NO_STORE, OVERFLOW, LIMIT, NO_DISPLAY, DROPPED, UNFINISHED, GPU_ERROR, NO_BUFFER, COUNTED = [
    1 << i for i in range(12)]
FIRST, SECOND = 1 << 12, 1 << 13  # Since patch 82: which version of its pipelines this frame used, without or with the compared patch.
TESTED = 1 << 14  # Since patch 83: some pixel shaders counted their pixels.
RESOLVE, SMALL_TILES, DEPTH_PLACED = 8, 2, 16
EARLY = 32  # Since patch 76: the vertices have their own fence, so they can run beside earlier passes.
HELD = 64  # Patch 81: they also wait for the pixels of the pass eight places in front.
# Since patch 84, beside the blend state of a pipeline: how its draws in this pass named their vertices. By number alone, with the game's
# indices, or with the shared ones for quads. None of the three: an older recording, indirect draws or mesh shaders.
NUMBERED, INDEXED, QUADS = 1 << 10, 1 << 11, 1 << 12
QUADS_OFF, QUADS_ON = 1 << 12, 1 << 13  # Frames: with --option quad-reuse-abba, how the draws that can reuse corners were made.
WHOLE, COPY_SOURCE, COPY_TARGET, SOURCE_PLACED, TARGET_PLACED = [1 << i for i in range(5)]
PACKED = 92 # R11G11B10_FLOAT
HELD_MS = 4.5
LONG_MS = 25  # A display interval worth naming. The 120 Hz panel steps by 8.3 ms.
KINDS = ("render", "compute", "blit")
NAMES = {10: "R8", 20: "R16", 25: "R16F", 30: "RG8", 53: "R32", 55: "R32F", 60: "RG16", 65: "RG16F", 70: "RGBA8",
         71: "RGBA8s", 80: "BGRA8", 81: "BGRA8s", 90: "RGB10A2", 92: "RG11B10F", 93: "RGB9E5", 105: "RG32F",
         110: "RGBA16", 115: "RGBA16F", 125: "RGBA32F", 250: "D16", 252: "D32F", 253: "S8", 255: "D24S8", 260: "D32FS8"}
HEAD_NAMES = ("magic bytes ticket begin request shown first last busy others encode commit vertices lost renders computes "
              "blits draws indirect dispatches instances buffers rows psos missed_rows missed_psos untimed flags "
              "copies missed_copies waits early")
Head = namedtuple("Head", HEAD_NAMES)
Pass = namedtuple("Pass", "kind queue buffer width height samples layers flags load store formats draws indirect switches "
                          "blended depth_writes instances vertices shaders pipelines times placed", defaults=(0,))
Copy = namedtuple("Copy", "row width height source target flags level count pixels")
# What became of the pixels of one shader: dropped by the test against the scene, by a test of alpha, by another test
# in the shader, by the depth test, or on screen. early: the depth test ran first, so entered and hidden leave out what it dropped.
Fate = namedtuple("Fate", "entered scene alpha other hidden landed early")


def mix(h):
    mask = (1 << 64) - 1
    h = (h ^ h >> 33) * 0xff51afd7ed558ccd & mask
    h = (h ^ h >> 33) * 0xc4ceb9fe1a85ec53 & mask
    return h ^ h >> 33


def version(head):
    """With --option shader-abba: False for a frame without the compared patch, True for one with it, "both" should a frame ever mix them.

    None if no pipeline of the frame has two versions."""
    return {0: None, FIRST: False, SECOND: True}.get(head.flags & (FIRST | SECOND), "both")


class Frame:
    """One present. Pass details are decoded only when someone asks."""

    def __init__(self, head, source=None, offset=0, rows=None, psos=None, covered=None):
        self.head, self.source, self.offset, self._rows, self._psos, self._covered = head, source, offset, rows, psos, covered

    @property
    def kept(self):
        return bool(self.head.flags & KEPT)

    def buffers(self):
        return [] if self.source is None else [
            BUFFER.unpack_from(self.source, self.offset + HEAD.size + i * BUFFER.size) for i in range(self.head.buffers)]

    def rows(self):
        if self._rows is not None:
            return self._rows
        at, out = self.offset + HEAD.size + self.head.buffers * BUFFER.size, []
        for i in range(self.head.rows):
            r = ROW.unpack_from(self.source, at + i * ROW.size)
            out.append(Pass(r[0], r[1], r[2], r[4], r[5], r[6], r[7], r[8], r[10], r[11], r[12:22], r[22], r[23], r[24],
                            r[25], r[26], r[27], r[28], r[29], r[30], r[31:35], r[9]))
        return out

    def psos(self):
        """(row, state, pixel or compute shader, pipeline, draws, instances, vertices)"""
        if self._psos is not None:
            return self._psos
        at = self.offset + HEAD.size + self.head.buffers * BUFFER.size + self.head.rows * ROW.size
        return [PSO.unpack_from(self.source, at + i * PSO.size) for i in range(self.head.psos)]

    def copies(self):
        """Copies with a render target on either side."""
        if self.source is None:
            return []
        h = self.head
        at = self.offset + HEAD.size + h.buffers * BUFFER.size + h.rows * ROW.size + h.psos * PSO.size
        return [Copy(*COPY.unpack_from(self.source, at + i * COPY.size)) for i in range(h.copies)]

    def covered(self):
        """Samples that each entry of psos() put on screen. None unless the recorder counted them."""
        if self._covered is not None:
            return self._covered
        h = self.head
        if self.source is None or not h.flags & COUNTED:
            return None
        return list(struct.unpack_from(f"<{h.psos}Q", self.source, self.offset + h.bytes - counted(h)))

    def fates(self):
        """A Fate or None for each entry of psos(). None if the recorder did not test this frame."""
        h = self.head
        if self.source is None or not (h.flags & COUNTED and h.flags & TESTED):
            return None
        out = []
        for i in range(h.psos):
            entered, scene, alpha, other, landed, flags = FATE.unpack_from(self.source, self.offset + h.bytes + (i - h.psos) * FATE.size)
            left = entered - scene - alpha - other
            out.append(Fate(entered, scene, alpha, other, 0 if flags & 2 else left - landed, left if flags & 2 else landed, bool(flags & 2)) if flags & 1 else None)
        return out


def counted(h):
    """Bytes of the counts behind a frame."""
    return (8 + (FATE.size if h.flags & TESTED else 0)) * h.psos if h.flags & COUNTED else 0


class Capture:
    def __init__(self, frames, every, slow_us, block=0, legacy=False, torn=0, limit=0, opened=0, wall=0):
        self.frames, self.every, self.slow_us, self.block = frames, every, slow_us, block
        self.legacy, self.torn, self.limit, self.opened, self.wall = legacy, torn, limit, opened, wall
        self.name, self.known = None, {}

    def clock(self, at):
        """Local time of day for a recorder time, if the file knows it."""
        return time.strftime("%H:%M:%S", time.localtime(self.wall + (at - self.opened) / 1e9)) if self.wall else None


def read_binary(data):
    size = len(data)
    if size < FILE.size:
        raise ValueError("The capture is shorter than its header.")
    magic, version, head, buffer, row, pso, copy, every, slow, block, _, limit, opened, wall = FILE.unpack_from(data)
    if magic != MAGIC or version != VERSION or (head, buffer, row, pso, copy) != (HEAD.size, BUFFER.size, ROW.size, PSO.size, COPY.size):
        raise ValueError("Not a pass capture of this version.")
    if not every or every > 100000:
        raise ValueError("Invalid sampling rule.")
    frames, at, prior = [], FILE.size, 0
    while at + HEAD.size <= size:
        h = Head(*HEAD.unpack_from(data, at))
        want = HEAD.size + h.buffers * BUFFER.size + h.rows * ROW.size + h.psos * PSO.size + h.copies * COPY.size
        want += counted(h)
        if h.magic != FRAME or h.bytes != want or h.ticket <= prior or h.buffers > 128 or h.rows > 1024 or h.psos > 4096 or h.copies > 256:
            raise ValueError(f"Damaged frame record at byte {at}.")
        if at + want > size:
            break  # The process ended during this write.
        frames.append(Frame(h, data, at))
        at, prior = at + want, h.ticket
    return Capture(frames, every, slow, block, torn=size - at, limit=limit, opened=opened, wall=wall)


def read_text(data):
    """LABPASS, LABCOMPUTE and LABPSO rows of the older sampled traces."""
    groups, shaders = defaultdict(dict), {}
    bad = 0
    for line in bytes(data).splitlines():
        f = line.split()
        if not f or f[0] not in (b"LABPASS", b"LABCOMPUTE", b"LABPSO"):
            continue
        try:
            if f[0] == b"LABPSO":
                shaders[tuple(map(int, f[1:4]))] = [int(v, 16) for v in f[4:]]
                continue
            v = list(map(int, f[1:]))
        except ValueError:
            bad += 1
            continue
        if f[0] == b"LABPASS" and len(v) == 19:
            frame, serial, ordinal, w, h, colors, depth, fmt, load, store, _, _, _, draws, changes = v[:15]
            formats = ((fmt,) if colors else (0,)) + (0,) * 7 + (depth, 0)
            row = Pass(0, 0, serial, w, h, 1, colors, 0, load, store, formats, draws, 0, changes, 0, 0, 0, 0, 0, 0, tuple(v[15:]))
            groups[frame].setdefault(("r", serial, ordinal), row)
        elif f[0] == b"LABCOMPUTE" and len(v) == 11:
            frame, serial, ordinal, _, draws, changes, indirect, _, threads, start, end = v
            groups[frame].setdefault(("c", serial, ordinal), Pass(
                1, 0, serial, 0, 0, 0, 0, 0, 0, 0, (0,) * 10, draws, indirect, changes, 0, 0, 0, threads, 0, 0, (0, 0, start, end)))
        else:
            bad += 1
    frames = []
    for number in sorted(groups):
        rows, psos = [], []
        for (tag, serial, ordinal), row in sorted(groups[number].items(), key=lambda x: x[1].times[2]):
            counts = Counter(shaders.get((number, serial, ordinal), ()) if tag == "r" else ())
            ids = sum(mix(i + 1) & 0xffffffff for i in counts) & 0xffffffff
            psos += [(len(rows), 0, i, i, n, 0, 0) for i, n in counts.items()]
            rows.append(row._replace(shaders=ids, pipelines=len(counts)))
        spans = [s for r in rows for s in stages(r)]
        first, last = min(s[0] for s in spans), max(s[1] for s in spans)
        head = Head(FRAME, 0, number, first, first, 0, first, last, union(spans), 0, 0, 0, 0, 0,
                    sum(r.kind == 0 for r in rows), sum(r.kind == 1 for r in rows), 0,
                    sum(r.draws for r in rows if not r.kind), sum(r.indirect for r in rows if not r.kind),
                    sum(r.draws for r in rows if r.kind), 0, 0, len(rows), len(psos), 0, 0, 0, KEPT | NO_DISPLAY, 0, 0, 0, 0)
        frames.append(Frame(head, rows=rows, psos=psos))
    if not frames:
        raise ValueError("No pass records found.")
    return Capture(frames, 1, 0, legacy=True, torn=bad)


def read(path):
    with open(path, "rb") as f:
        try:
            data = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        except ValueError:
            raise ValueError("The capture is empty.")
    capture = read_binary(data) if data[:8] == MAGIC else read_text(data[:])
    capture.name = Path(path).name
    return capture


def family(path):
    """Every file one launch wrote. A second process, such as the game after its patcher, adds .1, .2 and so on."""
    path = Path(path)
    if re.search(r"\.bin\.[1-9]$", path.name):
        return [path]  # One process was asked for by name.
    return [path] + [p for p in (path.with_name(f"{path.name}.{i}") for i in range(1, 10)) if p.is_file()]


def launch_name(name):
    return re.sub(r"(\.bin)\.[1-9]$", r"\1", name) if name else name


def launches(path):
    """{capture name: options} from the lines play.py adds to its log."""
    return {m[1].decode(): m[2].decode() for m in RUN.finditer(path.read_bytes())} if path.is_file() else {}


def section(path, name=None):
    """(options, lines) of the launch that wrote a capture. Game.log keeps every launch, and play.py names each one.

    Options are None in a log without names. It may hold several launches then.
    """
    data = Path(path).read_bytes()
    marks = list(RUN.finditer(data))
    if not marks or name is None:
        return None, data.splitlines()
    name = launch_name(name)
    for m, after in zip(marks, marks[1:] + [None]):
        if m[1].decode() == name:
            return m[2].decode(), data[m.end():after.start() if after else None].splitlines()
    raise ValueError(f"{path} does not mention {name}.")


def intervals_log():
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))  # python3 -I leaves this folder out
    import hitches
    return hitches


def own_lines(capture, path):
    """(options, lines, LABHITCH rows) of the process that wrote this capture.

    Present tickets start again in each process, which divides the log. The
    part that agrees with the most recorded display times is the right one.
    """
    hitches = intervals_log()
    options, lines = section(path, capture.name)
    parts, prior = [[0, []]], 0
    for at, line in enumerate(lines):
        m = hitches.ROW.search(line)
        if not m:
            continue
        row = dict(zip(hitches.FIELDS, map(int, m.groups())))
        if row["n"] <= prior:
            parts.append([at, []])
        parts[-1][1].append(row)
        prior = row["n"]
    shown = {f.head.ticket: f.head.shown / 1000 for f in capture.frames}
    score = [sum(abs(shown.get(r["n"], 0) - r["show"]) <= 2 for r in rows) for _, rows in parts]
    # Without any agreement, a named launch starts with its own process and an unnamed log ends with it.
    best = score.index(max(score)) if any(score) else 0 if options is not None else len(parts) - 1
    end = parts[best + 1][0] if best + 1 < len(parts) else None
    return options, lines[parts[best][0]:end], parts[best][1]


def stages(row):
    a, b, c, d = row.times
    return [(s, e) for s, e in ((a, b), (c, d)) if s and e > s]


def union(spans):
    total = end = 0
    for s, e in sorted(spans):
        if e > end:
            total += e - max(s, end)
            end = e
    return total


def shares(rows, queue=None):
    """Nanoseconds of GPU time per pass. Simultaneous stages split each moment equally."""
    events = []
    for i, r in enumerate(rows):
        if queue is None or r.queue == queue:
            for s, e in stages(r):
                events += [(s, 1, i), (e, 0, i)]
    events.sort()
    out, active, prior = [0.0] * len(rows), [], 0
    for at, begins, i in events:
        if active and at > prior:
            part = (at - prior) / len(active)
            for k in active:
                out[k] += part
        prior = at
        active.append(i) if begins else active.remove(i)
    return out


def shape(row):
    """What identifies a pass apart from its size and shaders. An option can change its tile size from frame to frame."""
    return (row.kind, row.samples, row.layers if row.layers > 1 else 0, row.formats, row.load, row.store, row.flags & RESOLVE)


class Signatures:
    """Names passes by what they are, never by their position.

    Two sizes count as one pass if they never share a frame and have the same
    proportions: a changed render resolution. Compute and screen passes also
    carry their shaders, unless that exact set is rare.
    """

    def __init__(self, frames):
        frames, often = list(frames), Counter()
        for rows in frames:
            often.update({(shape(r), r.shaders) for r in rows if self.single(r)})
        self.common = {k for k, n in often.items() if 4 * n >= len(frames)}
        seen, together = defaultdict(set), defaultdict(set)
        for rows in frames:
            here = defaultdict(set)
            for r in rows:
                if r.kind == 0:
                    here[self.base(r)].add((r.width, r.height))
            for key, sizes in here.items():
                seen[key] |= sizes
                for a in sizes:
                    together[key, a] |= sizes - {a}

        def ratio(a, b):
            return round(50 * math.log(b[0] / a[0]))

        def alike(key, a, b): # a is the larger one
            return (b not in together[key, a] and 4 * b[0] * b[1] >= a[0] * a[1] and
                    abs(b[0] * a[1] - a[0] * b[1]) <= max(b[0] * a[1] / 100, 1.5 * max(a + b)))
        # A new resolution moves most passes by one ratio. Steps inside a
        # downsampling chain have other ratios and must not be paired up.
        ordered = {k: sorted(v, key=lambda s: (-s[0] * s[1], s)) for k, v in seen.items()}
        votes = defaultdict(set)
        for key, sizes in ordered.items():
            for i, a in enumerate(sizes):
                for b in sizes[i + 1:]:
                    if alike(key, a, b):
                        votes[ratio(a, b)].add(key)
        near = {r: len(set().union(*(votes.get(r + d, ()) for d in (-1, 0, 1)))) for r in votes}
        near[0] = len(ordered)
        least = max((n for r, n in near.items() if r), default=0) / 2
        self.name = {}
        for key, sizes in ordered.items():
            groups = []
            for size in sizes:
                fits = [(near.get(ratio(g[0], size), 0), -i, g) for i, g in enumerate(groups) if all(alike(key, a, size) for a in g)]
                votes_, _, group = max(fits, default=(0, 0, None))
                if group and votes_ >= least:
                    group.append(size)
                else:
                    groups.append([size])
            for g in groups:
                self.name.update({(key, size): g[0] for size in g})

    @staticmethod
    def single(row):
        return row.shaders and (row.kind == 1 or (row.kind == 0 and row.draws <= 2 and not row.formats[8]))

    def base(self, row):
        s = shape(row)
        return s + (row.shaders if self.single(row) and (s, row.shaders) in self.common else 0,)

    def key(self, row):
        s = self.base(row)
        return s + (self.name.get((s, (row.width, row.height)), (row.width, row.height)) if row.kind == 0 else (0, 0),)


def label(key):
    kind, samples, layers, formats, load, store, flags, shader, size = key
    if kind:
        return KINDS[kind] + (f" #{shader:08x}" if shader else "")
    colors = "+".join(NAMES.get(f, str(f)) for f in formats[:8] if f)
    depth = NAMES.get(formats[8] or formats[9], str(formats[8] or formats[9])) if formats[8] or formats[9] else ""
    actions = "".join("dlc?"[load >> 2 * i & 3] for i in range(10) if formats[i])
    text = f"{size[0]}x{size[1]} {'/'.join(x for x in (colors, depth) if x)} {actions}"
    return (text + (f" x{samples}" if samples > 1 else "") + (f" layers{layers}" if layers else "") +
            (" resolve" if flags & RESOLVE else "") + (f" #{shader:08x}" if shader else ""))


Totals = namedtuple("Totals", "passes pixels draws time")


def tally(frame, names):
    """Pass groups of one frame, on the queue that presents."""
    rows = frame.rows()
    main = Counter(r.queue for r in rows).most_common(1)[0][0] if rows else 0
    out = defaultdict(lambda: [0, 0, 0, 0.0])
    for r, t in zip(rows, shares(rows, main)):
        if r.queue == main:
            v = out[names.key(r)]
            v[0] += 1
            v[1] += max(r.width * r.height * max(r.samples, 1), 1)
            v[2] += max(r.draws, 1)
            v[3] += t / 1e6
    return {k: Totals(*v) for k, v in out.items()}


def split(a, b):
    """Exact split of b.time - a.time into passes, pixels a pass, draws a pass and cost per drawn pixel."""
    if not a.time or not b.time or not a.passes or not b.passes:
        return (b.time - a.time, 0.0, 0.0, 0.0)

    def factors(v):
        return (v.passes, v.pixels / v.passes, v.draws / v.passes, v.time * v.passes / (v.pixels * v.draws))
    ratio = math.log(b.time / a.time)
    scale = (b.time - a.time) / ratio if abs(ratio) > 1e-12 else a.time
    return tuple(scale * math.log(y / x) for x, y in zip(factors(a), factors(b)))


def blocks(values, parts=8):
    n = min(parts, len(values))
    return [statistics.fmean(values[i * len(values) // n:(i + 1) * len(values) // n]) for i in range(n)]


def spread(values):
    """Standard error of the mean from consecutive blocks, since neighbouring frames are alike."""
    b = blocks(values)
    return statistics.stdev(b) / math.sqrt(len(b)) if len(b) > 1 else math.inf


def compare(before, after):
    """Growth per pass group between two lists of frames, largest first."""
    rows = {id(f): f.rows() for f in before + after}
    names = Signatures(rows.values())
    del rows
    sides = [[tally(f, names) for f in frames] for frames in (before, after)]
    zero, out = Totals(0, 0, 0, 0.0), []
    for key in {k for side in sides for t in side for k in t}:
        mean, series = [], []
        for side in sides:
            picked = [t.get(key, zero) for t in side]
            mean.append(Totals(*(sum(v[i] for v in picked) / len(side) for i in range(4))))
            series.append([v.time for v in picked])
        a, b = mean
        passes, pixels, draws, cost = split(a, b)
        out.append(dict(key=key, name=label(key), before=a._asdict(), after=b._asdict(), growth_ms=b.time - a.time,
                        error_ms=math.hypot(*(spread(s) for s in series)), more_passes_ms=passes, more_pixels_ms=pixels,
                        more_draws_ms=draws, cost_per_draw_ms=cost))
    out.sort(key=lambda r: -r["growth_ms"])
    return out


def indexed(state):
    """How the draws named their vertices: "no", "yes", "quads" or several of them. "" if the recording does not say."""
    return " and ".join(word for bit, word in ((NUMBERED, "no"), (INDEXED, "yes"), (QUADS, "quads")) if state & bit)


def pipelines(before, after):
    """Mean draws a frame by pixel or compute shader. Counts only: Metal cannot time a draw on this GPU."""
    sides, named = [], defaultdict(int)
    for frames in (before, after):
        total = defaultdict(lambda: [0, 0, 0])
        for f in frames:
            rows = f.rows()
            for row, state, shader, _, draws, _, vertices in f.psos():
                v = total[KINDS[rows[row].kind], shader]
                named[KINDS[rows[row].kind], shader] |= state
                v[0] += draws / len(frames)
                v[1] += vertices / len(frames)
                v[2] |= state & 0xff
        sides.append(total)
    a, b = sides
    order = sorted(set(a) | set(b), key=lambda k: a[k][0] - b[k][0])
    return [dict(kind=k[0], shader=f"{k[1]:08x}", before=a[k][0], after=b[k][0], vertices_before=a[k][1],
                 vertices_after=b[k][1], blended=bool(a[k][2] or b[k][2]), indexed=indexed(named[k])) for k in order]


def fates(frames):
    """What became of the pixels of each tested shader, by the size of the pass: [(shader, width, height, frames, Fate)]."""
    out = {}
    for f in frames:
        found = f.fates()
        for p, x in zip(f.psos(), found or ()):
            if x:
                r = f.rows()[p[0]]
                v = out.setdefault((p[2], r.width, r.height), [set(), [0] * 6, x.early])
                v[0].add(f.head.ticket)
                v[1] = [a + b for a, b in zip(v[1], x)]
    return sorted(((*key, len(seen), Fate(*sums, early)) for key, (seen, sums, early) in out.items()), key=lambda v: -v[4].entered)


def unseen(frames):
    """{shader: samples on screen that the counter of a tested shader did not see}.

    Prepared draws and pipelines that write depth or stencil run without that counter, but the usual count of the shader has them.
    """
    kinds, out = {p[2] for f in frames for p, x in zip(f.psos(), f.fates()) if x}, defaultdict(int)
    for f in frames:
        rows = f.rows()
        for p, x, n in zip(f.psos(), f.fates(), f.covered()):
            if p[2] in kinds and rows[p[0]].samples < 2:  # With several samples, a pixel counts more than once here.
                seen = 0 if x is None else x.entered if x.early else x.landed  # Early: also what the shader then dropped.
                out[p[2]] += max(0, n - seen)
    return {k: n for k, n in out.items() if n}


def show_fates(capture, frames, out):
    """The tested frames among these. Their GPU times include the counting, so no time stands here."""
    tested = [f for f in frames if f.fates() is not None]
    if not tested:
        raise ValueError("No tested frame there. Record with --option depth-count and choose a longer part.")
    print(f"{len(tested)} tested frames, one in {len(frames) / len(tested):.0f}. Thousand pixels a tested frame, then what stopped them:", file=out)
    print(f"{'shader':10}{'pass':>12}{'frames':>8}{'entered':>10}{'scene %':>9}{'alpha %':>9}{'other %':>9}{'depth %':>9}{'landed %':>10}", file=out)
    for shader, w, h, n, x in fates(tested):
        part = lambda v: f"{100 * v / x.entered:.1f}" if x.entered else "-"
        print(f"{shader:08x}{'*' if x.early else ' '} {f'{w}x{h}':>12}{n:>8}{x.entered / 1e3 / len(tested):>10.1f}{part(x.scene):>9}{part(x.alpha):>9}"
              f"{part(x.other):>9}{'-' if x.early else part(x.hidden):>9}{part(x.landed):>10}", file=out)
    if any(x.early for *_, x in fates(tested)):
        print("* The depth test runs before this shader, so pixels that it stopped are not among those entered.", file=out)
    for shader, n in sorted(unseen(tested).items()):
        print(f"INCOMPLETE: {shader:08x} put {n / 1e3 / len(tested):.1f} thousand more pixels on screen in a tested frame, by draws without the counter.", file=out)


def targets(frames):
    """Attachment uses a frame by format, and how many of them live in a heap (a placed resource)."""
    out = defaultdict(lambda: [0, 0, 0])
    for f in frames:
        for r in f.rows():
            for i, fmt in enumerate(r.formats[:9]):
                if fmt:
                    v = out[fmt]
                    v[0] += 1
                    v[1] += bool(r.placed >> i & 1 if i < 8 else r.flags & DEPTH_PLACED)
                    v[2] += r.width * r.height
    n = len(frames)
    return [dict(format=NAMES.get(k, str(k)), uses=v[0] / n, placed=v[1] / n, committed=(v[0] - v[1]) / n, megapixels=v[2] / n / 1e6)
            for k, v in sorted(out.items(), key=lambda x: (x[0] != PACKED, -x[1][2]))]


def copies(frames):
    """Copies a frame that touch a render target. Those with R11G11B10_FLOAT come first."""
    out = defaultdict(lambda: [0, 0, set()])
    for f in frames:
        for c in f.copies():
            v = out[c.source, c.target, c.width, c.height, c.flags]
            v[0] += c.count
            v[1] += c.pixels
            v[2].add(f.head.ticket)
    side = lambda fmt, target, placed: "buffer" if not fmt else NAMES.get(fmt, str(fmt)) + (
        "" if not target else " placed" if placed else " committed")
    return [dict(source=side(k[0], k[4] & COPY_SOURCE, k[4] & SOURCE_PLACED), target=side(k[1], k[4] & COPY_TARGET, k[4] & TARGET_PLACED),
                 other="buffer" if not k[0] or not k[1] else "same format" if k[0] == k[1] else "other format",
                 width=k[2], height=k[3], whole=bool(k[4] & WHOLE), packed=PACKED in k[:2], per_frame=v[0] / len(frames),
                 megapixels=v[1] / len(frames) / 1e6, share_of_frames=len(v[2]) / len(frames))
            for k, v in sorted(out.items(), key=lambda x: (PACKED not in x[0][:2], -x[1][1]))]


def hints(lines, first=False):
    """[(presents, discards, aliasing barriers)] so far. The counts start again in each process."""
    runs = [[]]
    for line in lines:
        m = HINTS.search(line)
        if m:
            row = tuple(map(int, m.groups()))
            if runs[-1] and row[0] <= runs[-1][-1][0]:
                runs.append([])
            runs[-1].append(row)
    return runs[0 if first else -1]


def causes(lines):
    """{ticket: text} for gaps that the driver explained itself. Empty until a driver writes such lines."""
    return {int(m[1]): (m[2] + m[3]).decode() for m in map(CAUSE.search, lines) if m}


def hint_rate(rows, frames):
    """Calls a present over the logged steps inside a range. One step is 60 presents."""
    low, high = frames[0].head.ticket, frames[-1].head.ticket
    inside = [r for r in [(0, 0, 0)] + rows if low - 60 <= r[0] <= high + 60]
    if len(inside) < 2:
        return None
    a, b = inside[0], inside[-1]
    return dict(presents=b[0] - a[0], discards=(b[1] - a[1]) / (b[0] - a[0]), aliases=(b[2] - a[2]) / (b[0] - a[0]))


def quantile(ordered, q):
    return ordered[max(0, math.ceil(q * len(ordered)) - 1)] if ordered else None


def intervals(frames):
    """Display intervals between consecutive tickets that both have a known display result."""
    gaps, prior, whole = [], None, True
    ticket = None
    for f in frames:
        h = f.head
        if ticket is not None and h.ticket != ticket + 1:
            whole = False
        ticket = h.ticket
        if h.flags & DROPPED:
            continue  # Reported as never displayed. The next interval really is that long.
        if not h.shown:
            whole = False
            continue
        if prior is not None and whole and h.shown > prior:
            gaps.append((h.shown - prior, h.ticket))
        prior, whole = h.shown, True
    shown = [f.head.shown for f in frames if f.head.shown]
    span = max(shown) - min(shown) if len(shown) > 1 else 0
    ordered, seen = sorted(g for g, _ in gaps), sum(g for g, _ in gaps)
    ms = {k: (quantile(ordered, q) or 0) / 1e6 for k, q in (("median", .5), ("p95", .95), ("p99", .99), ("max", 1))}
    return dict(count=len(gaps), **{k + "_ms": v for k, v in ms.items()},
                **{f"over_{k}_ms": sum(g > k * 1000000 for g in ordered) for k in (25, 50, 100)},
                excess_over_20_ms_per_minute=sum(max(0, g - 20000000) for g in ordered) / 1e6 / (seen / 6e10) if seen else None,
                observed_s=seen / 1e9, span_s=span / 1e9, coverage=seen / span if span else 0.0)


def gaps(capture, known=None, count=20):
    """The longest display intervals, with what the recorder saw of the late frame. A symptom, not a cause."""
    out, prior = [], None
    for f in capture.frames:
        h = f.head
        if h.flags & DROPPED:  # Never displayed. The interval across it is real.
            prior = (h.ticket, *prior[1:]) if prior is not None and h.ticket == prior[0] + 1 else None
            continue
        if h.shown and prior is not None and h.ticket == prior[0] + 1 and h.shown - prior[1] > LONG_MS * 1000000:
            out.append(dict(ticket=h.ticket, at_s=(h.request - capture.frames[0].head.request) / 1e9, clock=capture.clock(h.request),
                            interval_ms=(h.shown - prior[1]) / 1e6, request_step_ms=(h.request - prior[2]) / 1e6, encode_ms=h.encode / 1e6,
                            gpu_ms=h.busy / 1e6, after_gpu_ms=(h.shown - h.last) / 1e6 if h.last else None,
                            cause=(known or {}).get(h.ticket)))
        prior = (h.ticket, h.shown, h.request) if h.shown else None
    out.sort(key=lambda g: -g["interval_ms"])
    return dict(total=len(out), explained=named(out), longest=out[:count])


def named(late):
    """How many long gaps have one cause. A line that says that nothing explains it, or that rounding can, does not count."""
    return sum(bool(g["cause"]) and not g["cause"].startswith(("unexplained", "several")) and "rounding=1" not in g["cause"] for g in late)


def crowding(frames):
    """Summed GPU busy time against elapsed time, and how often a frame starts before the previous one ends.

    Busy time is measured inside each frame. Frames that overlap both claim the
    time they share, so their sum can pass the clock.
    """
    busy = elapsed = pairs = lapped = shared = 0
    for a, b in zip(frames, frames[1:]):
        a, b = a.head, b.head
        if b.ticket != a.ticket + 1 or not a.last or not b.first or b.last <= a.last:
            continue
        pairs += 1
        busy += b.busy
        elapsed += b.last - a.last
        lapped += b.first < a.last
        shared += max(0, a.last - b.first)
    return dict(pairs=pairs, busy_ms=busy / 1e6, elapsed_ms=elapsed / 1e6, ratio=busy / elapsed if elapsed else None,
                overlapping=lapped, shared_ms=shared / 1e6)


def delivery(frames):
    """From the end of a frame's GPU work until it is on the display, in ms.

    HELD_MS separates the two modes of tests/handoff.mm: there nearly every frame
    that macOS held for its compositor took longer, and the others did not. Pacing
    to the display also exceeds it, so one recording alone proves nothing.
    """
    v = sorted((f.head.shown - f.head.last) / 1e6 for f in frames if f.head.shown and f.head.last)
    return dict(frames=len(v), **{f"p{q}_ms": quantile(v, q / 100) for q in (10, 50, 90)},
                held_share=sum(x > HELD_MS for x in v) / len(v) if v else None)


def losses(capture):
    f = capture.frames
    first, last = f[0].head.ticket, f[-1].head.ticket
    count = Counter()
    for x in f:
        for name, bit in (("no_store", NO_STORE), ("overflow", OVERFLOW), ("over_limit", LIMIT), ("no_display_result", NO_DISPLAY),
                          ("not_displayed", DROPPED), ("unfinished", UNFINISHED), ("gpu_error", GPU_ERROR), ("paused", PAUSED)):
            count[name] += bool(x.head.flags & bit)
    due = [x for x in f if x.head.ticket % capture.every == 0 and not x.head.flags & PAUSED]
    span = last - first + 1
    return dict(presents=span, written=len(f), missing=0 if capture.legacy else span - len(f), counted_lost=f[-1].head.lost,
                frames_with_passes=sum(x.kept for x in f), slow=sum(bool(x.head.flags & SLOW) for x in f),
                sampled_due=len(due), sampled_kept=sum(x.kept for x in due),
                missed_passes=sum(x.head.missed_rows for x in f), untimed_passes=sum(x.head.untimed for x in f),
                passes=sum(x.head.rows for x in f), missed_pipelines=sum(x.head.missed_psos for x in f),
                missed_copies=sum(x.head.missed_copies for x in f), unusable=sum(x.kept and not x.head.flags & TESTED and not complete(x.head) for x in f), torn_bytes=capture.torn, **count)


def busy_check(frames):
    """Share of the command buffer time in which some recorded pass ran."""
    out = []
    for f in frames:
        rows = f.rows()
        main = Counter(r.queue for r in rows).most_common(1)[0][0]
        if f.head.busy:
            out.append(union([s for r in rows if r.queue == main for s in stages(r)]) / f.head.busy)
    return statistics.median(out) if out else None


def pick(capture, text):
    """'20:60' is seconds after the first present, 't500:t900' tickets, '21:05:10-21:06:40' local time."""
    if "-" in text:
        if not capture.wall:
            raise ValueError("This capture has no local time.")
        low, high = ((t.tm_hour * 60 + t.tm_min) * 60 + t.tm_sec for t in (time.strptime(v, "%H:%M:%S") for v in text.split("-", 1)))
        day = lambda f: ((t := time.localtime(capture.wall + (f.head.request - capture.opened) / 1e9)).tm_hour * 60 + t.tm_min) * 60 + t.tm_sec
        return [f for f in capture.frames if (low <= day(f) < high if low < high else not high <= day(f) < low)]
    a, _, b = text.partition(":")
    ticket = a.startswith("t") or b.startswith("t")
    low, high = [float(v.lstrip("t")) if v else d for v, d in ((a, 0), (b, math.inf))]
    start = capture.frames[0].head.request
    if not low < high:
        raise ValueError(f"Invalid range {text}.")
    return [f for f in capture.frames if low <= (f.head.ticket if ticket else (f.head.request - start) / 1e9) < high]


def divide(capture):
    """Quietest and busiest seconds of actual scenes. A stated range is better."""
    usable = [f for f in capture.frames if f.head.busy and f.head.draws]
    typical = statistics.median(f.head.draws for f in usable) if usable else 0
    seconds = defaultdict(list)
    for f in usable:
        if f.head.draws * 2 >= typical:
            seconds[f.head.request // 1000000000].append(f)
    order = sorted((statistics.median(f.head.busy for f in v), k) for k, v in seconds.items() if len(v) >= 5)
    if len(order) < 8:
        raise ValueError("Too short to separate quiet from busy. Give --quiet and --combat.")
    n = max(2, len(order) * 3 // 10)
    chosen = [sorted(k for _, k in part) for part in (order[:n], order[-n:])]
    return [[f for k in part for f in seconds[k]] for part in chosen]


def complete(head):
    """Whether every pass of the frame was recorded and timed. A full pipeline or copy list does not change that.

    A tested frame spent GPU time on counting, so its times do not count.
    """
    return not head.flags & (GPU_ERROR | TESTED) and not (head.flags & OVERFLOW and (
        head.missed_rows or head.untimed or head.flags & NO_BUFFER))


def sampled(capture, frames, cap):
    """Frames taken by count alone. Frames kept for being slow would bias a mean.

    The heaviest frames fill the lists first, so leaving them out would hide growth.
    """
    out = [f for f in frames if f.kept and f.head.ticket % capture.every == 0 and complete(f.head)]
    return out if len(out) <= cap else [out[i * len(out) // cap] for i in range(cap)]


def heaviest(capture, reference, count):
    ranked = sorted((f for f in capture.frames if f.head.busy), key=lambda f: -f.head.busy)[:count]
    base = reference and [f.rows() for f in reference]
    detailed = [f for f in ranked if f.kept]
    names = Signatures((base or []) + [f.rows() for f in detailed])
    usual = defaultdict(float)
    for f in reference or ():
        for k, v in tally(f, names).items():
            usual[k] += v.time / len(reference)
    shown = {b.head.ticket: a.head.shown for a, b in zip(capture.frames, capture.frames[1:])
             if b.head.ticket == a.head.ticket + 1}
    out, start = [], capture.frames[0].head.request
    for f in ranked:
        h = f.head
        extra = sorted(((v.time - usual[k], label(k)) for k, v in tally(f, names).items()), reverse=True)[:3] if f.kept else []
        out.append(dict(ticket=h.ticket, at_s=(h.request - start) / 1e9, gpu_ms=h.busy / 1e6, other_queues_ms=h.others / 1e6,
                        interval_ms=(h.shown - shown[h.ticket]) / 1e6 if h.shown and shown.get(h.ticket) else None,
                        after_gpu_ms=(h.shown - h.last) / 1e6 if h.shown and h.last else None,
                        encode_ms=h.encode / 1e6, passes=h.renders + h.computes, draws=h.draws, detailed=f.kept,
                        above_reference=[dict(ms=m, name=n) for m, n in extra]))
    return out


def self_check(capture):
    """In place comparison when the recorder paused itself in alternating blocks."""
    if not capture.block:
        return None
    out = {}
    for name, paused in (("recording", False), ("paused", True)):
        part, prior = defaultdict(list), None
        for f in capture.frames:
            h, whole = f.head, prior is not None and f.head.ticket == prior.head.ticket + 1
            if whole and bool(h.flags & PAUSED) == paused and bool(prior.head.flags & PAUSED) == paused:
                part["gpu_ms"].append(h.busy / 1e6)
                part["encode_ms"].append(h.encode / 1e6)
                if h.shown and prior.head.shown:
                    part["interval_ms"].append((h.shown - prior.head.shown) / 1e6)
            prior = f
        out[name] = {k: statistics.median(v) for k, v in part.items()}
        out[name]["frames"] = len(part["gpu_ms"])
    return out


def cross_check(capture, rows):
    """Compare tickets and display times with the LABHITCH rows of the same process."""
    partial = intervals_log().PARTIAL
    mine = {f.head.ticket: f.head for f in capture.frames}
    both = differ = only = 0
    for row in rows:
        h = mine.get(row["n"])
        if h is None or not h.shown:
            only += 1
            continue
        both += 1
        differ += (abs(h.shown / 1000 - row["show"]) > 2 or
                   (not row["flags"] & partial and abs(h.last / 1000 - row["end"]) > 2))
    return dict(matched=both, different=differ, only_in_log=only)


def legacy_text(capture, out):
    """Write kept frames as LABPASS rows for the older ledger scripts."""
    for f in capture.frames:
        rows, order = f.rows() if f.kept else [], Counter()
        shaders = defaultdict(list)
        for row, _, shader, *_ in f.psos() if rows else ():
            shaders[row].append(shader)
        for i, r in enumerate(rows):
            head = (f.head.ticket, r.buffer, order[r.kind, r.buffer])
            order[r.kind, r.buffer] += 1
            if r.kind == 1:
                print("LABCOMPUTE", *head, i, r.draws, r.switches, r.indirect, 0, r.vertices, *r.times[2:], file=out)
            elif not r.kind:
                primary = next((k for k in range(10) if r.formats[k]), 0)
                print("LABPASS", *head, r.width, r.height, sum(map(bool, r.formats[:8])), r.formats[8], r.formats[primary],
                      r.load >> 2 * primary & 3, r.store >> 3 * primary & 7, 0, 0, 0, r.draws, r.switches, *r.times, file=out)
                if shaders[i]:
                    print("LABPSO", *head, *(f"{s:08x}" for s in shaders[i]), file=out)


def overview(capture, log=None):
    """What holds for the whole recording: its losses, its intervals and its longest gaps."""
    if not capture.frames:
        raise ValueError("The capture has no frames.")
    result = dict(losses=losses(capture), intervals=intervals(capture.frames) if not capture.legacy else None,
                  self_check=self_check(capture), rule=dict(every=capture.every, slow_us=capture.slow_us))
    silent, known = [], dict(capture.known)
    if log:
        result["options"], lines, rows = own_lines(capture, log)
        result.update(log=cross_check(capture, rows), ambiguous=any(AMBIGUOUS in line for line in lines))
        silent = hints(lines, not rows and result["options"] is not None)
        known.update(causes(lines))
    if not capture.legacy:
        result.update(gaps=gaps(capture, known), crowding=crowding(capture.frames))
    return result, silent


def analyse(capture, quiet=None, combat=None, other=None, log=None, top=20, count=60, cap=1500):
    result, silent = overview(capture, log)
    later = other or capture
    if other or quiet or combat:
        if not other and not (quiet and combat):
            raise ValueError("Give both --quiet and --combat.")
        before = pick(capture, quiet) if quiet else capture.frames
        after = pick(later, combat) if combat else later.frames
    else:
        before, after = divide(capture)
    sides = []
    for c, frames in ((capture, before), (later, after)):
        used = sampled(c, frames, cap)
        if len(used) < 5:
            raise ValueError("Fewer than five sampled frames in a range.")
        sides.append(used)
    named = {}
    for name, c, frames, used in (("quiet", capture, before, sides[0]), ("combat", later, after, sides[1])):
        start = c.frames[0].head.request
        named[name] = dict(presents=len(frames), sampled=len(used), gpu_ms=statistics.fmean(f.head.busy for f in used) / 1e6,
                           encode_ms=statistics.fmean(f.head.encode for f in used) / 1e6,
                           passes=statistics.fmean(f.head.renders + f.head.computes for f in used),
                           draws=statistics.fmean(f.head.draws for f in used), attributed=busy_check(used),
                           from_s=(frames[0].head.request - start) / 1e9, to_s=(frames[-1].head.request - start) / 1e9,
                           clock=c.clock(frames[0].head.request) and [c.clock(x.head.request) for x in (frames[0], frames[-1])],
                           intervals=intervals(frames) if not c.legacy else None)
        if not c.legacy:  # older rows say nothing about these
            named[name].update(delivery=delivery(frames), crowding=crowding(frames),
                               short_lists=sum(bool(f.head.missed_psos) for f in used), targets=targets(used), copies=copies(used), waits=sum(f.head.waits for f in frames) / len(frames),
                               early_waits=sum(f.head.early for f in frames),
                               hints=hint_rate(silent, frames) if c is capture else None)
    growth = compare(*sides)
    result.update(named, growth=growth, growth_ms=sum(g["growth_ms"] for g in growth),
                  shaders=pipelines(*sides)[:top], heaviest=heaviest(later, sides[0], count))
    return result


def number(v, digits=2):
    return "-" if v is None else f"{v:.{digits}f}"


def ledger(rows, say):
    say(f"{'ms':>7} {'+-':>5} {'before':>7} {'after':>7} | {'passes':>7} {'pixels':>7} {'draws':>7} {'per draw':>8} | n before>after, draws before>after, pass")
    for g in rows:
        a, b = g["before"], g["after"]
        say(f"{g['growth_ms']:+7.3f} {min(g['error_ms'], 99):5.2f} {a['time']:7.3f} {b['time']:7.3f} | {g['more_passes_ms']:+7.3f} "
            f"{g['more_pixels_ms']:+7.3f} {g['more_draws_ms']:+7.3f} {g['cost_per_draw_ms']:+8.3f} | "
            f"{a['passes']:.1f}>{b['passes']:.1f}, {a['draws']:.0f}>{b['draws']:.0f}, {g['name']}")


ARITHMETIC = ("The columns divide each change by arithmetic: by how far the counts of passes, pixels and draws moved, and a remainder.\n"
              "They show where time went, not why. Clock speed, overlap and two passes that look alike all land in the remainder.")
CAUSES = ("more_passes_ms", "more_pixels_ms", "more_draws_ms", "cost_per_draw_ms")


def stalls(capture, path):
    """The causes from the stall record of the same process, if the launch left one next to the capture."""
    first = Path(path).with_name("Stalls-" + launch_name(Path(path).name).removeprefix("Passes-"))
    requests = {f.head.ticket: f.head.request for f in capture.frames}
    for p in family(first) if first.is_file() else ():
        try:
            record = freezes.Recording(p)
            # Each process counts its own tickets. The request times tell two processes apart.
            # The recorders stamp the same request a few microseconds apart.
            if sum(abs(requests.get(f.ticket, 0) - f.request) < 10 ** 6 for f in record.frames) * 2 > min(len(requests), len(record.frames)):
                result = freezes.analyse(record)
                return causes(g.line().encode() for g in result["gaps"] + result["small"])
        except ValueError:
            pass  # Another process of this launch, or a file that ended early.
    return {}


def usable(path):
    """(captures with frames, longest first, and a reason for each file without any) of one launch."""
    good, bad = [], []
    for p in family(path):
        try:
            c = read(p)
            c.known = stalls(c, p)
            good.append(c) if c.frames else bad.append((p.name, "no frames"))
        except ValueError as e:
            bad.append((p.name, str(e)))
    return sorted(good, key=lambda c: -len(c.frames)), bad


def warnings(crowd, ambiguous=False):
    out = []
    if ambiguous:
        out.append("WARNING: a second window or layer presented (LABHITCH ambiguous=1). The recording stops there. Anything later is missing.")
    if crowd and crowd["pairs"] and (crowd["overlapping"] * 100 >= crowd["pairs"] or crowd["ratio"] > 1):
        out.append(f"WARNING: frames overlap on the GPU. {crowd['overlapping']} of {crowd['pairs']} began before the previous one ended, and "
                   f"both claim the time they share. GPU ms a frame overstates the cost. Trust intervals and the elapsed time instead.")
    return out


def contrast(paths, quiet=None, combat=None, top=20, cap=1500):
    """Several recordings side by side, then the fight of each later one against the first."""
    ranges = [text.split(",") if text else [None] * len(paths) for text in (quiet, combat)]
    if any(len(v) != len(paths) for v in ranges) or bool(quiet) != bool(combat):
        raise ValueError("Give --quiet and --combat one range for each recording, separated by commas.")
    out, fights = [], []
    for path, *text in zip(paths, *ranges):
        log, files = Path(path).with_name("Game.log"), usable(path)[0]
        if not files or files[0].legacy:
            raise ValueError(f"{path} is not a comparable recording.")
        c = files[0]
        options, ambiguous = launches(log).get(launch_name(c.name)), False
        if options:
            ambiguous = any(AMBIGUOUS in line for line in own_lines(c, log)[1])
        item = dict(file=c.name, clock=c.clock(c.frames[0].head.request), options=options, losses=losses(c), ambiguous=ambiguous,
                    also={x.name: len(x.frames) for x in files[1:]})
        for name, frames in zip(("quiet", "combat"), [pick(c, v) for v in text] if combat else divide(c)):
            used = sampled(c, frames, cap)
            if len(used) < 5:
                raise ValueError(f"Fewer than five sampled frames in the {name} part of {path}.")
            mean = lambda get: statistics.fmean(get(f.head) for f in used)
            item[name] = dict(presents=len(frames), sampled=len(used), gpu_ms=mean(lambda h: h.busy) / 1e6, draws=mean(lambda h: h.draws),
                              passes=mean(lambda h: h.renders + h.computes), encode_ms=mean(lambda h: h.encode) / 1e6,
                              intervals=intervals(frames), delivery=delivery(frames), crowding=crowding(frames))
        out.append(item)
        fights.append(used)
    for item, used in zip(out[1:], fights[1:]):
        rows = compare(fights[0], used)
        rows.sort(key=lambda g: -abs(g["growth_ms"]))
        item["against_first"] = dict(growth_ms=sum(g["growth_ms"] for g in rows), rows=rows[:top],
                                     **{k: sum(g[k] for g in rows) for k in CAUSES})
    return out


def show_contrast(items, out):
    def say(*a):
        print(*a, file=out)
    given = [set((i["options"] or "").split()) for i in items]
    say("Same options in all:", " ".join(sorted(set.intersection(*given))) or "none recorded")
    for n, (i, own) in enumerate(zip(items, given), 1):
        loss = i["losses"]
        lost = loss["missing"] + loss["no_store"] + loss["overflow"] + loss["over_limit"] + loss["gpu_error"]
        say(f"{n}  {i['file']} {i['clock'] or ''}  {'only here: ' + (' '.join(sorted(own - set.intersection(*given))) or 'nothing') if own else 'OPTIONS NOT RECORDED'}"
            f"  {loss['written']} frames{f', {lost} INCOMPLETE' if lost else ''}")
        for name, count in i["also"].items():
            say(f"   the same launch also wrote {name} with {count} frames, from another process. Not compared")
        for w in warnings(None, i["ambiguous"]):
            say("   " + w)
    lines = [("GPU ms", lambda s: s["gpu_ms"], 2), ("draws", lambda s: s["draws"], 0), ("passes", lambda s: s["passes"], 0),
             ("encode ms", lambda s: s["encode_ms"], 2),
             *((f"interval {k} ms", lambda s, k=k: s["intervals"][k + "_ms"], 2) for k in ("median", "p95", "p99", "max")),
             ("gaps over 25 ms a minute", lambda s: s["intervals"]["observed_s"] and s["intervals"]["over_25_ms"] * 60 / s["intervals"]["observed_s"], 1),
             ("past 20 ms, ms a minute", lambda s: s["intervals"]["excess_over_20_ms_per_minute"], 0),
             ("intervals observed %", lambda s: 100 * s["intervals"]["coverage"], 1),
             ("GPU busy sum / elapsed %", lambda s: s["crowding"]["ratio"] and 100 * s["crowding"]["ratio"], 1),
             ("GPU end to display p50 ms", lambda s: s["delivery"]["p50_ms"], 2)]
    for part in ("quiet", "combat"):
        say(f"\n{part.capitalize():28}" + "".join(f"{n:>10}" for n in range(1, len(items) + 1)))
        for name, get, digits in lines:
            say(f"  {name:26}" + "".join(f"{number(get(i[part]), digits):>10}" for i in items))
        for n, i in enumerate(items, 1):
            for w in warnings(i[part]["crowding"]):
                say(f"  {n}  {w}")
    for n, i in enumerate(items[1:], 2):
        v = i["against_first"]
        say(f"\nFight {n} against fight 1: {v['growth_ms']:+.2f} ms a frame. From passes {v['more_passes_ms']:+.2f}, pixels {v['more_pixels_ms']:+.2f}, "
            f"draws {v['more_draws_ms']:+.2f}, cost per draw {v['cost_per_draw_ms']:+.2f}. Largest changes first.")
        ledger(v["rows"], say)
    say("\n" + ARITHMETIC)
    say("Two fights are never the same. Cost per draw also moves with the GPU clock and with what was on screen.")


def show(r, top, out, whole=True):
    """Print a result. whole=False stops after the overview."""
    def say(*a):
        print(*a, file=out)
    loss = r["losses"]
    say(f"Presents {loss['presents']}, written {loss['written']}, missing {loss['missing']}, "
        f"with passes {loss['frames_with_passes']} (slow {loss['slow']}). Sampled {loss['sampled_kept']} of {loss['sampled_due']} due.")
    bad = {k: loss[k] for k in ("no_store", "overflow", "over_limit", "no_display_result", "unfinished", "gpu_error",
                                "missed_passes", "missed_pipelines", "missed_copies", "untimed_passes", "unusable", "torn_bytes") if loss[k]}
    say("Losses:", ", ".join(f"{k} {v}" for k, v in bad.items()) or "none")
    for w in warnings(None, r.get("ambiguous")):
        say(w)
    if "log" in r:
        say("Against the interval log: matched {matched}, different {different}, only in the log {only_in_log}".format(**r["log"]))

    if r.get("options"):
        say("Options:", r["options"])

    def times(name, v):
        if v and v["count"]:
            say(f"{name} intervals ms: median {v['median_ms']:.2f}, p95 {v['p95_ms']:.2f}, p99 {v['p99_ms']:.2f}, max {v['max_ms']:.1f}. "
                f"Over 25/50/100: {v['over_25_ms']}/{v['over_50_ms']}/{v['over_100_ms']} of {v['count']}. "
                f"Past 20 ms: {v['excess_over_20_ms_per_minute']:.0f} ms a minute. Observed {v['coverage']:.1%} of {v['span_s']:.0f} s.")
    def crowd(name, v):
        if v and v["pairs"]:
            say(f"{name}GPU busy time adds up to {v['busy_ms']:.0f} ms in {v['elapsed_ms']:.0f} ms, {v['ratio']:.1%}. "
                f"{v['overlapping']} of {v['pairs']} frames began before the previous one ended.")
            for w in warnings(v):
                say(name + w)
    times("All", r["intervals"])
    crowd("", r.get("crowding"))
    late = r.get("gaps")
    if late:
        say(f"\n{late['total']} intervals past {LONG_MS} ms." + (
            f" The driver named a cause for {late['explained']}." if late["explained"] else
            " This build logs no cause, so the columns only show where the late frame spent its time." if late["total"] else ""))
        for g in late["longest"]:
            say(f"t{g['ticket']} {g['at_s']:7.1f} s{' ' + g['clock'] if g['clock'] else ''} interval {g['interval_ms']:7.1f} | since the last request {g['request_step_ms']:7.1f} "
                f"encode {g['encode_ms']:6.1f} gpu {g['gpu_ms']:6.1f} after GPU {number(g['after_gpu_ms'], 1):>6} | {g['cause'] or 'cause not logged'}")
    if not whole:
        return
    for name in ("quiet", "combat"):
        s = r[name]
        say(f"\n{name.capitalize()}: {s['from_s']:.0f}-{s['to_s']:.0f} s{' (' + '-'.join(s['clock']) + ')' if s['clock'] else ''}, {s['presents']} presents, {s['sampled']} sampled. GPU {s['gpu_ms']:.2f} ms, "
            f"passes {s['passes']:.0f}, draws {s['draws']:.0f}, encode {s['encode_ms']:.2f} ms. "
            f"Passes cover {number(s['attributed'] and 100 * s['attributed'], 1)}% of GPU time.")
        times(name.capitalize(), s["intervals"])
        if "copies" not in s:
            continue
        crowd("  ", s["crowding"])
        if s["short_lists"]:
            say(f"  {s['short_lists']} sampled frames overflowed the pipeline list. Their passes and times are complete. "
                "Shader counts are too low there, and a compute or screen pass may appear under a second name.")
        d = s["delivery"]
        if d["frames"]:
            say(f"  GPU end to display ms: p10 {d['p10_ms']:.2f}, p50 {d['p50_ms']:.2f}, p90 {d['p90_ms']:.2f}. "
                f"{d['held_share']:.0%} of {d['frames']} frames past {HELD_MS} ms, which can mean macOS composited them.")
        packed = [c for c in s["copies"] if c["packed"]]
        for c in packed[:8] + [c for c in s["copies"] if not c["packed"]][:4]:
            say(f"  copy {c['source']} to {c['target']} ({c['other']}) {c['width']}x{c['height']}{' whole' if c['whole'] else ''}: "
                f"{c['per_frame']:.2f} a frame, {c['megapixels']:.2f} MP, in {c['share_of_frames']:.0%} of frames")
        if not packed:
            say("  no copy touches an R11G11B10_FLOAT target")
        say("  targets a frame:", ", ".join(f"{v['format']} {v['uses']:.1f} ({v['placed']:.1f} placed, {v['megapixels']:.1f} MP)" for v in s["targets"][:8]))
        h = s["hints"]
        say(f"  fence waits {s['waits']:.2f} a present, {s['early_waits']} before anyone had promised the value. " + (
            f"DiscardResource {h['discards']:.2f} and aliasing barriers {h['aliases']:.2f} a present." if h else
            "No DiscardResource or aliasing counts without --log."))
    if r["self_check"]:
        for name, v in r["self_check"].items():
            say(f"Recorder {name}: " + ", ".join(f"{k} {x:.3f}" if k != "frames" else f"{x} frames" for k, x in v.items()))
    say(f"\nGrowth {r['growth_ms']:+.2f} ms a frame. Mean of sampled frames. +- is one standard error.")
    say(ARITHMETIC)
    ledger(r["growth"][:top], say)
    say("\nShaders with the largest rise in draws a frame (counts, not cost)")
    for s in r["shaders"][:top]:
        if s["after"] >= s["before"] + .05:
            say(f"{s['kind']:>7} {s['shader']} {s['before']:8.1f} > {s['after']:8.1f}{' blended' if s['blended'] else ''}{', indices: ' + s['indexed'] if s['indexed'] else ''}")
    say(f"\nHeaviest {len(r['heaviest'])} frames, with the passes furthest above the quiet mean")
    for f in r["heaviest"]:
        say(f"t{f['ticket']} {f['at_s']:7.1f} s gpu {f['gpu_ms']:6.2f} interval {number(f['interval_ms'])} after GPU {number(f['after_gpu_ms'])} encode {f['encode_ms']:.2f} "
            f"passes {f['passes']} draws {f['draws']} | " +
            ("; ".join(f"{x['ms']:+.2f} {x['name']}" for x in f["above_reference"]) or "totals only"))


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("capture", type=Path, nargs="+", help="one recording to explain, or several to compare with the first")
    p.add_argument("--quiet", help="seconds a:b after the first present, tickets ta:tb, or local time HH:MM:SS-HH:MM:SS")
    p.add_argument("--combat", help="same form as --quiet")
    p.add_argument("--other", type=Path, help="read the combat side from a second capture")
    p.add_argument("--log", type=Path, help="Game.log of the same run, to verify tickets and display times")
    p.add_argument("--top", type=int, default=20)
    p.add_argument("--frames", type=int, default=60)
    p.add_argument("--json", type=Path, help="also write every number to a new file")
    p.add_argument("--text", type=Path, help="only convert to LABPASS rows in a new file")
    p.add_argument("--fates", action="store_true", help="only show what became of the pixels of the tested shaders, in all frames or in --combat")
    a = p.parse_args()
    try:
        if len(a.capture) > 1:
            if a.other or a.log or a.text:
                raise ValueError("Comparing recordings takes only --quiet, --combat, --top and --json.")
            r = contrast(a.capture, a.quiet, a.combat, a.top)
            show_contrast(r, sys.stdout)
            if a.json:
                for g in (g for i in r[1:] for g in i["against_first"]["rows"]):
                    del g["key"]
                with open(a.json, "x") as f:
                    json.dump(r, f, indent=1)
            return
        if a.text:
            with open(a.text, "x") as f:
                legacy_text(read(a.capture[0]), f)
            return
        if a.fates:
            c = read(a.capture[0])
            show_fates(c, pick(c, a.combat) if a.combat else c.frames, sys.stdout)
            return
        near = a.capture[0].with_name("Game.log")
        good, bad = usable(a.capture[0])
        several, results = len(good) + len(bad) > 1, {}
        if several:
            print(f"This launch wrote {len(good) + len(bad)} files, one for each process that opened the renderer. The game is normally the longest.")
        for name, why in bad:
            print(f"passes.py: {name}: {why}", file=sys.stderr)
        for capture in good:
            if several:
                print(f"\n==== {capture.name}, {len(capture.frames)} frames")
            log = a.log or (near if launch_name(capture.name) in launches(near) else None)
            try:
                r = analyse(capture, a.quiet, a.combat, read(a.other) if a.other else None, log, a.top, a.frames)
            except ValueError as e:
                show(overview(capture, log)[0], a.top, sys.stdout, whole=False)
                print(f"\nQuiet and busy parts were not compared. {e}")
                continue
            show(r, a.top, sys.stdout)
            for g in r["growth"]:
                del g["key"]
            results[capture.name] = r
        if a.json and results:
            with open(a.json, "x") as f:
                json.dump(dict(files=results) if several else r, f, indent=1)
        if not results:
            sys.exit(1)
    except (OSError, ValueError) as e:
        sys.exit(f"passes.py: {e}")


if __name__ == "__main__":
    main()
