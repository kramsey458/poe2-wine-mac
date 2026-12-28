#!/usr/bin/env python3
"""Review of patches 56, 57, 59 and 68 together over many frames. Offscreen, no game. Private Wine prefix only.

setup  clones a clean engine into a new private prefix, compiles evening12.cpp and, with DXC, its shaders.
play   the same frames without the options, with each of them, with all, and with everything the candidate launch sets.
       Every frame must have the same bits.
stray  a compute queue drops stores while a pixel shader reads null views and records behind live views. What the driver
       reads as zero without the options has to stay zero with them.
routes the same for null and empty views that were copied, replaced or made in other ways.
edge   one pass writes a part of a target and the next pass reads it. The target is read again when the GPU has been done
       for long. Both reads have to agree, for every format that a launch makes compressible, and for some that it does not.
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
FORCED = {}  # from --set, stronger than the settings of an arm
NEAR, PACKED, TILES = (session.OPTIONS[n] for n in ("near-zero-reads", "packed-color", "effect-tiles"))
THREE = {**NEAR, **PACKED, **TILES}
# The two launches that somebody may play with, and all of it.
SMALL, COLOR = {**NEAR, **TILES, "DXMT_LAB_TILE_LAYOUTS": "tested"}, {**NEAR, **PACKED}
ALL = {**SMALL, **PACKED}
CANDIDATE = ("stage-store-reuse", "stalls", "pixels", "packed-color", "effect-tiles")
# How a part of a target is written, as WAYS in evening12.cpp.
COPY, UPLOAD, FILTER, WHOLE, SPRITES, COPIES, COVER = 1, 513, 10248, 8200, 50184, 1048577, 548872
WAYS = {COPY: "partial copy from a texture", UPLOAD: "partial copy from a buffer", FILTER: "small filter over a part", WHOLE: "small filter over all",
        SPRITES: "blended sprites with depth", COPIES: "four partial copies",
        COVER: "sprites below an opaque one"}
FLAT = (COPY, UPLOAD, FILTER, WHOLE)
# With --set DXMT_LAB_COPY_BLOCKS=off the partial copies have to fail, and with DXMT_LAB_TILE_LAYOUTS=off the small filters. The two kinds of
# sprites pass either way, and so does the action play. They only show that the rule does no harm. check_ready.py shows the fault in Metal alone.
# DXGI format, name, arm, settings, ways. "plain" keeps the viewable layout of every color target, "narrow" the default tiles.
EDGE = [(26, "RG11B10F", "packed", PACKED, FLAT), (26, "RG11B10F", "off", {}, FLAT), (26, "RG11B10F", "both", {**PACKED, **TILES}, (SPRITES,)),
        *((code, what, arm, extra, ways) for code, what in ((10, "RGBA16F"), (87, "BGRA8"), (91, "BGRA8_SRGB"), (34, "RG16F"), (41, "R32F"))
          for arm, extra, ways in (("off", {}, FLAT), ("plain", {"DXMT_LAB_COLOR": "0"}, FLAT), ("narrow", {"DXMT_LAB_DISTRIBUTE": ""}, (FILTER, WHOLE)))),
        (10, "RGBA16F", "tiles", TILES, (SPRITES,)), (28, "RGBA8", "off", {}, FLAT), (16, "RG32F", "off", {}, FLAT),
        *((code, what, "off", {}, (COPY, UPLOAD)) for code, what in ((40, "D32F"), (55, "D16"), (45, "D24S8"), (20, "D32FS8"))),
        (20, "D32FS8", "tiles", TILES, (SPRITES,)),
        *((code, what, arm, extra, (*ways, SPRITES, COVER)) for arm, extra in (("small", SMALL), ("color", COLOR), ("all", ALL))
          for code, what, ways in ((26, "RG11B10F", FLAT), (10, "RGBA16F", FLAT), (87, "BGRA8", FLAT), (91, "BGRA8_SRGB", FLAT), (34, "RG16F", FLAT), (41, "R32F", FLAT),
                                   (40, "D32F", (COPY, UPLOAD)), (55, "D16", (COPY, UPLOAD)), (20, "D32FS8", (COPY, UPLOAD))))]
# Patch 71 does not cover several copies into one target. These fail about once in 20,000 reads, so they need many rounds.
EDGE += [(41, "R32F", "several", {}, (COPIES,)), (40, "D32F", "several", {}, (COPIES,)), (26, "RG11B10F", "several", PACKED, (COPIES,)), (28, "RGBA8", "several", {}, (COPIES,))]
LAYOUTS = 15  # cases of the action layouts
SHADERS = {"vs_full": "vs", "vs_sprite": "vs", "ps_read": "ps", "ps_scene": "ps", "ps_sprite": "ps", "ps_mix": "ps", "ps_half": "ps", "ps_edge": "ps", "ps_edge4": "ps", "ps_edge2": "ps", "ps_depth": "ps", "ps_none": "ps", "ps_routes": "ps", "ps_look": "ps",
           "ps_sum": "ps", "ps_show": "ps", "cs_make": "cs", "cs_fx": "cs", "cs_edge": "cs", "cs_tally": "cs"}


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
    env.update(DXMT_LAB_COLOR_LOG="1", DXMT_LAB_GROUP_LOG="1", **{**extra, **FORCED})
    probe.check_prefix(work, identity, env)
    probe.require(not log.exists(), "Choose a new run name.")
    stop = threading.Event()

    def look():
        while not stop.wait(.1):
            count = log.read_bytes().count(b"\nM ") if log.exists() else 0
            if count <= len(watch):
                continue
            found = subprocess.run(["/usr/bin/pgrep", "-f", r"C:.evening12.exe"], capture_output=True, text=True).stdout.split()
            size = max((footprint(int(p)) for p in found), default=0)
            watch.append(size)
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
                native=max(map(int, re.findall(r"LABCOLOR \d+ native (\d+)", text)), default=0), store=re.findall(r"LABSTORE (.*)", text), lit=Counter(s.split(" ", 5)[5] for s in lines if s.startswith("N ")), seconds=round(time.monotonic() - begin, 1))
    return [s for s in lines if s.startswith(("F ", "M "))], bad, seen


def candidate(work, name, more=()):
    """The settings of the launch that somebody will play with."""
    env = {**session.RECORDER, **{k: v for n in (*CANDIDATE, *more) for k, v in session.OPTIONS[n].items()}}
    (work / "Logs").mkdir(exist_ok=True)
    return {k: v.replace("{logs}", str(work / "Logs")).replace("{home}", str(work)).replace("{run}", name) for k, v in env.items()}


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("action", choices=("setup", "play", "stray", "routes", "edge", "layouts", "cuts", "memory"))
    p.add_argument("work", type=Path)
    p.add_argument("--engine", type=Path, help="setup: clean grid Wine engine")
    p.add_argument("--build", type=Path, help="setup: output folder of iterate.py build or build.py")
    p.add_argument("--dxc", type=Path, help="setup: the DXC archive that run.py uses")
    p.add_argument("--name", default="run")
    p.add_argument("--frames", type=int, default=240)
    p.add_argument("--early", type=int, default=160, help="play: from this frame on the queue waits for a signal that nobody has promised yet")
    p.add_argument("--cycles", type=int, default=64)
    p.add_argument("--format", type=int, action="append", help="edge: only these DXGI formats")
    p.add_argument("--way", type=int, action="append", choices=sorted({*WAYS, *range(LAYOUTS)}), help="edge: only these ways to write, layouts: only these cases")
    p.add_argument("--rounds", type=int, default=300, help="edge: every round makes eight writes, or two large ones")
    p.add_argument("--seed", type=int, default=0, help="other random numbers")
    p.add_argument("--set", action="append", default=[], metavar="KEY=VALUE", help="another setting for every arm, wins over the arm's own")
    p.add_argument("--raw", action="store_true", help="play: read every target back in every frame")
    p.add_argument("--arm", action="append", help="only these")
    p.add_argument("--dump", action="append", default=[], help="play: write the pictures of this frame to drive_c/evening")
    a = p.parse_args()
    os.umask(0o077)
    work = Path(os.path.abspath(a.work))
    if a.action == "setup":
        return setup(work, a.engine.resolve(strict=True), a.build.resolve(strict=True), a.dxc.resolve(strict=True))
    wrong = 0
    # Every run gets these, also the one without options.
    FORCED.update(dict(s.split("=", 1) for s in a.set), **({"EVENING_SEED": str(a.seed)} if a.seed else {}))
    if a.action == "play":
        arms = {"off": {}, "again": {}, "near": NEAR, "packed": PACKED, "tiles": TILES, "both": {**PACKED, **TILES}, "three": THREE, "small": SMALL, "color": COLOR, "all": ALL,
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
    elif a.action in ("stray", "routes"):
        plain = {}
        for arm, extra in {"off": {}, "near": NEAR, "three": THREE, "small": SMALL, "color": COLOR, "all": ALL}.items():
            if a.arm and arm not in a.arm and arm != "off":
                continue
            for kind, what in {0: "inside the view", 1: "behind the view", 2: "to a null view", 4: "to the counters of copied null views"}.items() if a.action == "stray" else ((0, "to a null view"),):
                _, bad, seen = play(work, f"{a.name}-{arm}-{kind}", [a.action, a.frames, kind], extra)
                lit = seen["lit"]
                plain.setdefault(kind, lit)
                # D3D12 leaves open what a slot reads that nobody ever wrote.
                worse = {k: f"{v} of {a.frames} frames" for k, v in lit.items() if k not in plain[kind] and "never written" not in k}
                wrong += bool(worse)
                print(f"{arm:6} stores {what}: frames with a value that is not zero {dict(lit)}, messages {len(bad)}{'  WORSE THAN off: ' + str(worse) if worse else ''}", flush=True)
        print("FAIL reads that are zero today return something else" if wrong else "PASS nothing that is zero without the options is anything else with them")
    elif a.action == "cuts":
        for arm, extra in {"off": {}, "small": SMALL, "color": COLOR, "whole": {**COLOR, "DXMT_LAB_COPY_BLOCKS": "off"}}.items():
            if a.arm and arm not in a.arm:
                continue
            if arm == "off":
                play(work, f"{a.name}-spoil", ["cuts", 60, 1], extra)
                text = (work / f"{a.name}-spoil.log").read_text(errors="replace")
                probe.require(all(n != "0" for n in re.findall(r"^CUTS .* copies [1-9]\d* wrong (\d+)", text, re.M)), "The check misses a wrong pixel")
            _, bad, _ = play(work, f"{a.name}-{arm}", ["cuts", a.frames, 0], extra)
            text = (work / f"{a.name}-{arm}.log").read_text(errors="replace")
            rows = re.findall(r"^CUTS (.*) copies (\d+) wrong (\d+)", text, re.M)
            wrong += len(rows) != 12 or any(int(n) for _, _, n in rows)
            print(f"{arm:6} {sum(int(n) for _, n, _ in rows)} copies, wrong {({k: int(n) for k, _, n in rows if int(n)})}, {re.search(r'CUTS ways (.*)', text)[1]}, messages {len(bad)}", flush=True)
            print("".join(f"   {s}\n" for s in re.findall(r"^C .*", text, re.M)[:4] + bad[:2]), end="", flush=True)
        print("FAIL a copy differs from the result of the CPU" if wrong else "PASS every copy has the bits that the CPU expects")
    elif a.action == "layouts":
        for case in range(LAYOUTS):
            if a.way and case not in a.way:
                continue
            first = None
            for arm, extra in {"off": {}, "tiles": TILES, "small": SMALL, "all": ALL}.items():
                _, bad, seen = play(work, f"{a.name}-{case}-{arm}", ["layouts", a.frames, case], extra)
                text = (work / f"{a.name}-{case}-{arm}.log").read_text(errors="replace")
                early, bits, some, what = re.search(r"^LAYOUT \d+ frames \d+ wrong (\d+) hash (\w+) expect (\d+) (.*)", text, re.M).groups()
                small, refused = (sum(map(int, re.findall(rf"{k} (\d+)", text))) for k in ("LABEFFECTS", "LABLARGER"))
                want = int(some) * a.frames if arm == "small" else 0
                first = first or bits
                ok = not int(early) and bits == first and small == want and not bad
                wrong += not ok
                print(f"{what:42} {arm:5} small tiles {small}, expected {want}, refused {refused}, depth read too early {early}, "
                      f"{'same pixels' if bits == first else 'OTHER PIXELS'}, messages {len(bad)}{'' if ok else '  FAIL'}", flush=True)
        print("FAIL" if wrong else "PASS only passes that cannot change depth or stencil get small tiles")
    elif a.action == "edge":
        # One of 100 to 1000 writes is read too early. Run an arm three times before you call it clean.
        for code, what, arm, extra, ways in EDGE:
            if a.format and code not in a.format or a.arm and arm not in a.arm or arm == "several" and not a.arm:
                continue
            for way in ways:
                if a.way and way not in a.way:
                    continue
                name = f"{a.name}-{code}-{arm}-{way}"
                _, bad, _ = play(work, name, ["edge", a.rounds, way, code], extra)
                text = (work / (name + ".log")).read_text(errors="replace")
                pairs, blocks, same = map(int, re.search(r"EDGE format \d+ ways \d+ pairs (\d+) wrong blocks (\d+) same (\d+)", text).groups())
                rows = re.findall(r"^E .*", text, re.M)
                wrong += bool(rows) or not pairs or bool(same)
                print(f"{what:10} {arm:6} {WAYS[way]:27} {len(rows)} of {pairs} are read too early, {blocks} blocks of 16 x 16"
                      f"{f', {same} CHANGED NOTHING' if same else ''}, messages {len(bad)}", flush=True)
                print("".join(f"   {s}\n" for s in rows[:2] + bad[:2]), end="", flush=True)
        print("FAIL the next pass reads old pixels" if wrong else "PASS the next pass reads what was written")
    else:
        for arm, extra in {"off": {}, "both": {**PACKED, **TILES}, "three": THREE}.items():
            if a.arm and arm not in a.arm:
                continue
            for early in ((10 ** 6, 0) if a.early else (0,)):
                watch = []
                rows, bad, seen = play(work, f"{a.name}-{arm}-{'late' if early else 'early'}", ["memory", a.cycles, early], extra, watch)
                level = [float(s.split()[2]) for s in rows if s.startswith("M ")]
                print(f"{arm:6} {'early' if not early else 'late':5} device MiB after every eighth cycle {level}, process footprint MiB at the same moments "
                      f"{[round(v) for v in watch]}, messages {len(bad)} {bad[:2]}, {seen}", flush=True)
                wrong += level[-1] > level[1] + 8 or watch[-1] > max(watch[1:4]) + 40
        print("FAIL the memory grows" if wrong else "PASS the memory stays at one level")
    sys.exit(bool(wrong))


if __name__ == "__main__":
    main()
