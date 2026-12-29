#!/usr/bin/env python3
"""Review of patch 68 on the real DX12 driver, offscreen, no game. Private Wine prefix only.

setup  clones a clean engine into a new private prefix and compiles tiles12.cpp.
check  the same pictures without small tiles, with them, with pixel counts and with both, under the launcher's other settings.
       Nothing here presents a frame, so the recorder counts in the first 128 command buffers only and writes no file.
       One or two repeats stay below that.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check68_wine as lab
sys.path.insert(0, str(HERE.parent))

import session

SETTINGS = {k: v for k, v in session.LAUNCHER.items() if k.startswith("DXMT_LAB_")}


def one(work, name, repeats, only, extra):
    env, log, identity = dict(json.loads((work / "env.json").read_text()), **SETTINGS, **extra), work / (name + ".log"), (work / "Prefix").stat()
    lab.probe.require(not log.exists(), "Choose a new run name.")
    lab.probe.check_prefix(work, identity, env)
    try:
        lab.probe.command([env["WINELOADER"], r"C:\tiles12.exe", str(repeats), *only], work / "Prefix/drive_c", env, log, 110)
    finally:
        lab.probe.stop_server(work, identity, env)
    lines = log.read_text(errors="replace").splitlines()
    lab.probe.require("TILES12 end" in lines, f"Incomplete run: {lines[-3:]}")
    bad = [s for s in lines if "failed assertion" in s or "Device error" in s]
    lab.probe.require(not bad, f"Metal reported: {bad[:2]}")
    small = [int(s.split()[-1]) for s in lines if "LABEFFECTS " in s]
    joined = [int(s.split()[-1]) for s in lines if "LABTILES " in s]
    return {s.split()[1]: s.split(maxsplit=2)[2] for s in lines if s.startswith("TILE12 ")}, small, joined, sum(s.startswith("FRESH12 ") for s in lines)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("action", choices=("setup", "check"))
    p.add_argument("work", type=Path)
    p.add_argument("--engine", type=Path, help="setup: clean grid Wine engine")
    p.add_argument("--build", type=Path, help="setup: output folder of iterate.py build or build.py")
    p.add_argument("--name", default="run")
    p.add_argument("--repeats", type=int, default=3)
    p.add_argument("--only", action="append", default=[], help="part of a case name")
    p.add_argument("--set", type=lambda s: s.split("=", 1), action="append", default=[], metavar="NAME=VALUE")
    a = p.parse_args()
    os.umask(0o077)
    work = Path(os.path.abspath(a.work))
    if a.action == "setup":
        lab.setup(work, a.engine.resolve(strict=True), a.build.resolve(strict=True))
        subprocess.run([shutil.which("x86_64-w64-mingw32-clang++"), "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-static", HERE / "tiles12.cpp",
                        "-ld3d12", "-ld3dcompiler_47", "-ldxguid", "-o", work / "Prefix/drive_c/tiles12.exe"], check=True, timeout=120)
        return
    count = lambda n: dict(DXMT_LAB_HITCHES="all", DXMT_LAB_PASSES=str(work / f"{a.name}-{n}.bin"), DXMT_LAB_PASSES_PIXELS="1", DXMT_LAB_PASSES_RULE="1,20000,64,0")
    both, tiles = dict(a.set), {"DXMT_LAB_EFFECT_TILES": "1"}
    runs = {"off": {}, "again": {}, "tiles": tiles, "pixels": count("pixels"), "both": {**tiles, **count("both")}}
    seen = {}
    for name, extra in runs.items():
        pictures, small, joined, fresh = one(work, f"{a.name}-{name}", a.repeats, a.only, {**both, **extra})
        lab.probe.require(bool(sum(small)) == ("DXMT_LAB_EFFECT_TILES" in extra), f"{name}: small tiles in {small} passes")
        seen[name] = pictures
        print(f"{name:7} {len(pictures)} cases, passes with small tiles {sum(small)}, joined {sum(joined)}, first use of new textures differs in {fresh}", flush=True)
    wrong = [f"{name} {case}: {v}, without the option {seen['off'][case]}" for name, pictures in seen.items() for case, v in pictures.items()
             if v != seen["off"][case] or v.split()[1] != "0"]
    print("\n".join(wrong) or f"PASS {len(seen['off'])} cases give the same colors, depth and stencil in all five runs of {a.repeats} repeats")
    sys.exit(bool(wrong))


if __name__ == "__main__":
    main()
