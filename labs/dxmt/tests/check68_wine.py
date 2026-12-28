#!/usr/bin/env python3
"""Compare blended DX12 passes with and without small tiles, in a new private Wine prefix. Offscreen.

setup  clones a clean engine, installs one source-built driver and compiles the fixture.
check  both sides of every condition: the same pixels, depth and query, and small tiles only where expected.
bench  GPU time of heavy passes from the renderer's own log, in whole alternating processes.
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
import run as probe

OPTION = "DXMT_LAB_EFFECT_TILES"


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
    subprocess.run([compiler, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-static", HERE / "effects12.cpp", "-ld3d12",
                    "-ld3dcompiler_47", "-ldxguid", "-o", drive / "effects12.exe"], check=True, timeout=120)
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


def trial(work, name, value, repeats=0, extra=()):
    env, log, identity = dict(json.loads((work / "env.json").read_text()), **dict(extra)), work / (name + ".log"), (work / "Prefix").stat()
    probe.check_prefix(work, identity, env)
    probe.require(not log.exists(), "Choose a new run name.")
    if value:
        env[OPTION] = value
    try:
        probe.command([env["WINELOADER"], r"C:\effects12.exe", str(repeats)], work / "Prefix/drive_c", env, log, 110)
    finally:
        probe.stop_server(work, identity, env)
    lines = log.read_text(errors="replace").splitlines()
    probe.require("EFFECTS12 end" in lines, "Incomplete run. See " + str(log))
    # name, expects small tiles, repeats, hash, words that differ from the first, samples of the query
    rows = [s.split()[1:] for s in lines if s.startswith(("EFFECT12 ", "HEAVY12 "))]
    count = [int(s.split()[-1]) for s in lines if "LABEFFECTS " in s]
    gpu = [s[s.index("LABGPU "):].split() for s in lines if "LABGPU " in s]
    return rows, count, gpu


def check(work, name, extra=()):
    first, none, _ = trial(work, name + "-off", None, extra=extra)
    again, _, _ = trial(work, name + "-again", None, extra=extra)
    odd, still, _ = trial(work, name + "-odd", "yes", extra=extra)
    on, count, _ = trial(work, name + "-on", "1", extra=extra)
    probe.require(first == again, "The fixture does not repeat itself without the option.")
    probe.require(not none and not still and odd == first, "Off is not the default.")
    for a, b in zip(first, on):
        probe.require(a == b, f"{a[0]} differs: {a} and {b}")
        probe.require(int(a[4]) > 1000 or a[0] == "no-mask", f"{a[0]} is empty")
    query = next(r for r in on if r[0] == "query")
    probe.require(int(query[5]) > 1000, "The query counted nothing.")
    want = sum(int(r[1]) for r in on)
    probe.require(len(on) == len(first) == 14 and count == [want], f"Small tiles in {count} passes, expected {want}")
    print(f"PASS {len(on)} kinds of pass give the same pixels, depth and query. {want} of them used small tiles, as expected")


def bench(work, name, cycles, repeats, extra=()):
    seen = {}
    for c in range(cycles):
        for k, value in enumerate((None, "1", "1", None)):
            rows, _, gpu = trial(work, f"{name}-{c}{k}", value, repeats, extra)
            # LABGPU number kind render compute blit clear start end failed. The draw is the only render pass without a clear.
            times, prior = [], 0
            for g in gpu:
                begin, end = int(g[7]), int(g[8])
                if g[3] == "1" and g[6] == "0" and g[9] == "0":
                    times.append((end - max(begin, prior)) / 1e6)
                prior = max(prior, end)
            probe.require(len(times) == len(rows) * repeats, f"{len(times)} timed passes for {len(rows)} rows")
            for i, r in enumerate(rows):
                part = times[i * repeats:(i + 1) * repeats]
                seen.setdefault((r[0], bool(value)), []).append(statistics.median(part[len(part) // 4:]))
                seen.setdefault((r[0], "hash"), []).append(r[3])
    for key in dict.fromkeys(k for k, _ in seen):
        a, b = seen[key, False], seen[key, True]
        probe.require(len(set(seen[key, "hash"])) == 1, f"{key}: the pixels differ")
        print(f"{key:12} default {statistics.median(a):7.3f} ms [{min(a):.3f}, {max(a):.3f}]   small tiles {statistics.median(b):7.3f} ms "
              f"[{min(b):.3f}, {max(b):.3f}]   {100 * (statistics.median(b) / statistics.median(a) - 1):+5.1f} %   n={len(a)}+{len(b)} medians of {repeats - repeats // 4} passes")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("setup", "check", "bench"))
    parser.add_argument("work", type=Path)
    parser.add_argument("--engine", type=Path, help="setup: clean grid Wine engine")
    parser.add_argument("--build", type=Path, help="setup: output folder of iterate.py build or build.py")
    parser.add_argument("--name", default="run")
    parser.add_argument("--cycles", type=int, default=2)
    parser.add_argument("--repeats", type=int, default=32)
    parser.add_argument("--set", type=lambda s: s.split("=", 1), action="append", default=[], metavar="NAME=VALUE",
                        help="also set this renderer option, repeat for more")
    a = parser.parse_args()
    os.umask(0o077)
    work = Path(os.path.abspath(a.work))
    if a.action == "setup":
        setup(work, a.engine.resolve(strict=True), a.build.resolve(strict=True))
    elif a.action == "check":
        check(work, a.name, a.set)
    else:
        bench(work, a.name, a.cycles, a.repeats, a.set)


if __name__ == "__main__":
    main()
