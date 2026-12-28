#!/usr/bin/env python3
"""Check the memory account of patch 66 and price the first use of DX12 memory, in a private Wine prefix. Offscreen.

setup  clones a clean engine into a new private Wine prefix and compiles the two fixtures.
check  makes memory of known kinds and sizes, frees a part, and compares the account with it.
cost   allocates, writes, uses and frees every kind of memory and prints milliseconds for each MiB.
left   makes and releases pipelines or textures on a thread, ends the thread, and prints what stays behind on the macOS side.
"""
import argparse
from collections import defaultdict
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
import holds
import memory
import run as probe

STEPS = ("create", "enter", "write-first", "write-again", "gpu-first", "gpu-again", "release", "create-again", "write-after")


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
    for name in ("fresh12", "account12"):
        subprocess.run([compiler, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-static", HERE / (name + ".cpp"), "-ld3d12", "-ldxguid",
                        "-o", drive / (name + ".exe")], check=True, timeout=120)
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


def launch(work, name, args, extra=(), program="fresh12"):
    env, log, identity = {**json.loads((work / "env.json").read_text()), **{k: str(v) for k, v in dict(extra).items()}}, work / (name + ".log"), (work / "Prefix").stat()
    probe.check_prefix(work, identity, env)
    probe.require(not log.exists(), "Choose a new run name.")
    before = memory.sample()
    try:
        probe.command([env["WINELOADER"], rf"C:\{program}.exe", *map(str, args)], work / "Prefix/drive_c", env, log, 80)
    finally:
        probe.stop_server(work, identity, env)
    after = memory.sample()
    lines = log.read_text(errors="replace").splitlines()
    probe.require(program.upper() + " end" in lines, "Incomplete run.")
    return lines, before, after


def cost(work, name, cases):
    for i, (kib, count, threads, rounds, *way) in enumerate(cases):
        lines, before, after = launch(work, f"{name}-{i}", (kib, count, threads, rounds, *way))
        rows = defaultdict(list)
        for s in lines:
            if s.startswith("FRESH12 ") and len(s.split()) == 9:
                _, path, step, *values = s.split()
                rows[path, step].append(tuple(map(float, values)))
        first = f", pages entered first, way {way[0]}" if way and way[0] else ""
        print(f"\n{threads} thread(s), {count} x {kib} KiB each, {rounds} rounds{first}. Mac: free {before.free} MB, swap {before.swapped} MB, "
              f"{after.compressions - before.compressions} pages compressed during the run")
        print(f"{'ms for each MiB, median':24}" + "".join(f"{s:>14}" for s in STEPS))
        for path in dict.fromkeys(p for p, _ in rows):
            for label, k, form in (("", 0, "{:14.4f}"), ("  kernel CPU", 2, "{:14.4f}"), ("  faults", 3, "{:14.1f}"), ("  footprint MiB", 4, "{:14.3f}")):
                print(f"{path + label if not label else label:24}" + "".join(
                    form.format(statistics.median(v[k] for v in rows[path, s])) if (path, s) in rows else f"{'':14}" for s in STEPS))


def check(work, name):
    """The account must name every object, notice the freed ones, and see the written pages in macOS's own count."""
    path = work / (name + ".holds")
    launch(work, name, (), {"DXMT_LAB_MEMORY": path}, "account12")
    h = holds.Holds(path)
    full = max(h.kinds, key=lambda k: sum(v.size for v in k[1].values()))
    left = h.kinds[-1]
    see = lambda row, k: (row[1][k].count, round(row[1][k].size, 2), round(row[1][k].least, 2)) if k in row[1] else None
    texture, target = 1024 * 1024 * 4 / 3 / 2 ** 20, 1920 * 1080 * 8 / 2 ** 20
    wrong = [f"{k}: {got}, expected {want}" for k, got, want in (
        ("heap", see(full, "heap"), (1, 64, 64)), ("in_heap_buffer", see(full, "in_heap_buffer"), (2, 32, 32)),
        ("filled", full[1]["heap"].filled, 24), ("upload", see(full, "buffer_upload"), (1, 100, 100)), ("buffer", see(full, "buffer"), (1, 32, 32)),
        ("table", see(full, "descriptors"), (1, 2, 2)), ("arguments", full[1]["list_arguments"].least, 4),
        ("texture freed", see(left, "texture"), None), ("upload freed", see(left, "buffer_upload"), None),
        ("placed freed", see(left, "in_heap_buffer"), (1, 16, 16)), ("filled after", left[1]["heap"].filled, 16)) if got != want]
    for k, least in (("texture", texture), ("target", target)):
        n, size, asked = see(full, k)
        if n != 1 or abs(asked - least) > .06 or not asked <= size < asked * 1.6 + .1:
            wrong.append(f"{k}: {size} MiB for {asked}, expected at least {least:.2f}")
    # After the first GPU work, everything registered has real pages, used or not: 64 + 100 + 32 MiB, the target, the texture
    # and the table. A second later the freed upload buffer and texture are gone from macOS's count too.
    graphics, kept = [s.graphics for s in h.samples], 64 + 100 + 32 + target + texture + 2
    peak = graphics.index(max(graphics))
    for what, change, want in (("held", graphics[peak] - graphics[0], kept), ("given back", graphics[peak] - graphics[-1], 100 + texture)):
        if not want - 5 <= change <= want + 60:  # Metal adds some storage of its own.
            wrong.append(f"Metal memory {what}: {change:.0f} MiB, expected about {want:.0f}")
    steps = [b.time - a.time for a, b in zip(h.samples, h.samples[1:])]
    print(f"{len(h.samples)} samples, {1000 * statistics.median(steps):.0f} ms apart, longest {1000 * max(steps):.0f}. {len(h.kinds)} sums")
    holds.report(h)
    probe.require(not wrong, "\n".join(wrong))
    # Without the setting there is no file, no thread and no line about it.
    lines, *_ = launch(work, name + "-off", (), (), "account12")
    probe.require(not any("LABMEMORY" in s for s in lines), "The account ran without its setting.")
    print("PASS account")


def leftovers(path, count, rounds):
    """The fixture rests for 2.3 s at the start of each phase and then works for the next one. Only the second line of a phase is surely at rest."""
    h = holds.Holds(path)
    by, seen = {s.time: s for s in h.samples}, defaultdict(list)
    for t, row in h.kinds:
        if "buffer_readback" in row:
            seen[row["buffer_readback"].count].append(by[t])
    probe.require(sorted(seen) == list(range(1, 2 + 3 * rounds)) and all(len(v) > 1 for v in seen.values()), "Missing phases")
    rest = {n: v[1] for n, v in seen.items()}
    print(f"    at the start {rest[1].bridge:.1f} MiB from malloc")
    for i in range(rounds):
        a, live, gone, ended = (rest[1 + 3 * i + j] for j in range(4))
        each = lambda x, y, k: (getattr(x, k) - getattr(y, k)) * 1024 / count
        print(f"    round {i + 1}, KiB for each: alive {each(live, a, 'bridge'):5.1f}, left after the release {each(gone, a, 'bridge'):5.1f}, "
              f"after the thread ended {each(ended, a, 'bridge'):5.1f}. Whole process: alive {each(live, a, 'footprint'):6.1f}, left {each(ended, a, 'footprint'):6.1f}")


def left(work, name, compiler, count, rounds, sizes, modes):
    """Every round makes new pipelines, releases them and ends the thread. What stays in every round is a leak, what stays only at first is not."""
    drive, env = work / "Prefix/drive_c", json.loads((work / "env.json").read_text())
    folder, identity = drive / "Compiler", (work / "Prefix").stat()
    if not folder.exists():
        folder.mkdir()
        for file in ("dxc.exe", "dxcompiler.dll", "dxil.dll"):
            shutil.copyfile(compiler / file, folder / file)
    shutil.copyfile(HERE / "leftover.hlsl", folder / "leftover.hlsl")
    subprocess.run([shutil.which("x86_64-w64-mingw32-clang++"), "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-static", HERE / "leftover12.cpp",
                    "-ld3d12", "-ldxguid", "-o", drive / "leftover12.exe"], check=True, timeout=120)
    serial = 0
    for size in sizes:
        try:
            for stage in ("vs", "ps"):
                probe.command([env["WINELOADER"], r"C:\Compiler\dxc.exe", "-T", stage + "_6_0", "-E", stage, "-O3", "-D", f"WORK={size}", "-Qstrip_rootsignature",
                               "leftover.hlsl", "-Fo", rf"C:\leftover-{stage}.dxil"], folder,
                              dict(env, WINEDLLOVERRIDES=env["WINEDLLOVERRIDES"] + ";dxcompiler,dxil=n"), work / f"{name}-dxc.log", 45)
        finally:
            probe.stop_server(work, identity, env)
        code = [(drive / f"leftover-{s}.dxil").stat().st_size / 1024 for s in ("vs", "ps")]
        print(f"\n{count} objects a round, vertex shader {code[0]:.0f} KiB, pixel shader {code[1]:.0f} KiB of DXIL")
        for mode in modes:  # Three ways to get shaders, and textures instead of pipelines.
            path = work / f"{name}-{size}-{mode}.holds"
            extra = dict(DXMT_LAB_MEMORY=path, DXMT_LAB_BUFFER_GROUPS=1, DXMT_LAB_STALLS=work / f"{name}-{size}-{mode}.bin", DXMT_LAB_HITCHES="all",
                         DXMT_LAB_PASSES=work / f"{name}-{size}-{mode}.passes")
            if mode in ("verify", "reuse"):
                extra.update(DXMT_LAB_STAGE_STORE=mode, DXMT_LAB_STAGE_STORE_PATH=work / f"{name}-Stages")
                (work / f"{name}-Stages").mkdir(mode=0o700, exist_ok=True)
            launch(work, f"{name}-{size}-{mode}", (0, rounds, 0, count) if mode == "textures" else (count, rounds, serial if mode != "off" else serial + count * rounds), extra, "leftover12")
            print("  textures" if mode == "textures" else f"  pipelines, stored shaders {mode}")
            leftovers(path, count, rounds)
        serial += count * rounds * 2


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("setup", "check", "cost", "left"))
    parser.add_argument("work", type=Path)
    parser.add_argument("--engine", type=Path, help="setup: clean grid Wine engine")
    parser.add_argument("--build", type=Path, help="setup: output folder of iterate.py build or build.py")
    parser.add_argument("--name", default="cost")
    parser.add_argument("--case", action="append", default=[], help="cost: KiB,items for each thread,threads,rounds[,before the first write: 1 madvise, 2 mlock and munlock, or the bytes between two reads]")
    parser.add_argument("--dxc", type=Path, help="left: folder with dxc.exe, dxcompiler.dll and dxil.dll")
    parser.add_argument("--count", type=int, default=60, help="left: pipelines or textures for each round")
    parser.add_argument("--rounds", type=int, default=2, choices=range(1, 6), help="left: 5 take about a minute for each mode")
    parser.add_argument("--modes", default="off,verify,reuse", help="left: off, verify, reuse for the shader store of patch 59, or textures")
    parser.add_argument("--sizes", default="4,16", help="left: how much code the shaders hold")
    a = parser.parse_args()
    os.umask(0o077)
    work = Path(os.path.abspath(a.work))
    if a.action == "setup":
        setup(work, a.engine.resolve(strict=True), a.build.resolve(strict=True))
    elif a.action == "check":
        check(work, a.name)
    elif a.action == "left":
        left(work, a.name, a.dxc and a.dxc.resolve(strict=True), a.count, a.rounds, [int(x) for x in a.sizes.split(",")], a.modes.split(","))
    else:
        cost(work, a.name, [tuple(map(int, c.split(","))) for c in a.case or ("32768,4,1,4", "1024,64,1,4", "64,512,1,4", "32768,1,8,4")])


if __name__ == "__main__":
    main()
