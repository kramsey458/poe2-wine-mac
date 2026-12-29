#!/usr/bin/env python3
"""Compare blended DX12 passes with and without small tiles, in a new private Wine prefix. Offscreen.

setup  clones a clean engine, installs one source-built driver and compiles the fixture.
check  both sides of every condition: the same pixels, depth and query, and small tiles only where expected.
packed the same with compressed color targets (patch 56), alone and together with small tiles on the same targets.
layouts the rules of patches 72 and 73: no small tiles on compressible targets, and with a depth target only when asked for.
bench  GPU time of heavy passes from the renderer's own log, in whole alternating processes.
turns  presents a restless scene to a window that is never shown. The driver, its recorder and fight.py must agree
       on the tiles of every frame, and a dry run must find no difference and no cost of switching.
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
import fight
import passes
import run as probe

OPTION = "DXMT_LAB_EFFECT_TILES"
RULE = "DXMT_LAB_TILE_LAYOUTS"  # The other actions test the choice of passes, so they switch this rule off.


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
                    "-ldxgi", "-ld3dcompiler_47", "-ldxguid", "-o", drive / "effects12.exe"], check=True, timeout=120)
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


def launch(work, name, value, args, extra=()):
    env, log, identity = dict(json.loads((work / "env.json").read_text()), **{k: v.replace("{name}", name) for k, v in extra}), work / (name + ".log"), (work / "Prefix").stat()
    probe.check_prefix(work, identity, env)
    probe.require(not log.exists(), "Choose a new run name.")
    if value:
        env[OPTION] = value
    env.setdefault(RULE, "off")
    try:
        probe.command([env["WINELOADER"], r"C:\effects12.exe", *map(str, args)], work / "Prefix/drive_c", env, log, 110)
    finally:
        probe.stop_server(work, identity, env)
    lines = log.read_text(errors="replace").splitlines()
    probe.require("EFFECTS12 end" in lines, "Incomplete run. See " + str(log))
    return lines


def trial(work, name, value, repeats=0, extra=()):
    lines = launch(work, name, value, [repeats], extra)
    # name, expects small tiles, repeats, hash, words that differ from the first, samples of the query, raw words lost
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
    probe.require(not any(int(r[6]) for r in on), "Raw words outside the sprites changed.")
    probe.require(len(on) == len(first) == 16 and count == [want], f"Small tiles in {count} passes, expected {want}")
    print(f"PASS {len(on)} kinds of pass give the same pixels, depth and query. {want} of them used small tiles, as expected")


def packed(work, name, extra=()):
    """Both options meet on the same targets. The renderer's own counts must prove that they did."""
    rows, census = {}, {}
    for tiles, compress in ((None, None), ("1", None), (None, "1"), ("1", "1")):
        arm = f"{name}-{tiles or 0}{compress or 0}"
        extras = [*extra, ("DXMT_LAB_COLOR_LOG", "1")] + [("DXMT_LAB_PACKED_COLOR", "1")] * bool(compress)
        rows[tiles, compress], count, _ = trial(work, arm, tiles, extra=extras)
        want = sum(int(r[1]) for r in rows[tiles, compress])
        probe.require(count == ([want] if tiles else []), f"{arm}: small tiles in {count} passes, expected {want}")
        text = (work / (arm + ".log")).read_text(errors="replace")
        found = [list(map(int, v)) for v in re.findall(r"LABCOLOR 0 native (\d+) \d+ .* other (\d+) \d+ copies (\d+) exact (\d+)", text)]
        probe.require(len(found) == 1, f"{arm}: no count of the targets")
        census[tiles, compress] = found[0]
        for r in rows[tiles, compress]:
            probe.require(int(r[6]) == 0, f"{arm}: {r[0]} lost {r[6]} raw words outside the sprites")
    plain = rows[None, None]
    for arm, other in rows.items():
        for a, b in zip(plain, other):
            probe.require(a == b, f"{a[0]} differs with tiles, compression = {arm}: {a} and {b}")
    whole = sum(census[None, None][:2])
    for (tiles, compress), (native, other, copies, exact) in census.items():
        # Targets with four samples or two layers keep the plain layout, and only the raw cases need exact words.
        probe.require(native + other == whole and (native > 3 * other > 0 and copies > exact > 0 if compress else (native, copies, exact) == (0, 0, 0)),
                      f"Unexpected targets with tiles, compression = {tiles, compress}: {native} compressible, {other} not, {copies} copies, {exact} exact")
    print(f"PASS {len(plain)} kinds of pass give the same bits with small tiles, compressed targets, both and neither. "
          f"{census['1', '1'][0]} of {whole} attached targets were compressible, {census['1', '1'][3]} copies needed exact words")


def layouts(work, name, extra=()):
    plain, seen = None, {}
    for rule in ("strict", "tested", "off"):
        for compress in (False, True):
            arm = f"{name}-{rule}{int(compress)}"
            rows, count, _ = trial(work, arm, "1", extra=[*extra, (RULE, rule)] + [("DXMT_LAB_PACKED_COLOR", "1")] * compress)
            plain = plain or rows
            probe.require(rows == plain, f"{arm}: the pixels, depth or query differ")
            text = (work / (arm + ".log")).read_text(errors="replace")
            chosen = [r[0] for r in rows if int(r[1])]
            # Every chosen pass stores its depth target, and one of them writes it. Compressed targets exclude all of them.
            allowed = {"strict": [], "tested": [] if compress else [n for n in chosen if n != "depth-write"], "off": chosen}[rule]
            larger = sum(map(int, re.findall(r"LABLARGER (\d+)", text)))
            probe.require("depth-write" in chosen and count == [len(allowed)] and larger == len(chosen) - len(allowed),
                          f"{arm}: small tiles in {count} passes and refused in {larger}, expected {len(allowed)} and {len(chosen) - len(allowed)}")
            seen[arm] = len(allowed)
    print(f"PASS small tiles in {list(seen.values())} of {len(chosen)} passes under strict, tested and off, each without and with compressed targets. "
          "All pixels, depth and queries are the same")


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


def turns(work, name, frames, extra=()):
    """Every frame is recorded in detail, so each one can be checked against the rule."""
    result = {}
    for value in ("off", "1", "abba", "dry"):
        path = work / f"{name}-{value}.bin"
        lines = launch(work, f"{name}-{value}", None if value == "off" else value, [0, frames],
                       [*extra, ("DXMT_LAB_HITCHES", "all"), ("DXMT_LAB_PASSES", str(path)), ("DXMT_LAB_PASSES_RULE", "1,1000000,1024,0")])
        capture = passes.read(path)
        seen = [f for f in capture.frames if f.kept and passes.complete(f.head) and f.head.renders]
        # The recorder never waits. It skips the details of a few frames when its writer falls behind.
        probe.require(len(seen) >= frames * 49 // 50, f"{value}: only {len(seen)} complete frames of {frames}")
        wrong = passed = 0
        for f in seen:
            crowd = [r for r in f.rows() if r.kind == 0 and r.blended and r.formats[8]]
            probe.require(len(crowd) == 2, f"{value}: {len(crowd)} blended passes in frame {f.head.ticket}")
            want = value == "1" or value == "abba" and fight.turn(f.head.ticket - 1)
            first, second = (bool(fight.tiled(r)) for r in crowd)
            wrong += first != want or second
            passed += first
        probe.require(not wrong, f"{value}: {wrong} of {len(seen)} frames have the wrong tiles")
        busy = [f.head.busy / 1e6 for f in seen[48:]]
        pace = next(float(s.split()[2]) for s in lines if s.startswith("TURNS12 "))
        print(f"{value:5} {len(seen)} frames, {passed} with small tiles, all as expected. GPU median {statistics.median(busy):.3f} ms, {pace:.3f} ms a frame")
        if value in ("abba", "dry"):
            result[value] = r = fight.alternate(capture, f"t{2 * fight.PAIR + 1}:", value == "dry")
            fight.show_alternate(r, lambda s: print("   ", s))
    mean = next(x for x in result["dry"]["rows"] if x["name"] == "mean")
    probe.require(mean["low"] <= 0 <= mean["high"], "A dry run must not find a difference.")
    for value, r in result.items():
        probe.require(r["switching"] and r["switching"]["frame"]["low"] <= 0, f"{value}: switching costs time")
    print("PASS the driver, the recorder and fight.py agree on every recorded frame. A dry run shows no difference and no cost of switching")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("setup", "check", "packed", "layouts", "bench", "turns"))
    parser.add_argument("work", type=Path)
    parser.add_argument("--engine", type=Path, help="setup: clean grid Wine engine")
    parser.add_argument("--build", type=Path, help="setup: output folder of iterate.py build or build.py")
    parser.add_argument("--name", default="run")
    parser.add_argument("--cycles", type=int, default=2)
    parser.add_argument("--repeats", type=int, default=32)
    parser.add_argument("--frames", type=int, default=3000, help="turns: presents of each launch")
    parser.add_argument("--set", type=lambda s: s.split("=", 1), action="append", default=[], metavar="NAME=VALUE",
                        help="also set this renderer option, repeat for more. {name} becomes the name of each launch")
    a = parser.parse_args()
    os.umask(0o077)
    work = Path(os.path.abspath(a.work))
    if a.action == "setup":
        setup(work, a.engine.resolve(strict=True), a.build.resolve(strict=True))
    elif a.action == "check":
        check(work, a.name, a.set)
    elif a.action == "packed":
        packed(work, a.name, a.set)
    elif a.action == "layouts":
        layouts(work, a.name, a.set)
    elif a.action == "turns":
        turns(work, a.name, a.frames, a.set)
    else:
        bench(work, a.name, a.cycles, a.repeats, a.set)


if __name__ == "__main__":
    main()
