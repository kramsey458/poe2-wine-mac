#!/usr/bin/env python3
"""Draw a chain of passes through D3D12 with and without even starts (patch 81), in a new private Wine prefix.

setup   clones a clean engine, installs one source-built driver and compiles the fixture.
check   offscreen: the same pixels with every value of the option, and how many passes the rule held in each mode.
        It must start only where a pass clears its one color and uses the depth that the pass in front drew.
window  the values that depend on Present, in a window of 128 x 128 points without input. The display must be on.
        Also records the passes. abba.py must find the blocks in the recording and compare them.
fresh   the same frames together with patch 80 (DXMT_LAB_FRESH_PACING), in the window and picture size that it accepts.
"""
import argparse
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import statistics
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import abba
import passes
import run as probe

LEAD = dict(DXMT_LAB_LEAD="1", DXMT_LAB_HEAP_LEAD="1", DXMT_LAB_TEXTURE_LEAD="1")
WAITS = dict(DXMT_LAB_VERTEX_WAITS="1")
# Held passes in three frames, and marked passes in one. There is no Present, so the rule stays on after the first
# marked pass: 13 passes of the first frame, then all but the clear at the start of a frame. "soon" has too few
# passes in front at first. In "reader", the vertices of three passes per frame read the image of the pass in
# front. Only patch 76 lets them start early. Without it, they wait for all pixels as ever.
HELD = {"plain": (13 + 2 * 23, 1), "soon": (9 + 2 * 16, 1), "lists": (13 + 2 * 23, 1), "submissions": (13 + 2 * 23, 1),
        "reader": (13 + 2 * 23, 1), "twice": (15 + 2 * 25, 2)}
NEVER = ("kept", "two", "size", "colored", "cleared", "between", "undrawn", "alone", "flat", "apart")
# As in check80_wine.py. Our Wine gives two drawables only to a program with the game's file name.
GAME = "fixture/PathOfExile.exe"
PACED = dict(POE_WINE_TWO="1", POE_WINE_PIXEL_GRID="76/47", POE_WINE_SURFACE="1", POE_WINE_WAITS="1", DXMT_LAB_EDGE="1", DXMT_LAB_FRESH_PACING="1", DXMT_LAB_FRESH_RESERVE="5")
PASSES, AFTER, TAIL = 60, 28, 49  # window: in a frame, from the marked pass on, and those that "tail" holds


def setup(work, engine, build):
    probe.require(work.parent.is_dir() and not work.exists(), "Choose a new folder.")
    files = {name + ".dll": build / "obj/src" / name / (name + ".dll") for name in probe.DLLS}
    files["winemetal.so"] = build / "winemetal.so"
    hashes = {name: probe.digest(path) for name, path in files.items()}
    work.mkdir(mode=0o700)
    host, env = probe.profile(work, pwd.getpwuid(os.getuid()).pw_name)
    probe.clone(engine, work, host, files, hashes, True)
    compiler = shutil.which("x86_64-w64-mingw32-clang++")
    probe.require(compiler, "Add llvm-mingw's bin directory to PATH.")
    drive, identity = work / "Prefix/drive_c", (work / "Prefix").stat()
    subprocess.run([compiler, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-static", HERE / "even12.cpp", "-ld3d12", "-ldxgi",
                    "-ld3dcompiler_47", "-ldxguid", "-luser32", "-o", drive / "even12.exe"], check=True, timeout=120)
    (drive / GAME).parent.mkdir()
    shutil.copyfile(drive / "even12.exe", drive / GAME)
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


def launch(work, name, value, extra, *program, exe="even12.exe"):
    env, log, identity = json.loads((work / "env.json").read_text()), work / (name + ".log"), (work / "Prefix").stat()
    probe.check_prefix(work, identity, env)
    probe.require(not log.exists(), "Choose a new run name.")
    env.update(DXMT_LAB_TIMING="1", **extra)
    if value:
        env["DXMT_LAB_EVEN_STARTS"] = value
    try:
        probe.command([env["WINELOADER"], "C:\\" + exe.replace("/", "\\"), *program], work / "Prefix/drive_c", env, log, 90)
    finally:
        probe.stop_server(work, identity, env)
    text = log.read_text(errors="replace")
    probe.require(re.search(r"(?m)^EVEN12 end PASS\r?$", text) and "FAIL" not in text, f"Failed or incomplete run. See {log}")
    return text


def counts(text):
    parts = re.split(r"(?m)^EVEN12 (\w+) pixels \d+ wrong 0\r?$", text)
    return {name: [int(n) for n in re.findall(r"LABEVEN (\d+)", part)] for name, part in zip(parts[1::2], parts[2::2])}


def check(work, name):
    want = {mode: HELD.get(mode, (0, 0)) for mode in (*HELD, *NEVER)}
    for arm, value, extra in (("off", None, {}), ("odd", "yes", {}), ("on", "1", {}), ("on-waits", "1", WAITS), ("full", "full", {}),
                              ("full-waits", "full", WAITS), ("tail", "tail", {}), ("abba", "abba", {})):
        found = counts(launch(work, f"{name}-{arm}", value, {**LEAD, **extra}))
        for mode, (held, marked) in want.items():
            expected = [held - (9 if mode == "reader" and not extra else 0)] if value == "1" else [3 * marked] if value == "full" else \
                       [0] if value in ("tail", "abba") else []  # These two count presents, and there is none.
            probe.require(found.get(mode) == expected, f"{arm} {mode}: held {found.get(mode)} and not {expected}")
        print(f"PASS {arm}: {len(found)} modes, held {sum(map(sum, found.values()))}", flush=True)


def window(work, name, frames):
    turns = 2880  # twelve blocks of 240 for abba.py
    # The log counts the first 4,096 submissions only. There are three to a frame, and the first one draws.
    held = AFTER * sum(abba.switched_on(n) for n in range(min(turns, 4095 // 3 + 1)))
    for arm, value, frames, expected in (("on", "1", frames, AFTER * frames), ("full", "full", frames, frames),
                                         ("tail", "tail", frames, TAIL * (frames - 1)), ("abba", "abba", turns, held)):
        path = work / f"{name}-{arm}.bin"
        found = counts(launch(work, f"{name}-{arm}", value, dict(LEAD, **WAITS, DXMT_LAB_HITCHES="all", DXMT_LAB_PASSES=str(path)), "window", str(frames)))
        probe.require(found == {"window": [expected]}, f"{arm}: held {found} and not {expected}")
        print(f"PASS window {arm}: {frames} frames of {PASSES} passes, {expected} held passes in the log. Recording: {path}", flush=True)
        kept = [f for f in passes.read(path).frames if f.kept and passes.complete(f.head)]
        rows = {sum(bool(r.flags & passes.HELD) for r in f.rows()) for f in kept}
        probe.require(rows == {"on": {AFTER}, "full": {0}, "tail": {TAIL}, "abba": {0, AFTER}}[arm], f"{arm}: the recording shows {rows} held passes")
        if arm == "abba":
            abba.show(abba.compare(passes.read(path).frames, even=True))


def fresh(work, name, loops, more):
    # The log counts the first 4,096 submissions only, and patch 80 reports every 1,200 frames.
    frames = 1300
    for arm, value, extra in (("alone", "1", {}), ("off", None, PACED), ("both", "1", PACED), ("both-abba", "abba", PACED)):
        path = work / f"{name}-{arm}.bin"
        text = launch(work, f"{name}-{arm}", value, {**LEAD, **WAITS, **more, **extra, "DXMT_LAB_HITCHES": "all", "DXMT_LAB_PASSES": str(path)}, "window", str(frames), str(loops), exe=GAME)
        held = {None: [], "1": [AFTER * frames], "abba": [AFTER * sum(map(abba.switched_on, range(frames)))]}[value]
        probe.require(counts(text) == {"window": held}, f"{arm}: held {counts(text)} and not {held}")
        lines = re.findall(r"LABFRESH ([^\r\n]*)", text)
        states = [s for s in lines if not s.startswith("frames")]
        probe.require(states == (["on, reserve 5 ms"] if extra else []), f"{arm}: patch 80 says {states}")
        kept = [f for f in passes.read(path).frames if f.kept and passes.complete(f.head)]
        gpu = statistics.median(f.head.busy for f in kept) / 1e6
        if extra:
            paced, waited = map(int, re.search(r"frames \d+ paced (\d+) waited (\d+) ms", " ".join(lines)).groups())
            probe.require(paced > 600 and waited, f"{arm}: patch 80 paced {paced} frames, {waited} ms. The GPU needs {gpu:.1f} ms. Choose more loops.")
        print(f"PASS fresh {arm}: {frames} frames, last one exact, held {sum(held)}, {gpu:.1f} ms GPU." + (f" LABFRESH {lines[-1]}" if extra else ""), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("setup", "check", "window", "fresh"))
    parser.add_argument("work", type=Path)
    parser.add_argument("--engine", type=Path, help="setup: clean grid Wine engine")
    parser.add_argument("--build", type=Path, help="setup: output folder of iterate.py build or build.py")
    parser.add_argument("--name", default="run")
    parser.add_argument("--frames", type=int, default=600)
    parser.add_argument("--loops", type=int, default=1500, help="fresh: work for each pixel. The GPU must need 5 ms or more.")
    parser.add_argument("--set", action="append", default=[], metavar="NAME=VALUE", help="fresh: one more variable for every run")
    a = parser.parse_args()
    probe.require(1 < a.frames <= 1300, "Give 2 to 1,300 frames.")
    os.umask(0o077)
    work = Path(os.path.abspath(a.work))
    if a.action == "setup":
        probe.require(a.engine and a.build, "setup needs --engine and --build")
        setup(work, a.engine.resolve(strict=True), a.build.resolve(strict=True))
    elif a.action == "check":
        check(work, a.name)
    elif a.action == "fresh":
        fresh(work, a.name, a.loops, dict(x.split("=", 1) for x in a.set))
    else:
        window(work, a.name, a.frames)


if __name__ == "__main__":
    main()
