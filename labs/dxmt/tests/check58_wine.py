#!/usr/bin/env python3
"""Run the DX12 pass fixture through the whole renderer in a new private Wine prefix.

setup  clones a clean engine, installs one source-built driver and compiles the fixture.
check  compares the recorder file with the passes the fixture asked for.
bench  interleaves whole processes: no recording, frame intervals, intervals and passes.
"""
import argparse
import json
import os
from pathlib import Path
import pwd
import shutil
import statistics
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import passes
import run as probe
import shaders

ARMS = ("off", "intervals", "passes")


def setup(work, engine, build):
    probe.require(work.parent.is_dir() and not work.exists(), "Choose a new folder.")
    files = {name + ".dll": build / "obj/src" / name / (name + ".dll") for name in probe.DLLS}
    files["winemetal.so"] = build / "winemetal.so"
    hashes = {name: probe.digest(path) for name, path in files.items()}
    work.mkdir(mode=0o700)
    host, env = probe.profile(work, pwd.getpwuid(os.getuid()).pw_name)
    probe.clone(engine, work, host, files, hashes, True)
    drive, identity = work / "Prefix/drive_c", (work / "Prefix").stat()
    compiler = shutil.which("x86_64-w64-mingw32-clang++")
    probe.require(compiler, "Add llvm-mingw's bin directory to PATH.")
    subprocess.run([compiler, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-static", HERE / "capture12.cpp", "-ld3d12",
                    "-ldxgi", "-ld3dcompiler_47", "-ldxguid", "-luser32", "-o", drive / "capture12.exe"], check=True, timeout=120)
    env.pop("DXMT_LAB_TIMING", None)
    try:
        probe.command([env["WINELOADER"], "reg.exe", "add", r"HKCU\Software\Wine\WineDbg", "/v", "ShowCrashDialog", "/t",
                       "REG_DWORD", "/d", "0", "/f"], drive, env, work / "setup.log", 120)
        for name in hashes:
            if name.endswith(".dll"):
                probe.require(probe.digest(drive / "windows/system32" / name) == hashes[name], "Wrong prefix DLL " + name)
    finally:
        probe.stop_server(work, identity, env)
    (work / "env.json").write_text(json.dumps(env))
    print("Ready", work)


def trial(work, name, arm, frames, rounds, interval, rule, extra=()):
    env, log, identity = dict(json.loads((work / "env.json").read_text()), **dict(extra)), work / (name + ".log"), (work / "Prefix").stat()
    probe.check_prefix(work, identity, env)
    probe.require(not log.exists(), "Choose a new run name.")
    path = work / (name + ".bin")
    if arm != "off":
        env["DXMT_LAB_HITCHES"] = "all"
    if arm == "passes":
        env.update(DXMT_LAB_PASSES=str(path), DXMT_LAB_PASSES_RULE=rule)
    try:
        probe.command([env["WINELOADER"], r"C:\capture12.exe", str(frames), str(rounds), str(interval)],
                      work / "Prefix/drive_c", env, log, 90)
    finally:
        probe.stop_server(work, identity, env)
    lines = log.read_text(errors="replace").splitlines()
    probe.require(f"CAPTURE12 end {frames}" in lines, "Incomplete run. See " + str(log))
    rows = [list(map(float, s.split()[1:])) for s in lines if s.startswith("FRAME12 ")]
    probe.require(len(rows) == frames, "Missing frame rows.")
    want = [list(map(int, s.split()[1:])) for s in lines if s.startswith("PASS12 ")]
    return rows, want, passes.read(path) if path.exists() else None, log


def check(work, name, rounds, extra=()):
    listed = work / (name + ".txt")
    rows, want, capture, log = trial(work, name, "passes", 240, rounds, 0, "1,20000,256,0",
                                     [*extra, ("DXMT_LAB_SHADER_COUNTS", str(listed))])
    counted, made, bad = shaders.counts(listed)
    loss = passes.losses(capture)
    _, lines, rows58 = passes.own_lines(capture, log)
    both = passes.cross_check(capture, rows58)
    probe.require(len(want) == 125 and loss["presents"] >= 235 and loss["frames_with_passes"] == loss["written"] and not any(
        loss[k] for k in ("missing", "counted_lost", "missed_passes", "untimed_passes", "overflow", "unfinished")), str(loss))
    # The scene is not paced, so a frame can be replaced before the display shows it. All others have an interval, but the first.
    shown = sum(bool(f.head.shown) for f in capture.frames)
    probe.require(shown >= 200 and both["matched"] >= shown - 2 and not both["different"] and not both["only_in_log"], f"{both} of {shown} shown")
    # The calls that reach no Metal command are counted on the Windows side.
    rows12 = passes.hints(lines)
    probe.require(rows12 and all(d == 2 * n and a == n for n, d, a in rows12[1:]), f"Discards and aliasing barriers {rows12}")
    heads = [f.head for f in capture.frames[1:]]
    probe.require(all(h.waits == 1 for h in heads) and all(h.early == (h.ticket % 8 == 0) for h in heads),
                  f"Fence waits {[(h.ticket, h.waits, h.early) for h in heads[:20]]}")
    want_copy = (512, 256, passes.PACKED, passes.PACKED, passes.WHOLE | passes.COPY_SOURCE | passes.COPY_TARGET | passes.SOURCE_PLACED, 0, 1, 512 * 256)
    extra, uncounted = set(), set()
    for f in capture.frames:
        all_rows = f.rows()
        main = [r for r in all_rows if r.queue == all_rows[-1].queue]
        draws = [r for r in main if r.kind == 0 and r.draws and (r.width, r.height) in {(w, h) for _, w, h, *_ in want}]
        # The presenting pass scales the last image. It is not part of the fixture's list.
        scale, found = draws[len(want):], draws[:len(want)]
        have = [[i, r.width, r.height, int(r.formats[0] != 0), int(r.formats[8] != 0), r.draws, r.pipelines] for i, r in enumerate(found)]
        probe.require(have == want, f"Frame {f.head.ticket}: {next(((a, b) for a, b in zip(have, want) if a != b), len(have))}")
        probe.require(sum(r.kind == 1 and r.draws == 1 and r.vertices == 65536 for r in main) == 1, "Dispatch")
        extra.add((len(main) - len(want) - 1, len(scale)))
        probe.require([tuple(c)[1:] for c in f.copies()] == [want_copy], f"Copies {f.copies()}")
        named = {s for _, _, s, *_ in f.psos()}
        probe.require(len(named) >= 28, f"Only {len(named)} shaders are told apart")
        uncounted |= named - set(counted)
    # Only the renderer's own programs, such as the presenting one, have no counts.
    probe.require(not bad and len(uncounted) <= 2, f"{bad} bad lines, shaders without counts {sorted(map(hex, uncounted))}")
    # Every pixel shader of the scene is one loop around two products, a sum and a fraction of four components.
    pixel = {tuple(v[k] for k in ("loops", "depth", "loop_math", "loop_texture", "inputs", "used", "targets"))
             for s, (stage, v) in counted.items() if stage == "fragment"}
    probe.require(pixel == {(1, 1, 16, 0, 1, 1, 1)}, f"Counts {pixel}")
    # Depth passes write, opaque ones too, and every other pipeline only adds to what lies behind it.
    add, opaque, seen = (15, 1, 0, 1, 1, 0, 1, 1), (15, 0, 0, 0, 0, 0, 0, 0), set()
    for f in capture.frames:
        all_rows = f.rows()
        for row, state, _, pipeline, draws, *_ in f.psos():
            r, p = all_rows[row], made.get(pipeline)
            if r.kind or not draws or (r.width, r.height, r.formats[0]) not in {(1024, 1024, 0), (512, 512, 70), (1200, 675, 115), (2400, 1350, 115)}:
                continue
            probe.require(p and p.samples == 1 and not p.coverage and not p.early and p.depth == r.formats[8] and
                          [t.format for t in p.targets] == [x for x in r.formats[:1] if x], f"Pipeline {p} in a pass {r}")
            blends = bool(p.targets) and p.targets[0].blends
            probe.require(all(t[1:] == (add if blends else opaque) for t in p.targets) and state & 0x3ff == blends | (0x100 if p.targets else 0),
                          f"Blending {p.targets} with state {state:x}")
            test = shaders.testing(state, p)
            probe.require(test == ("no depth" if not p.depth else "<=" if blends else "<= writes") and not state >> 14, f"Depth {test}")
            seen.add((r.width, blends, test))
    probe.require(len(seen) == 7, f"Fixed states {sorted(seen)}")
    print(f"PASS {len(counted)} shaders are counted, and all but {len(uncounted)} of the recorded ones are among them")
    print(f"PASS {len(made)} pipelines with their blending, and the depth state of every draw")
    print(f"PASS {len(capture.frames)} frames through DX12. {len(want)} passes, {sum(w[5] for w in want)} draws and their sizes match, as do the copy, "
          f"{len(heads)} fence waits and the discards and aliasing barriers. "
          f"Matched {both['matched']} interval rows. Other passes a frame {sorted(extra)}. Coverage of GPU time {passes.busy_check(capture.frames):.3f}")


def bench(work, name, rounds, frames, cycles, interval):
    order, result = (0, 1, 2, 2, 1, 0), {}
    for c in range(cycles):
        for k, a in enumerate(order):
            rows, _, capture, log = trial(work, f"{name}-{c}{k}", ARMS[a], frames, rounds, interval, "7,20000,1024,0")
            rows = rows[60:]
            steps = sorted(b[0] - a_[0] for a_, b in zip(rows, rows[1:]))
            q = [passes.quantile(steps, p) / 1000 for p in (.5, .95, .99)]
            item = dict(period_us=(rows[-1][0] - rows[0][0]) / (len(rows) - 1), record_us=statistics.fmean(r[2] for r in rows),
                        submit_us=statistics.fmean(r[3] for r in rows), present_us=statistics.fmean(r[4] for r in rows))
            result.setdefault((c, a), []).append(item)
            line = f"{ARMS[a]:9} " + " ".join(f"{k} {v:8.1f}" for k, v in item.items()) + f" p50/p95/p99 {q[0]:.2f}/{q[1]:.2f}/{q[2]:.2f} ms"
            if capture:
                loss, v = passes.losses(capture), passes.intervals(capture.frames[60:])
                line += (f" | {loss['written']}/{loss['presents']} presents, {loss['frames_with_passes']} with passes, GPU "
                         f"{statistics.median(f.head.busy for f in capture.frames[60:]) / 1e6:.3f} ms, display p99 {v['p99_ms']:.2f}")
            print(line, flush=True)
    for key in ("period_us", "record_us", "submit_us", "present_us"):
        value = [[statistics.fmean(x[key] for x in result[c, a]) for c in range(cycles)] for a in range(3)]
        print(f"{key:10} off {statistics.fmean(value[0]):8.1f}" + "".join(
            f" | {ARMS[a]}-off {statistics.fmean(y - x for x, y in zip(value[0], value[a])):+7.1f} "
            f"[{min(y - x for x, y in zip(value[0], value[a])):+.1f}, {max(y - x for x, y in zip(value[0], value[a])):+.1f}]" for a in (1, 2)))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("setup", "check", "bench"))
    parser.add_argument("work", type=Path)
    parser.add_argument("--engine", type=Path, help="setup: clean grid Wine engine")
    parser.add_argument("--build", type=Path, help="setup: output folder of iterate.py build or build.py")
    parser.add_argument("--name", default="run")
    parser.add_argument("--rounds", type=int, default=24)
    parser.add_argument("--frames", type=int, default=460)
    parser.add_argument("--cycles", type=int, default=1)
    parser.add_argument("--interval", type=int, choices=(0, 1), default=0)
    parser.add_argument("--set", type=lambda s: s.split("=", 1), action="append", default=[], metavar="NAME=VALUE",
                        help="check: also set this renderer option, repeat for more")
    a = parser.parse_args()
    os.umask(0o077)
    work = Path(os.path.abspath(a.work))
    if a.action == "setup":
        setup(work, a.engine.resolve(strict=True), a.build.resolve(strict=True))
    elif a.action == "check":
        check(work, a.name, a.rounds, a.set)
    else:
        bench(work, a.name, a.rounds, a.frames, a.cycles, a.interval)


if __name__ == "__main__":
    main()
