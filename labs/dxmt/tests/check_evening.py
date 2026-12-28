#!/usr/bin/env python3
"""Review of patches 56, 57, 59 and 68 together over many frames. Offscreen, no game. Private Wine prefix only.

setup  clones a clean engine into a new private prefix, compiles evening12.cpp and, with DXC, its shaders.
play   the same frames without the options, with each of them, with all, and with everything the candidate launch sets.
       Every frame must have the same bits.
stray  a compute queue drops stores while a pixel shader reads null views and records behind live views. What the driver
       reads as zero without the options has to stay zero with them.
memory makes and releases the same areas many times. The memory must stay at one level.
"""
import argparse
from collections import Counter
import ctypes
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import check68_wine as lab
import run as probe
import session

LAUNCHER = {k: v for k, v in session.LAUNCHER.items() if k.startswith("DXMT_LAB_")}
NEAR, PACKED, TILES = (session.OPTIONS[n] for n in ("near-zero-reads", "packed-color", "effect-tiles"))
THREE = {**NEAR, **PACKED, **TILES}
CANDIDATE = ("stage-store-reuse", "stalls", "pixels", "packed-color", "near-zero-reads", "effect-tiles")
SHADERS = {"vs_full": "vs", "vs_sprite": "vs", "ps_read": "ps", "ps_scene": "ps", "ps_sprite": "ps", "ps_mix": "ps", "ps_half": "ps", "ps_edge": "ps", "ps_none": "ps",
           "ps_sum": "ps", "ps_show": "ps", "cs_make": "cs", "cs_fx": "cs"}


def shaders(work):
    drive, identity, env = work / "Prefix/drive_c", (work / "Prefix").stat(), json.loads((work / "env.json").read_text())
    shutil.copy(HERE / "evening12.hlsl", drive / "Compiler")
    env["WINEDLLOVERRIDES"] += ";dxcompiler,dxil=n"
    try:
        for name, stage in SHADERS.items():
            probe.command([env["WINELOADER"], r"C:\Compiler\dxc.exe", "-T", stage + "_6_0", "-E", name, "-O3", "evening12.hlsl", "-Fo",
                           rf"C:\evening\{name}.dxil"], drive / "Compiler", env, work / "dxc.log", 60)
    finally:
        probe.stop_server(work, identity, env)


def setup(work, engine, build, dxc):
    lab.setup(work, engine, build)
    drive = work / "Prefix/drive_c"
    compiler = shutil.which("x86_64-w64-mingw32-clang++")
    subprocess.run([compiler, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-static", HERE / "evening12.cpp", "-ld3d12", "-ldxgi", "-ldxguid",
                    "-o", drive / "evening12.exe"], check=True, timeout=120)
    probe.require(probe.digest(dxc) == probe.DXC, "Another DXC")
    probe.stage_dxc(dxc.read_bytes(), drive)
    (drive / "evening").mkdir()
    shaders(work)


def footprint(pid):
    """Physical footprint of a process in MiB, from proc_pid_rusage."""
    data = (ctypes.c_uint64 * 64)()
    return data[9] / 1048576 if not ctypes.CDLL(None).proc_pid_rusage(pid, 2, ctypes.byref(data)) else 0


def play(work, name, args, extra, watch=None):
    env, log, identity = dict(json.loads((work / "env.json").read_text()), **LAUNCHER), work / (name + ".log"), (work / "Prefix").stat()
    env.update(DXMT_LAB_COLOR_LOG="1", DXMT_LAB_GROUP_LOG="1", **extra)
    probe.check_prefix(work, identity, env)
    probe.require(not log.exists(), "Choose a new run name.")
    stop = threading.Event()

    def look():
        while not stop.wait(.2):
            found = subprocess.run(["/usr/bin/pgrep", "-f", r"C:.evening12.exe"], capture_output=True, text=True).stdout.split()
            size = max((footprint(int(p)) for p in found), default=0)
            watch.append((time.monotonic(), size))
    if watch is not None:
        threading.Thread(target=look, daemon=True).start()
    begin = time.monotonic()
    try:
        probe.command([env["WINELOADER"], r"C:\evening12.exe", *map(str, args)], work / "Prefix/drive_c", env, log, 170)
    finally:
        stop.set()
        probe.stop_server(work, identity, env)
    text = log.read_text(errors="replace")
    lines = text.splitlines()
    probe.require("EVENING end" in lines, f"Incomplete run: {lines[-3:]}")
    bad = [s for s in lines if re.search(r"failed assertion|Device error|err:|unhandled|Failed to|cannot|not supported|unsupported", s, re.I) and "winebth" not in s]
    seen = dict(small=sum(int(s.split()[-1]) for s in lines if "LABEFFECTS " in s), near=len(re.findall(r"LABNEAR \d+ \d+", text)),
                packed=[list(map(int, v)) for v in re.findall(r"LABPACKED (\d+) (\d+) (\d+)", text)],
                native=[int(v) for v in re.findall(r"LABCOLOR 0 native (\d+)", text)], store=re.findall(r"LABSTORE (.*)", text), lit=Counter(s.split(" ", 5)[5] for s in lines if s.startswith("N ")), seconds=round(time.monotonic() - begin, 1))
    return [s for s in lines if s.startswith(("F ", "M "))], bad, seen


def candidate(work, name):
    """The settings of the launch that somebody will play with."""
    env = {**session.RECORDER, **{k: v for n in CANDIDATE for k, v in session.OPTIONS[n].items()}}
    (work / "Logs").mkdir(exist_ok=True)
    return {k: v.replace("{logs}", str(work / "Logs")).replace("{home}", str(work)).replace("{run}", name) for k, v in env.items()}


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("action", choices=("setup", "play", "stray", "memory"))
    p.add_argument("work", type=Path)
    p.add_argument("--engine", type=Path, help="setup: clean grid Wine engine")
    p.add_argument("--build", type=Path, help="setup: output folder of iterate.py build or build.py")
    p.add_argument("--dxc", type=Path, help="setup: the DXC archive that run.py uses")
    p.add_argument("--name", default="run")
    p.add_argument("--frames", type=int, default=240)
    p.add_argument("--early", type=int, default=160, help="play: from this frame on the queue waits for a signal that nobody has promised yet")
    p.add_argument("--cycles", type=int, default=64)
    p.add_argument("--raw", action="store_true", help="play: read every target back in every frame")
    p.add_argument("--arm", action="append", help="only these")
    p.add_argument("--dump", action="append", default=[], help="play: write the pictures of this frame to drive_c/evening")
    a = p.parse_args()
    os.umask(0o077)
    work = Path(os.path.abspath(a.work))
    if a.action == "setup":
        return setup(work, a.engine.resolve(strict=True), a.build.resolve(strict=True), a.dxc.resolve(strict=True))
    wrong = 0
    if a.action == "play":
        arms = {"off": {}, "again": {}, "near": NEAR, "packed": PACKED, "tiles": TILES, "three": THREE,
                "cold": candidate(work, a.name + "-cold"), "warm": candidate(work, a.name + "-warm")}
        first = None
        for arm, extra in arms.items():
            if a.arm and arm not in a.arm and arm != "off":
                continue
            rows, bad, seen = play(work, f"{a.name}-{arm}", ["raw" if a.raw else "play", a.frames, a.early, *([f"{a.name}-{arm}", *a.dump] if a.dump else [])], extra)
            first = first or rows
            differ = [f"{x}\n      off: {y}" for x, y in zip(rows, first) if x != y]
            wrong += bool(differ) or len(rows) != a.frames
            print(f"{arm:7} {len(rows)} frames, {len(set(rows))} different, {len(differ)} differ from off, messages {len(bad)}, {seen}", flush=True)
            print("".join(f"   {s}\n" for s in differ[:3] + bad[:3]), end="", flush=True)
        print("FAIL" if wrong else f"PASS every frame has the same bits in all arms")
    elif a.action == "stray":
        plain = {}
        for arm, extra in {"off": {}, "near": NEAR, "three": THREE}.items():
            if a.arm and arm not in a.arm and arm != "off":
                continue
            for kind, what in enumerate(("inside the view", "behind the view", "to a null view")):
                _, bad, seen = play(work, f"{a.name}-{arm}-{kind}", ["stray", a.frames, kind], extra)
                lit = seen["lit"]
                plain.setdefault(kind, lit)
                worse = {k: f"{v} of {a.frames} frames" for k, v in lit.items() if k not in plain[kind]}
                wrong += bool(worse)
                print(f"{arm:6} stores {what}: frames with a value that is not zero {dict(lit)}, messages {len(bad)}{'  WORSE THAN off: ' + str(worse) if worse else ''}", flush=True)
        print("FAIL reads that are zero today return something else" if wrong else "PASS nothing that is zero without the options is anything else with them")
    else:
        for arm, extra in {"off": {}, "three": THREE}.items():
            if a.arm and arm not in a.arm:
                continue
            for early in (10 ** 6, 0):
                watch = []
                rows, bad, seen = play(work, f"{a.name}-{arm}-{'late' if early else 'early'}", ["memory", a.cycles, early], extra, watch)
                level = [float(s.split()[2]) for s in rows]
                third = max(1, len(watch) // 3)
                peaks = [max(s for _, s in watch[i:i + third] or [(0, 0)]) for i in (0, third, 2 * third)]
                print(f"{arm:6} {'early' if not early else 'late':5} device MiB after every eighth cycle {level}, process footprint peaks by thirds "
                      f"{[round(v) for v in peaks]}, messages {len(bad)} {bad[:2]}, {seen}", flush=True)
                wrong += level[-1] > level[1] + 8
        print("FAIL the memory grows" if wrong else "PASS the memory stays at one level")
    sys.exit(bool(wrong))


if __name__ == "__main__":
    main()
