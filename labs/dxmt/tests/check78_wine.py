#!/usr/bin/env python3
"""Draw an effect with its own depth through D3D12 with and without the depth test of patch 78, in a new private Wine prefix. Offscreen.

setup  clones a clean engine, installs one source-built driver and compiles the fixture. The shaders need a native DXC.
check  the same pixels in 31 kinds of passes with the option off, on, taken from the shader store and beside the other options.
       The log must name the passes that may read the depth buffer, and hidden layers must get cheap.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]
import run as probe
from check79_wine import end

CASES = ("read-only writable with-stencil stencil-kept less list-again indirect cleared moved-away two-lists half-cleared writes-depth "
         "stencil-counts half-range array denied 16-bit bias-nearer bias-away bias-less-away bias-less-nearer typeless typeless-stencil viewports "
         "indirect-writes indirect-first copied no-depth query alternating submissions").split()
OTHERS = {"DXMT_LAB_" + name: value for name, value in (
    ("ZERO_ALPHA", "1"), ("EARLY_DISCARD", "1"), ("NARROW_OUTPUTS", "1"), ("TILES", "1"), ("LEAD", "1"), ("HEAP_LEAD", "1"), ("TEXTURE_LEAD", "1"),
    ("VERTEX_WAITS", "1"), ("BUFFER_GROUPS", "1"), ("PIXEL_LOOPS", "1"), ("QUAD_EXIT", "1"), ("NEAR_ZERO", "1"), ("PACKED_COLOR", "1"))}


def setup(work, engine, build, dxc):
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
    subprocess.run([compiler, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-static", HERE / "first12.cpp", "-ld3d12",
                    "-ldxguid", "-o", drive / "first12.exe"], check=True, timeout=120)
    for entry in ("vs", "ps", "fill", "reveal"):  # DXIL, the only format that the option looks at.
        subprocess.run([dxc, "-T", ("vs" if entry == "vs" else "ps") + "_6_0", "-E", entry, "-O3", HERE / "first12.hlsl", "-Fo",
                        drive / f"first12-{entry}.bin"], check=True, timeout=60)
    try:
        probe.command([env["WINELOADER"], "reg.exe", "add", r"HKCU\Software\Wine\WineDbg", "/v", "ShowCrashDialog", "/t",
                       "REG_DWORD", "/d", "0", "/f"], drive, env, work / "setup.log", 120)
        for name in hashes:
            if name.endswith(".dll"):
                probe.require(probe.digest(drive / "windows/system32" / name) == hashes[name], "Wrong prefix DLL " + name)
    finally:
        end(work, identity, env)
    (work / "env.json").write_text(json.dumps(env))
    print("Ready", work)


def launch(work, name, value, store=None, extra=(), listed=True):
    env, log, identity = dict(json.loads((work / "env.json").read_text()), **dict(extra)), work / (name + ".log"), (work / "Prefix").stat()
    drive = work / "Prefix/drive_c"
    probe.check_prefix(work, identity, env)
    probe.require(not log.exists(), "Choose a new run name.")
    env["DXMT_LAB_GROUP_LOG"] = "1"
    if listed:  # The driver's own list names a shader of the game.
        env["DXMT_LAB_DEPTH_FIRST_SHADERS"] = hashlib.sha1((drive / "first12-ps.bin").read_bytes()).hexdigest()[:8]
    if value:
        env["DXMT_LAB_DEPTH_FIRST"] = value
    if store:
        env.update(DXMT_LAB_STAGE_STORE="reuse", DXMT_LAB_STAGE_STORE_PATH=str(store))
    try:
        probe.command([env["WINELOADER"], r"C:\first12.exe"], drive, env, log, 110)
    finally:
        end(work, identity, env)
    text = log.read_text(errors="replace")
    probe.require(re.search(r"(?m)^FIRST12 end\r?$", text), f"Incomplete run. See {log}")
    rows = {case: (hash_, int(lit)) for case, hash_, lit in re.findall(r"(?m)^FIRST12 case (\S+) hash (\w+) lit (\d+) of", text)}
    probe.require(tuple(rows) == tuple(CASES), f"Missing pixels in {log}")
    passes = re.findall(r"LABDEPTH passes (\d+) read (\d+) written (\d+) cleared (\d+) unreadable (\d+)", text)
    return dict(rows=rows, times={k: int(v) for k, v in re.findall(r"FIRST12 time (\w+) (\d+) us", text)},
                pipelines=[tuple(map(int, p)) for p in re.findall(r"LABDEPTH pipelines (\d+) refused (\d+)", text)],
                passes=tuple(map(int, passes[-1])) if passes else None, converted=re.findall(r"LABFIRST (.*?)\r?\n", text),
                store=[tuple(map(int, f)) for f in re.findall(r"LABSTORE reuse lookups=(\d+) hits=(\d+) ", text)])


def check(work, name):
    store = work / (name + "-stages")
    seen = {step: launch(work, f"{name}-{step}", value, *args) for step, value, *args in (
        ("off", None), ("odd", "yes"), ("unlisted", "1", None, (), False), ("on", "1"), ("store-off", None, store), ("store-on", "1", store),
        ("store-again", "1", store), ("others-off", None, None, OTHERS), ("others-on", "1", None, OTHERS))}
    for step, got in seen.items():
        plain = seen["others-off" if step.startswith("others") else "off"]["rows"]
        wrong = [case for case in CASES if got["rows"][case] != plain[case]]
        probe.require(not wrong, f"{step}: different pixels in {', '.join(wrong)}")
        on = step in ("on", "store-on", "store-again", "others-on")
        probe.require(on == bool(got["passes"]) == bool(got["pipelines"]) and not any(bad for _, bad in got["pipelines"]), f"{step}: unexpected pipelines {got}")
        probe.require(set(got["converted"]) == ({"yes"} if on and step != "store-again" else set()), f"{step}: unexpected conversions {got['converted']}")
        if on:
            # At the 64th pass. Written: moved-away, two-lists, writes-depth, indirect-writes. Unreadable: array, denied, 16-bit, no-depth.
            probe.require(got["passes"] == (64, 55, 4, 1, 4),
                          f"{step}: the wrong passes read the depth buffer: {got['passes']}")
            before = seen["others-off" if step.startswith("others") else "off"]["times"]
            probe.require(got["times"]["hidden"] < before["hidden"] / 2, f"{step}: hidden layers cost {got['times']} instead of {before}")
    partly = [case for case, (_, lit) in seen["off"]["rows"].items() if 3000 < lit < 60000]
    probe.require(len(partly) >= 8 and all(lit for _, lit in seen["off"]["rows"].values()), f"Too few cases with hidden and visible pixels: {seen['off']['rows']}")
    # The second form is stored under its own key, once for each direction of the depth test. The usual stages stay valid.
    fresh = [lookups - hits for lookups, hits in (seen[step]["store"][-1] for step in ("store-off", "store-on", "store-again"))]
    probe.require(fresh[0] and fresh[1:] == [2, 0], f"Unexpected store use {fresh}")
    print(f"PASS {len(CASES)} kinds of passes have the same pixels. 2000 hidden layers: {seen['off']['times']['hidden']} -> {seen['on']['times']['hidden']} us, "
          f"2000 visible ones: {seen['off']['times']['visible']} -> {seen['on']['times']['visible']} us, passes {seen['on']['passes']} and {seen['others-on']['passes']}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("setup", "check"))
    parser.add_argument("work", type=Path)
    parser.add_argument("--engine", type=Path, help="setup: clean grid Wine engine")
    parser.add_argument("--build", type=Path, help="setup: output folder of iterate.py build or build.py")
    parser.add_argument("--dxc", type=Path, help="setup: native DXC")
    parser.add_argument("--name", default="run")
    a = parser.parse_args()
    os.umask(0o077)
    work = Path(os.path.abspath(a.work))
    if a.action == "setup":
        probe.require(a.engine and a.build and a.dxc, "setup needs --engine, --build and --dxc")
        setup(work, a.engine.resolve(strict=True), a.build.resolve(strict=True), a.dxc.resolve(strict=True))
    else:
        check(work, a.name)


if __name__ == "__main__":
    main()
