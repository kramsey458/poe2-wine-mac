#!/usr/bin/env python3
"""Check the pass recorder inside the patched Metal bridge, and measure its cost.

The fixture compiles the patched winemetal_unix.c and calls its real entry
points with an invented scene of 125 passes. It needs no Wine and no game.
"""
import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import re
import signal
import statistics
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import passes

FRAMEWORKS = "-framework Cocoa -framework Metal -framework MetalFX -framework QuartzCore -framework ColorSync -lsqlite3".split()
FIELDS = "kind width height samples colors format0 format1 depth load store draws indirect switches pipelines blended " \
         "depth_writes instances render resolve placed vertices".split()


SANITIZERS = {"address": ["-fsanitize=address,undefined", "-fno-sanitize-recover=undefined", "-g"], "thread": ["-fsanitize=thread", "-g"]}


def build(source, folder, arch, sanitize=None, name="check58.m"):
    metal = source.resolve(strict=True) / "winemetal"
    flags = ["/usr/bin/clang", "-arch", arch, *SANITIZERS.get(sanitize, ())]
    code, exe, stubs = folder / "check.o", folder / "check", folder / "stubs.c"
    subprocess.run([*flags, "-ObjC", "-std=gnu11", "-O2", "-UNDEBUG", "-Wall", "-Werror", "-Wno-deprecated-declarations",
                    "-Wno-unused-function", "-Wno-nullability-completeness", "-I", metal, "-I", metal / "unix",
                    "-I", metal.parent.parent / "include", "-I", metal.parent / "airconv", "-c", HERE / name,
                    "-o", code], check=True, timeout=120)
    # The shader converter, Wine events and the shader cache are never reached.
    probe = subprocess.run([*flags, code, *FRAMEWORKS, "-o", exe], capture_output=True, text=True, timeout=120)
    names = re.findall(r'^\s*"_(\w+)", referenced from', probe.stderr, re.M)
    if any(not re.match(r"SM50|NtSetEvent$|_Cache|_WMTSetMetalShaderCachePath$", n) for n in names):
        raise RuntimeError(f"Unexpected missing symbols: {names}")
    stubs.write_text("".join(f"void {n}(void) {{ __builtin_trap(); }}\n" for n in names))
    subprocess.run([*flags, code, stubs, *FRAMEWORKS, "-o", exe], check=True, timeout=120)
    return exe


class Run:
    settings = {}  # check68.py repeats every case with pixel counts.

    def __init__(self, exe, folder, mode, rule="1,20000,64,0", hitches="all", record=True, code=0, extra=()):
        self.path = folder / f"{mode}.{rule}.{hitches}.{record}.bin"
        env = {k: v for k, v in os.environ.items() if not k.startswith("DXMT_")}
        env.setdefault("MTL_DEBUG_LAYER", "0" if mode in ("screen", "cost") else "1")
        env.update(ASAN_OPTIONS="detect_leaks=0", TSAN_OPTIONS="exitcode=66")  # Any report fails the case.
        env.update(self.settings)
        if hitches:
            env["DXMT_LAB_HITCHES"] = hitches
        if record:
            env.update(DXMT_LAB_PASSES=str(self.path), DXMT_LAB_PASSES_RULE=rule)
        r = subprocess.run([exe, mode, *map(str, extra)], capture_output=True, env=env, timeout=600)
        self.out, self.err = r.stdout.decode(), r.stderr
        assert r.returncode == code, (mode, r.returncode, r.stderr[-2000:])
        rows = [list(map(int, s.split()[2:])) for s in self.out.splitlines() if s.startswith("ROW ")]
        self.truth = [dict(zip(FIELDS, r)) for r in rows]
        self.pixels = next((s for s in self.out.splitlines() if s.startswith("PIXELS ")), None)
        self.capture = passes.read(self.path) if self.path.exists() else None
        self.frames = self.capture.frames if self.capture else []
        self.heads = {f.head.ticket: f.head for f in self.frames}


def check_rows(run, frame, extra=0):
    """Every recorded number of one frame against what the scene asked for."""
    rows, buffers = frame.rows(), frame.buffers()
    uploads = [r for r in rows if r.kind == 2]
    main = [r for r in rows if r.kind != 2]
    assert len(uploads) == 1 and uploads[0].vertices == 1 << 20 and uploads[0].draws == 7
    whole, both = passes.WHOLE, passes.COPY_SOURCE | passes.COPY_TARGET | passes.SOURCE_PLACED
    at = rows.index(uploads[0])
    assert sorted(frame.copies()) == sorted(passes.Copy(at, *c) for c in (
        (256, 256, 92, 92, both | whole, 0, 2, 2 * 65536), (64, 32, 92, 92, both, 0, 1, 2048),
        (256, 256, 92, 0, passes.COPY_SOURCE | passes.SOURCE_PLACED | whole, 0, 1, 65536),
        (128, 128, 0, 92, passes.COPY_TARGET, 0, 1, 16384))), frame.copies()
    assert len(main) == len(run.truth) + extra == frame.head.renders + frame.head.computes
    assert uploads[0].queue != main[0].queue and len({r.queue for r in main}) == 1
    draws = [0] * len(rows)
    for p in frame.psos():
        draws[p[0]] += p[4]
    prior = early = 0
    for i, (r, want) in enumerate(zip(main, run.truth)):
        have = dict(kind=r.kind, width=r.width, height=r.height, samples=r.samples, colors=sum(map(bool, r.formats[:8])),
                    format0=r.formats[0], format1=r.formats[1], depth=r.formats[8], load=r.load, store=r.store, draws=r.draws,
                    indirect=r.indirect, switches=r.switches, pipelines=r.pipelines, blended=r.blended,
                    depth_writes=r.depth_writes, instances=r.instances, render=int(r.kind == 0),
                    resolve=int(bool(r.flags & passes.RESOLVE)),
                    placed=r.placed | bool(r.flags & passes.DEPTH_PLACED) << 8, vertices=r.vertices)
        assert have == want, (i, have, want)
        assert draws[rows.index(r)] or r in main
        a, b, c, d = r.times
        begin, commit, start, end, *_ = buffers[r.buffer]
        assert begin < commit and start < end
        assert c < d and start <= c and d <= end + 1000, (i, r.times, start, end)
        if r.kind == 0:
            assert a < b and start <= a and b <= end + 1000, (i, r.times, start, end)
        if i % 4 == 0 or i >= 64: # the fragment stage waits for the previous pass
            early = max(early, prior - c)
        prior = d
    total = sum(p[4] for p in frame.psos())
    assert total == sum(r.draws for r in main), "draws by pipeline"
    names = {p[2] for p in frame.psos()}
    assert {0xa0000000 + i for i in range(12)} | {0xb0000000 + i for i in range(12)} | {0xc0000000} <= names
    h = frame.head
    assert h.draws == sum(r.draws for r in main if not r.kind) and h.dispatches == 6 and h.untimed == 0
    assert h.busy <= h.last - h.first and h.first >= h.begin and h.encode > 0
    assert abs(sum(passes.shares(rows)) - passes.union([s for r in rows for s in passes.stages(r)])) < 10
    assert early < 20000, f"A dependent pass started {early} ns early"
    return early


def functional(exe, folder):
    plain = Run(exe, folder, "truth", hitches=None, record=False)
    assert plain.capture is None and b"LAB" not in plain.err, "The default path must stay silent"
    print("PASS off by default")

    r = Run(exe, folder, "truth")
    assert r.pixels == plain.pixels and sorted(r.heads) == list(range(1, 41)) and all(f.kept for f in r.frames)
    assert not any(passes.losses(r.capture)[k] for k in ("missing", "counted_lost", "untimed_passes", "missed_passes"))
    early = max(check_rows(r, f, 12 if f.head.ticket == 30 else 0) for f in r.frames)
    assert {t["placed"] for t in r.truth} == {0, 1, 2, 256}
    for t, h in r.heads.items():
        assert (h.waits, h.early) == (1 + (t % 8 == 4), t % 8 == 0), (t, h.waits, h.early)
    log = folder / "truth.log"
    log.write_bytes(r.err)
    both = passes.cross_check(r.capture, passes.own_lines(r.capture, log)[2])
    assert both == dict(matched=39, different=0, only_in_log=0), both
    gaps = passes.intervals(r.frames)
    assert gaps["count"] == 39 and abs(gaps["median_ms"] - 10) < .01 and gaps["over_25_ms"] == 1 and gaps["coverage"] == 1
    assert abs(gaps["excess_over_20_ms_per_minute"] - 25 / (.425 / 60)) < 1
    print(f"PASS {len(r.frames)} frames of {len(r.truth)} passes match the scene, the copies, the waits, the pixels and the interval log. "
          f"Dependent passes overlap by {early} ns at most")

    r = Run(exe, folder, "truth", rule="7,20000,64,0")
    due = {t for t in r.heads if t % 7 == 0}
    prior, slow = None, set()
    for t, h in sorted(r.heads.items()):
        if h.busy >= 2e7 or (prior and (h.shown - prior.shown >= 2e7 or h.request - prior.request >= 2e7)):
            slow.add(t)
        prior = h
    kept = {f.head.ticket for f in r.frames if f.kept}
    assert sorted(r.heads) == list(range(1, 41)) and 20 in slow and kept == due | slow
    assert slow == {t for t, h in r.heads.items() if h.flags & passes.SLOW}
    print(f"PASS sampled {len(due)} and slow {len(slow)} frames selected afterwards, {len(r.heads)} headers")

    r = Run(exe, folder, "truth", hitches=None)
    assert r.capture is None and b"LABPASSES off reason=hitches" in r.err and r.pixels == plain.pixels
    r = Run(exe, folder, "truth", rule="0,1,2,3")
    assert r.capture is None and b"LABPASSES off reason=rule" in r.err and r.pixels == plain.pixels
    r = Run(exe, folder, "limit", rule="1,1000,1,0")
    limit = [t for t, h in r.heads.items() if h.flags & passes.LIMIT]
    assert sorted(r.heads) == list(range(1, 91)) and 20 < len(limit) < 60 and limit == list(range(limit[0], 91))
    assert not any(f.kept for f in r.frames if f.head.ticket in limit) and r.path.stat().st_size < 1 << 21
    print(f"PASS refused rules. {len(limit)} frames kept totals only past a 1 MB limit")

    r = Run(exe, folder, "flood")
    assert r.pixels == plain.pixels and sorted(r.heads) == list(range(1, 41))
    assert r.heads[20].flags & passes.OVERFLOW and r.heads[20].missed_rows == 126 and r.heads[20].rows == 1024
    assert r.heads[25].flags & passes.OVERFLOW and r.heads[25].busy and not r.heads[25].rows
    assert [t for t, h in r.heads.items() if h.flags & passes.OVERFLOW] == [20, 25]
    check_rows(r, r.frames[25], 0)
    print("PASS too many passes or command buffers are counted")

    r = Run(exe, folder, "answers")
    assert len(r.frames) >= 90 - 33 and r.pixels == plain.pixels
    for t, h in r.heads.items():
        assert bool(h.flags & passes.NO_DISPLAY) == (t % 10 == 3) and bool(h.flags & passes.DROPPED) == (t % 10 == 6)
    gaps = passes.intervals(r.frames)
    assert gaps["coverage"] < .9 and abs(gaps["median_ms"] - 10) < .01
    print(f"PASS missing display callbacks do not block. Observed {gaps['coverage']:.0%}")

    r = Run(exe, folder, "stall")
    loss = passes.losses(r.capture)
    assert r.pixels == plain.pixels and loss["missing"] == loss["counted_lost"] > 10 and loss["no_store"] > 10, loss
    assert max(r.heads) == 100 and r.frames[-1].kept
    check_rows(r, r.frames[-1])
    print(f"PASS a stopped writer loses and counts {loss['missing']} frames, then recovers")

    r = Run(exe, folder, "stuck")
    late = [t for t, h in r.heads.items() if h.flags & passes.UNFINISHED]
    assert late == [5] and len(r.frames) == max(r.heads) and r.pixels == plain.pixels, late
    print("PASS a command buffer that never runs is dropped, not awaited")

    r = Run(exe, folder, "late")
    late = [t for t, h in r.heads.items() if h.flags & passes.UNFINISHED]
    assert late == [2] and sorted(r.heads) == list(range(1, 81)) and r.pixels == plain.pixels, late
    for f in r.frames:  # Above all frame 66, which has the slot of frame 2.
        if f.head.flags & passes.NO_STORE:  # Nothing is written while frame 2 is awaited, so storage runs out.
            assert 2 < f.head.ticket < 52 and not f.kept
        elif f.head.ticket != 2:
            check_rows(r, f)
    print("PASS a pass that outlives its frame, and then its slot, changes no other frame")

    r = Run(exe, folder, "threads")
    loss = passes.losses(r.capture)
    assert not any(h.flags & (passes.OVERFLOW | passes.NO_BUFFER) for h in r.heads.values()), "More command buffers than a frame records"
    assert sorted(r.heads) == list(range(1, 61)) and not loss["missed_passes"] and r.pixels == plain.pixels, loss
    side = 0
    for f in r.frames:
        rows, own = f.rows(), {}
        for p in f.psos():
            own.setdefault(p[0], []).append(p)
        assert len(rows) >= len(r.truth) + 1
        for i, x in enumerate(rows):
            entries = own.get(i, [])
            assert len(entries) == x.pipelines and len({p[2:4] for p in entries}) == x.pipelines, (f.head.ticket, i)
            assert sum(p[4] for p in entries) == (x.draws if x.kind != 2 else 0), (f.head.ticket, i)
            if (x.width, x.height, x.kind) == (256, 256, 0):
                assert (x.draws, x.switches, x.pipelines) == (5, 5, 4) and sorted(p[4] for p in entries) == [1, 1, 1, 2]
                side += 1
        main = [x for x in rows if x.kind != 2 and (x.width, x.height) != (256, 256)]
        assert [(x.width, x.draws, x.pipelines) for x in main] == [(t["width"], t["draws"], t["pipelines"]) for t in r.truth]
    assert side > 200, side
    print(f"PASS {side} passes from four other threads keep their own draws and pipelines")

    r = Run(exe, folder, "halt")
    assert r.pixels == plain.pixels and max(r.heads) == 20 and b"LABHITCH ambiguous=1" in r.err
    print("PASS a second presenting layer ends the recording")

    r = Run(exe, folder, "kill", code=-signal.SIGKILL)
    assert len(r.frames) >= 33 and all(f.kept for f in r.frames)
    check_rows(r, r.frames[-1])
    data = r.path.read_bytes()
    torn = passes.read_binary(data[:-1000])
    assert len(torn.frames) == len(r.frames) - 1 and torn.torn > 0
    print(f"PASS killed at frame 35 with {len(r.frames)} frames on disk. A torn tail is ignored")


ARMS = ("off", "intervals", "passes")


def measure(exe, folder, cycles, length, sync):
    """ABBA blocks inside one process. Shows a small window that takes no input."""
    r = Run(exe, folder, "screen", rule="7,20000,1024,0", extra=(cycles, length, int(sync)))
    names = "block arm index wall cpu process shown busy first last".split()
    rows = [dict(zip(names, map(float, s.split()[1:]))) for s in r.out.splitlines() if s.startswith("SAMPLE ")]
    assert len(rows) == cycles * 6 * length
    skip, per_block = max(8, length // 8), {}
    for i, v in enumerate(rows):
        if v["index"] < skip or i + 1 == len(rows) or v["index"] == length - 1:
            continue
        b = per_block.setdefault((int(v["block"]) // 6, int(v["arm"])), {k: [] for k in ("wall", "cpu", "process", "busy", "step", "shown")})
        for k in ("wall", "cpu", "process", "busy"):
            b[k].append(v[k])
        b["step"].append(v["last"] - rows[i - 1]["last"])
        if v["shown"] and rows[i - 1]["shown"]:
            b["shown"].append(v["shown"] - rows[i - 1]["shown"])
    result = {"cycles": cycles, "frames_per_arm": 2 * cycles * (length - skip - 1), "lost": passes.losses(r.capture)}
    text = [f"fixture, {len(r.truth)} passes, {sum(t['draws'] for t in r.truth)} draws, sync={int(sync)}, {cycles} cycles, "
            f"{result['frames_per_arm']} frames an arm"]
    for key, title, pick in (("busy", "GPU busy us", statistics.median), ("step", "GPU completion step us", statistics.median),
                             ("wall", "encode wall us", statistics.median), ("cpu", "encode thread CPU us", statistics.fmean),
                             ("process", "process CPU us", statistics.fmean), ("shown", "display interval us", statistics.fmean)):
        value = {a: [pick(per_block[c, a][key]) for c in range(cycles)] for a in range(3)}
        line = f"{title:24}" + "".join(f" {ARMS[a]} {statistics.median(value[a]):9.1f}" for a in range(3))
        for a in (1, 2):
            d = [y - x for x, y in zip(value[0], value[a])]
            low, high = min(d), max(d)
            line += f" | {ARMS[a]}-off {statistics.median(d):+8.1f} [{low:+.1f}, {high:+.1f}]"
        text.append(line)
    for a in range(3):
        every = sorted(x for c in range(cycles) for x in per_block[c, a]["shown"])
        q = [passes.quantile(every, p) / 1000 for p in (.5, .95, .99)]
        text.append(f"display {ARMS[a]:9} n={len(every)} median/p95/p99 ms {q[0]:.2f}/{q[1]:.2f}/{q[2]:.2f} "
                    f"over 12.5/20/25 ms {sum(x > 12500 for x in every)}/{sum(x > 20000 for x in every)}/{sum(x > 25000 for x in every)}")
    loss = result["lost"]
    text.append(f"recorder: {loss['written']} of {loss['presents']} presents, {loss['frames_with_passes']} with passes, "
                f"{loss['untimed_passes']} untimed, {loss['missed_passes']} missed, {r.path.stat().st_size / 1e6:.1f} MB")
    return "\n".join(text)


@contextmanager
def place(keep):
    if keep:
        keep.mkdir(mode=0o700)
        yield keep
    else:
        with tempfile.TemporaryDirectory(prefix="capture-check-") as name:
            yield Path(name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Patched renderer src directory from the source build")
    parser.add_argument("--arch", choices=("x86_64", "arm64"), default="x86_64")
    parser.add_argument("--sanitize", choices=SANITIZERS, help="Build the checks with a sanitizer. Any report fails")
    parser.add_argument("--measure", type=int, metavar="CYCLES", help="Measure the cost instead. Opens a small window")
    parser.add_argument("--calls", action="store_true", help="Time single recorder calls instead")
    parser.add_argument("--length", type=int, default=96, help="Frames in each block")
    parser.add_argument("--sync", action="store_true", help="Pace the window to the display")
    parser.add_argument("--keep", type=Path, help="New folder for the program and its output")
    args = parser.parse_args()
    with place(args.keep) as folder:
        exe = build(args.source, folder, args.arch, args.sanitize)
        if args.calls:
            r = Run(exe, folder, "cost")
            print(args.arch, *(s[5:].replace(" ", " ns ", 1) for s in r.out.splitlines() if s.startswith("COST ")), sep="\n")
        elif args.measure:
            print(args.arch, measure(exe, folder, args.measure, args.length, args.sync))
        else:
            functional(exe, folder)
            print(f"PASS {args.arch}" + (f" with the {args.sanitize} sanitizer" if args.sanitize else ""))


if __name__ == "__main__":
    main()
