#!/usr/bin/env python3
"""Draw quads without indices with and without patch 84, in a new private Wine prefix. The window is never shown.

setup  clones a clean engine, installs one source-built driver and compiles the fixture. The shaders need a native DXC.
check  every pass shows the same pixels with the option off, on, from the shader store and while it takes turns, also beside patch 79.
       The recording proves which draws used the shared indices, in which frames, and that a wrong order of corners would show.
"""
import argparse
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import signal
import statistics
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import passes
import run as probe
from check79_wine import end

REUSED = ("whole", "second", "shifted", "far", "half", "short", "most", "late", "instance", "wire", "equal", "again",
          "eight", "ten", "odd", "thin", "last", "both")
AS_GIVEN = ("high", "top", "five", "over", "one", "strip", "indirect", "turned", "fifth", "number", "buffer", "write", "round")
SPOILED = ("turned", "fifth", "number", "buffer")  # Their corners do not repeat, and with the shared indices it would show.
INDEXED = ("right", "wrong", *(c + "-again" for c in SPOILED))
CASES = (*REUSED, *AS_GIVEN, *INDEXED)
SHADERS = ("vs_trail", "vs_late", "vs_instance", "vs_turned", "vs_fifth", "vs_number", "vs_buffer", "vs_write", "vs_round", "ps_all")
REPEAT = ("vs_trail", "vs_late", "vs_instance")
BLOCK = 11


def turned_on(present):
    """The driver's own rule, QuadReuse::turn in patch 84. present counts from 0."""
    return bool((present // BLOCK + 1) & 2)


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
    subprocess.run([compiler, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-static", HERE / "quads12.cpp", "-ld3d12", "-ldxgi",
                    "-ldxguid", "-o", drive / "quads12.exe"], check=True, timeout=120)
    for entry in SHADERS:
        subprocess.run([dxc, "-T", entry[:2] + "_6_0", "-E", entry, "-O3", HERE / "quads12.hlsl", "-Fo", drive / f"quads12-{entry}.bin"], check=True, timeout=60)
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


class Run:
    def __init__(self, work, name, store, frames, given):
        env, log, identity = json.loads((work / "env.json").read_text()), work / (name + ".log"), (work / "Prefix").stat()
        probe.check_prefix(work, identity, env)
        self.path = work / (name + ".bin")
        probe.require(not log.exists() and not self.path.exists(), "Choose a new run name.")
        env.update(DXMT_LAB_STAGE_STORE="reuse", DXMT_LAB_STAGE_STORE_PATH=str(store), DXMT_LAB_HITCHES="all", DXMT_LAB_PASSES=str(self.path),
                   DXMT_LAB_PASSES_RULE="1,1000000,1024,0", **{"DXMT_LAB_" + k: v for k, v in given.items()})
        try:
            probe.command([env["WINELOADER"], r"C:\quads12.exe", str(frames)], work / "Prefix/drive_c", env, log, 90)
        finally:
            end(work, identity, env)
        text, self.name = log.read_text(errors="replace"), name
        probe.require(re.search(r"(?m)^QUADS12 end\r?$", text), f"Incomplete run. See {log}")
        rows = re.findall(r"(?m)^QUADS12 pass (\S+) (\d+) (\w+) painted (\d+) differ (\d+)", text)
        probe.require(tuple(n for n, *_ in rows) == CASES, f"Missing passes in {log}")
        self.widths = {int(w): n for n, w, *_ in rows}
        self.pixels = {n: (h, int(painted)) for n, _, h, painted, _ in rows}
        moved = [n for n, *_, differ in rows if differ != "0"]
        probe.require(not moved, f"{name}: the pixels change from frame to frame in {', '.join(moved)}")
        most = lambda pattern: max((tuple(map(int, x)) for x in re.findall("LABQUADS " + pattern, text)), default=None)
        self.pipelines, self.drawn = most(r"pipelines=(\d+) repeat=(\d+)"), most(r"draws=(\d+) vertices=(\d+)")
        lookups, hits = max((int(a), int(b)) for a, b in re.findall(r"LABSTORE reuse lookups=(\d+) hits=(\d+) ", text))
        self.missed = lookups - hits
        self.frames = passes.read(self.path).frames
        probe.require(frames - 2 <= len(self.frames) <= frames, f"{name}: {len(self.frames)} frames recorded")
        # {(turn of the frame, case): how its draws named their vertices}, and the ms of its vertices and the vertices that the program asked for
        self.named, self.times, self.asked = {}, {}, {}
        for f in self.frames:
            turn, rows, here = f.head.flags & (passes.QUADS_OFF | passes.QUADS_ON), f.rows(), {}
            for row, state, _, _, draws, _, vertices in f.psos():
                r = rows[row]
                if r.kind == 0 and r.height == 256 and r.width in self.widths and draws:
                    case = self.widths[r.width]
                    old, total = here.get(case, (0, 0))
                    here[case] = old | state & (passes.NUMBERED | passes.INDEXED | passes.QUADS), total + vertices
            probe.require(set(here) == set(CASES), f"{name}: frame {f.head.ticket} lacks a pass")
            for case, (kinds, vertices) in here.items():
                self.named.setdefault((turn, case), set()).add(kinds)
                self.asked.setdefault(case, set()).add(vertices)
            for r in rows:
                if r.kind == 0 and self.widths.get(r.width) == "most":
                    self.times.setdefault(turn, []).append((r.times[1] - r.times[0]) / 1e6)


def flags(store):
    """The stored stages by name: whether each says that its corners repeat. The rest of the file is the code."""
    out = {}
    for path in store.rglob("*"):
        if path.is_file() and not path.name.startswith("."):
            data = path.read_bytes()
            if data.startswith(b"DXSTAGE1"):
                out[path.name] = int.from_bytes(data[284:288], "little"), data[288:]
    return out


def check(work, name):
    plain = None
    for beside in ({}, dict(NARROW_OUTPUTS="1")):
        store = work / f"{name}{'-79' if beside else ''}-stages"
        store.mkdir(mode=0o700)

        def run(step, frames, **given):
            r = Run(work, f"{name}{'-79' if beside else ''}-{step}", store, frames, {**beside, **given})
            wrong = [c for c in CASES if plain and r.pixels[c] != plain.pixels[c]]
            probe.require(not wrong, f"{r.name} differs from off in {', '.join(wrong)}")
            return r

        def expect(r, turn, reused):
            want = {c: passes.QUADS if reused else passes.NUMBERED for c in REUSED} | {c: passes.NUMBERED for c in AS_GIVEN} | {c: passes.INDEXED for c in INDEXED}
            want["indirect"] = 0  # The commands are in GPU memory.
            want["both"] = passes.QUADS | passes.NUMBERED if reused else passes.NUMBERED  # A list between two strips.
            wrong = {c: r.named.get((turn, c)) for c in CASES if r.named.get((turn, c)) != {want[c]}}
            probe.require(not wrong, f"{r.name}, turn {turn}: {wrong}")

        off = run("off", 4)
        plain = plain or off
        pixels = off.pixels
        # The program's own indices give the same picture as no indices, and a turned triangle does not.
        probe.require(all(n > 300 for c, (_, n) in pixels.items() if c not in ("one", "short", "eight", "ten", "five")), f"A pass is nearly empty: {pixels}")
        probe.require(pixels["whole"] == pixels["right"] != pixels["wrong"] and all(pixels[c] != pixels[c + "-again"] for c in SPOILED),
                      "The fixture cannot tell a wrong order of corners.")
        expect(off, 0, False)
        stages = flags(store)
        probe.require(off.pipelines is None and off.drawn is None and not any(x for x, _ in stages.values()), "Off is not the default.")
        odd = run("odd", 4, QUAD_REUSE="yes")
        expect(odd, 0, False)
        probe.require(not odd.missed and odd.pipelines is None and flags(store) == stages, "An unknown value is not off.")

        on = run("on", 4, QUAD_REUSE="1")
        expect(on, 0, True)
        now = flags(store)
        new = {k: v for k, v in now.items() if k not in stages}
        probe.require(len(new) == len(SHADERS) - 1 == on.missed and sum(x for x, _ in new.values()) == len(REPEAT), f"{len(new)} new stages, {on.missed} converted")
        probe.require(sorted(c for _, c in new.values()) == sorted(c for _, c in stages.values() if c in {x for _, x in new.values()}), "The option changes code.")
        stored = run("stored", 4, QUAD_REUSE="1")
        expect(stored, 0, True)
        probe.require(not stored.missed and stored.drawn == on.drawn and flags(store) == now, "The store does not keep the answer.")

        turns = run("turns", 5 * BLOCK, QUAD_REUSE="abba")
        probe.require(not turns.missed, "Taking turns needs other stages.")
        expect(turns, passes.QUADS_OFF, False)
        expect(turns, passes.QUADS_ON, True)
        for f in turns.frames:
            want = passes.QUADS_ON if turned_on(f.head.ticket - 1) else passes.QUADS_OFF
            probe.require(f.head.flags & (passes.QUADS_OFF | passes.QUADS_ON) == want, f"Frame {f.head.ticket} has the wrong turn.")
        probe.require(all(r.asked == off.asked for r in (odd, on, stored, turns)), "The recorded counts of vertices differ.")
        a, b = (statistics.median(turns.times[t]) for t in (passes.QUADS_OFF, passes.QUADS_ON))
        print(f"PASS {len(CASES)} passes show the same pixels{' beside patch 79' if beside else ''}: off, unknown value, on, from the store and in turns. "
              f"{len(REUSED)} reuse corners, {len(CASES) - len(REUSED)} stay. {sum(x for x, _ in new.values())} of {len(SHADERS) - 1} vertex shaders repeat. "
              f"Vertices of the largest pass {a:.3f} > {b:.3f} ms, {len(turns.frames)} frames (fixture)")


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
        probe.require(re.fullmatch(r"[a-z0-9-]+", a.name), "Use small letters, digits and dashes for the name.")
        check(work, a.name)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit("Stopped"))  # so that end() still runs
    main()
