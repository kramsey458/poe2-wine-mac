#!/usr/bin/env python3
"""Cause known pauses in a real DX12 window and check the cause that freezes.py names.

setup  clones a clean engine into a new private Wine prefix and compiles the fixtures.
check  causes one pause of every kind and compares it with the report. Three launches.
bench  interleaves whole processes: no recording, frame intervals, intervals and stalls.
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
import freezes
import run as probe

# Where each pause was spent and the cause that must lead the report. With more than one, "two" needs both and the others any.
WANT = {
    "pipeline": ("inside DXMT same_thread:pipeline",),
    "list": ("inside DXMT via_list:pipeline",),
    "maker": ("inside DXMT via_pipeline:pipeline",),
    "apart": ("undecided undecided:game_waiting",),
    "own": ("undecided undecided:game_waiting",),
    "ahead": (),
    "sleep": ("outside DXMT outside:game_waiting",),
    "spin": ("outside DXMT outside:game_working",),
    "two": ("inside DXMT same_thread:pipeline", "outside DXMT outside:game_waiting"),
    "upload": ("outside DXMT outside:first_writes",),
    "file": ("outside DXMT outside:game_waiting", "outside DXMT outside:game_working", "outside DXMT outside:game_mixed"),
    "heap": ("inside DXMT same_thread:resource",),
    "allocator": ("inside DXMT same_thread:allocator",),
    "slots": ("GPU same_thread:slot_wait",),
    "queue": ("GPU via_lock:queue_lock",),
    "fence": ("GPU gpu_wait:fence_event",),
    "block": ("GPU same_thread:fence_wait",),
    "gpu": ("GPU gpu_wait:fence_event", "GPU same_thread:drawable_wait", "GPU gpu:gpu_work"),
    # Situations in which an earlier reader named the wrong cause.
    "early": ("outside DXMT outside:game_waiting",),
    "late": ("undecided undecided:idle_gpu_wait",),
    "signal": ("undecided undecided:idle_gpu_wait",),
    "tail": ("GPU gpu_wait:fence_event",),
    "helper": ("undecided undecided:game_waiting",),
    "short": ("undecided undecided:game_waiting",),
    "tiny": ("outside DXMT via_list:between_calls",),  # "code" must follow: a thread's totals are written at its next call.
    "code": ("outside DXMT via_list:game_working",),
    "touch": ("outside DXMT outside:game_working",),
}
# What the report must also say.
MORE = {"own": dict(ended_with="pipeline"), "sleep": dict(ended_with=None, busy_in=None), "queue": dict(holder="slot_wait"), "late": dict(ended_with="pipeline"),
        "signal": dict(ended_with="pipeline"), "helper": dict(ended_with="resource"), "short": dict(ended_with="descriptors"),
        "new": dict(not_recorded="threads")}
OVERLAP = {"apart": "pipeline", "early": "pipeline"}
# In a run of its own, 9 ms of game work in every frame. The gaps come from 15 ms more GPU work.
STEADY = {"more": ("GPU gpu:gpu_work", "GPU gpu_wait:fence_event", "GPU gpu_wait:frame_pacing", "GPU same_thread:drawable_wait")}
# In a run of its own, because the recorder never gets a slot back.
CROWD = {"crowd": None, "new": ("undecided undecided:game_waiting",)}


def setup(work, engine, build, fixtures=("stall12", "capture12")):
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
    for name in fixtures:
        subprocess.run([compiler, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-static", HERE / (name + ".cpp"), "-ld3d12",
                        "-ldxgi", "-ld3dcompiler_47", "-ldxguid", "-luser32", "-o", drive / (name + ".exe")], check=True, timeout=120)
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


def launch(work, name, program, record, extra=()):
    env, log, identity = dict(json.loads((work / "env.json").read_text()), **dict(extra)), work / (name + ".log"), (work / "Prefix").stat()
    probe.check_prefix(work, identity, env)
    probe.require(not log.exists(), "Choose a new run name.")
    path = work / (name + ".stalls")
    if record != "off":
        env["DXMT_LAB_HITCHES"] = "all"
    if record == "stalls":
        env["DXMT_LAB_STALLS"] = str(path)
    try:
        probe.command([env["WINELOADER"], *program], work / "Prefix/drive_c", env, log, 100)
    finally:
        probe.stop_server(work, identity, env)
    return log.read_text(errors="replace").splitlines(), path


def check(work, name, wants, options=()):
    lines, path = launch(work, name, [r"C:\stall12.exe", *options, *wants], "stalls")
    probe.require(any(s.startswith("STALL12 end ") for s in lines), "Incomplete run.")
    recording = freezes.Recording(path)
    result = freezes.analyse(recording)
    good = True
    for s in lines:
        if not s.startswith("STALL12 ") or s.startswith("STALL12 end"):
            continue
        _, ticket, pause, length = s.split()
        want = wants[pause]
        if want is None:
            continue
        # Queued frames can move the visible gap a little later.
        near = [g for g in result["gaps"] if int(ticket) <= g.cur.ticket <= int(ticket) + 4]
        g = max(near, key=lambda g: g.ns, default=None)
        pieces = [p for p in g.pieces if p.ns >= g.excess / 5] if g else []
        found = [f"{freezes.side(p)} {p.proof}:{p.cause}" for p in pieces]
        if pause == "ahead":  # A burst on another thread that nobody waited for.
            ok = not any("pipeline" in f for f in found)
        elif pause == "two":
            ok = {*want} <= {*found}
        else:
            ok = found[:1] != [] and found[0] in want and g.side == freezes.side(pieces[0])
        ok = ok and (pause not in OVERLAP or any(c == OVERLAP[pause] for _, c, _ in g.overlaps))
        ok = ok and all(pieces[0].detail.get(k) == v for k, v in MORE.get(pause, {}).items())
        good &= ok
        print(f"{'PASS' if ok else 'FAIL'} {pause:9} caused {float(length):6.1f} ms | " + (
            f"gap {g.ns / 1e6:5.1f} ms {g.side}: " + g.line().split(" ", 2)[2] if g else "no gap"))
    print(f"{len(recording.frames)} frames, {result['missing']} without times, {result['notes_lost']} notes lost, {path.stat().st_size >> 10} KiB")
    for s in result["not_recorded"]:
        print("NOT RECORDED: " + s)
    return good and not result["missing"] and not result["notes_lost"]


ARMS = ("off", "intervals", "stalls")


def bench(work, name, rounds, frames, cycles, interval):
    """The scene of patch 58's fixture: 125 passes and about 1,800 draws a frame."""
    order, result = (0, 1, 2, 2, 1, 0), {}
    for c in range(cycles):
        for k, a in enumerate(order):
            lines, path = launch(work, f"{name}-{c}{k}", [r"C:\capture12.exe", str(frames), str(rounds), str(interval)], ARMS[a])
            rows = [list(map(float, s.split()[1:])) for s in lines if s.startswith("FRAME12 ")]
            probe.require(f"CAPTURE12 end {frames}" in lines and len(rows) == frames, "Incomplete run.")
            rows = rows[60:]
            steps = sorted(b[0] - a_[0] for a_, b in zip(rows, rows[1:]))
            item = dict(period_us=(rows[-1][0] - rows[0][0]) / (len(rows) - 1), record_us=statistics.fmean(r[2] for r in rows),
                        submit_us=statistics.fmean(r[3] for r in rows), present_us=statistics.fmean(r[4] for r in rows))
            result.setdefault((c, a), []).append(item)
            line = f"{ARMS[a]:9} " + " ".join(f"{k} {v:8.1f}" for k, v in item.items()) + f" p99 {steps[int(.99 * len(steps))] / 1000:.2f} ms"
            if ARMS[a] == "stalls":
                r = freezes.Recording(path)
                line += f" | {len(r.frames)} frames, {max(f.notes_lost for f in r.frames)} notes lost, {path.stat().st_size >> 10} KiB"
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
    parser.add_argument("--pauses", help="check: only these, separated by commas")
    parser.add_argument("--rounds", type=int, default=24)
    parser.add_argument("--frames", type=int, default=460)
    parser.add_argument("--cycles", type=int, default=1)
    parser.add_argument("--interval", type=int, choices=(0, 1), default=0)
    parser.add_argument("--corner", action="store_true", help="check: show only four pixels of the window")
    a = parser.parse_args()
    os.umask(0o077)
    work = Path(os.path.abspath(a.work))
    if a.action == "setup":
        setup(work, a.engine.resolve(strict=True), a.build.resolve(strict=True))
    elif a.action == "check":
        every = {**WANT, **STEADY, **CROWD}
        if a.pauses:
            runs = [(a.name, {k: every[k] for k in a.pauses.split(",")}, ())]
        else:
            runs = [(a.name, WANT, ()), (a.name + "-steady", STEADY, ("base=9", "more", "more")), (a.name + "-crowd", CROWD, ())]
        corner = ("corner",) if a.corner else ()
        raise SystemExit(not all([check(work, name, wants, (*corner, *options)) for name, wants, options in runs]))
    else:
        bench(work, a.name, a.rounds, a.frames, a.cycles, a.interval)


if __name__ == "__main__":
    main()
