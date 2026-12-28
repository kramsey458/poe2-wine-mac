#!/usr/bin/env python3
"""Draw a fading effect through D3D12 with and without the early discard of patch 77, in a new private Wine prefix. Offscreen.

setup  clones a clean engine, installs one source-built driver and compiles the fixture. The shaders need a native DXC.
check  the same pixels with the option, and one new test in one shader. Off is the default. A folder of
       converted shaders never serves a shader of the other setting.
"""
import argparse
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import run as probe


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
    subprocess.run([compiler, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-static", HERE / "fade12.cpp", "-ld3d12",
                    "-ldxguid", "-o", drive / "fade12.exe"], check=True, timeout=120)
    for entry in ("vs", "ps"):  # DXIL, the only format that the option looks at.
        subprocess.run([dxc, "-T", entry + "_6_0", "-E", entry, "-O3", HERE / "fade12.hlsl", "-Fo", drive / f"fade12-{entry}.bin"], check=True, timeout=60)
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


def launch(work, name, value, store=None):
    env, log, identity = json.loads((work / "env.json").read_text()), work / (name + ".log"), (work / "Prefix").stat()
    probe.check_prefix(work, identity, env)
    probe.require(not log.exists(), "Choose a new run name.")
    env["DXMT_LAB_GROUP_LOG"] = "1"
    if value:
        env["DXMT_LAB_EARLY_DISCARD"] = value
    if store:
        env.update(DXMT_LAB_STAGE_STORE="reuse", DXMT_LAB_STAGE_STORE_PATH=str(store))
    try:
        probe.command([env["WINELOADER"], r"C:\fade12.exe"], work / "Prefix/drive_c", env, log, 110)
    finally:
        probe.stop_server(work, identity, env)
    text = log.read_text(errors="replace")
    probe.require(re.search(r"(?m)^FADE12 end\r?$", text), f"Incomplete run. See {log}")
    rows = re.findall(r"(?m)^FADE12 target (\d) hash (\w+) kept (\d+) (\d+) (\d+) (\d+) of (\d+)", text)
    probe.require(len(rows) == 2, f"Missing pixels in {log}")
    found = re.findall(r"LABSTORE reuse lookups=(\d+) hits=(\d+) ", text)
    return rows, re.findall(r"LABEARLY (\d+) \d+", text), [tuple(map(int, f)) for f in found]


def check(work, name):
    plain, none, _ = launch(work, name + "-off", None)
    odd, still, _ = launch(work, name + "-odd", "yes")
    early, tests, _ = launch(work, name + "-on", "1")
    probe.require(not none and not still and odd == plain, "Off is not the default.")
    probe.require(tests == ["1"], f"Expected one new test in one shader, found {tests}")
    probe.require(early == plain, f"The pixels differ: {plain} and {early}")
    for row in plain:
        first, half, more, all_, size = map(int, row[2:])
        probe.require(size // 8 < half < first < more < size and more < all_ <= size, f"Unexpected coverage {row}")
    store = work / (name + "-stages")
    counts = []
    for step, value, want in (("store-off", None, []), ("store-on", "1", ["1"]), ("store-again", "1", [])):
        rows, tests, found = launch(work, f"{name}-{step}", value, store)
        probe.require(rows == plain and tests == want, f"{step}: wrong pixels or a shader of the other setting")
        counts += found
    probe.require(len(counts) == 3 and [hits < lookups for lookups, hits in counts] == [True, True, False], f"Unexpected store use {counts}")
    print(f"PASS {2 * 512 * 256} blended colors are the same with the option. One shader got one test. The store kept both versions apart")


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
