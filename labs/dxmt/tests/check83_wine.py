#!/usr/bin/env python3
"""Compare the recorder's fates of pixels with a CPU model of the same scene, through DX12 in a new private Wine prefix.

setup  clones a clean engine, installs one source-built driver and compiles the fixture. The shaders need a native DXC.
check  the same images with and without the counts, also together with patches 75, 77 and 79, and exact counts
       in one frame of 101. It presents to a window that is never shown.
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
sys.path.insert(0, str(HERE.parent))
import passes
import run as probe

FRAMES, EVERY, PAINTED = 210, 101, 20000
SHADERS = ("own", "plain")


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
    subprocess.run([compiler, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-static", HERE / "fate12.cpp", "-ld3d12", "-ldxgi",
                    "-ldxguid", "-o", drive / "fate12.exe"], check=True, timeout=120)
    for entry in ("vs", *SHADERS):
        subprocess.run([dxc, "-T", ("vs" if entry == "vs" else "ps") + "_6_0", "-E", entry, "-O3", HERE / "fate12.hlsl", "-Fo", drive / f"fate12-{entry}.bin"],
                       check=True, timeout=60)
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


def names(work):
    return [hashlib.sha1((work / f"Prefix/drive_c/fate12-{s}.bin").read_bytes()).hexdigest()[:8] for s in SHADERS]


def launch(work, name, mode="plain", **settings):
    env, log, identity = json.loads((work / "env.json").read_text()), work / (name + ".log"), (work / "Prefix").stat()
    path = work / (name + ".bin")
    probe.check_prefix(work, identity, env)
    probe.require(not log.exists(), "Choose a new run name.")
    env.update(DXMT_LAB_HITCHES="all", DXMT_LAB_PASSES=str(path), DXMT_LAB_PASSES_RULE="7,1000000,256,0", DXMT_LAB_PASSES_PIXELS="1")
    env.update({"DXMT_LAB_" + k: v for k, v in settings.items()})
    try:
        probe.command([env["WINELOADER"], r"C:\fate12.exe", str(FRAMES), mode],
                      work / "Prefix/drive_c", env, log, 110)
    finally:
        probe.stop_server(work, identity, env)
    text = log.read_text(errors="replace")
    probe.require(re.search(r"(?m)^FATE12 end\r?$", text), f"Incomplete run. See {log}")
    images = re.findall(r"(?m)^FATE12 image (\d+) (\w+) (\d+)", text)
    probe.require(len(images) == FRAMES and all(int(n) > PAINTED for *_, n in images), f"Missing images in {log}")
    fates = {(int(n), int(kind)): tuple(map(int, rest.split())) for n, kind, rest in re.findall(r"(?m)^FATE12 fate (\d+) (\d) ([\d ]+)", text)}
    made = [tuple(map(int, m)) for m in re.findall(r"LABFATES pipelines=(\d+) early=(\d+) refused=(\d+) ms=(\d+)", text)]
    reads = max((int(n) for n in re.findall(r"LABDEPTH passes \d+ read (\d+)", text)), default=0)
    probe.require(bool(reads) == (settings.get("DEPTH_FIRST") == "1"), f"{reads} passes read the depth buffer in {log}")
    return images, fates, made, passes.read(path)


def compare(work, name, first, settings, ordered=True, mode="plain", made_want=(3, 1, 1), second=None):
    """ordered: no other patch tests alpha before the scene. second: the fates in frames that use the second version of patch 82."""
    images, want, made, capture = launch(work, name, mode, **settings, DEPTH_COUNT=",".join(names(work)))
    probe.require(images == first, f"{name}: the counts changed an image")
    # One of the three pipelines writes depth, so its shader cannot ask for an early test.
    probe.require(made and made[-1][:3] == made_want, f"{name}: unexpected versions {made}")
    tested = [f for f in capture.frames if f.head.flags & passes.TESTED]
    probe.require([f.head.ticket for f in tested] == [1, 1 + EVERY, 1 + 2 * EVERY], f"{name}: tested {[f.head.ticket for f in tested]}")
    probe.require({bool(f.head.flags & passes.SECOND) for f in tested} == ({False, True} if second else {False}), f"{name}: the tested frames do not cover both versions")
    checked = 0
    for f in tested:
        expected, found = second if f.head.flags & passes.SECOND else want, {}
        for p, x in zip(f.psos(), f.fates()):
            for kind, shader in enumerate(names(work)):
                if x and f"{p[2]:08x}" == shader:
                    probe.require(kind not in found and x.early == bool(kind), f"{name}: unexpected entry {p} {x}")
                    found[kind] = x
        probe.require(sorted(found) == [0, 1], f"{name}: frame {f.head.ticket} has counts for {sorted(found)}")
        for kind, x in found.items():
            model, real = expected[f.head.ticket, kind], (x.entered, x.scene, x.alpha, x.other, x.hidden, x.landed)
            if not ordered:
                model, real = [(v[0], sum(v[1:4]), *v[4:]) for v in (model, real)]
            probe.require(real == model, f"{name}: frame {f.head.ticket}, {SHADERS[kind]}: recorded {real}, expected {model}")
            checked += x.entered
    # The pipeline that writes depth keeps its usual version. The reader has to say that its pixels are missing.
    probe.require([f"{k:08x}" for k in passes.unseen(tested)] == names(work)[1:], f"{name}: the reader names {passes.unseen(tested)} as incomplete")
    return checked, made[-1][3], want


def check(work, name):
    first, _, none, capture = launch(work, name + "-off")
    probe.require(not none and all(f.fates() is None for f in capture.frames), "Off is not the default.")
    again, _, none, _ = launch(work, name + "-again", DEPTH_COUNT="0")
    probe.require(again == first and not none, "The fixture does not repeat itself.")
    total, slow, _ = compare(work, name + "-on", first, {})
    zero = compare(work, name + "-zero", first, dict(ZERO_ALPHA="1"), mode="faded")
    # The recorder keeps the fates of the second version of patch 82 apart, which has patch 75 here. Three pipelines, two of them twice.
    turns = compare(work, name + "-turns", first, dict(SHADER_ABBA="zero-alpha"), made_want=(5, 2, 1), second=zero[2])
    every = compare(work, name + "-all", first, dict(ZERO_ALPHA="1", EARLY_DISCARD="1", NARROW_OUTPUTS="1"), False, "faded")
    # Patch 78 reads the depth buffer only in passes that do not write it.
    apart = launch(work, name + "-apart", "apart")[0]
    front = dict(DEPTH_FIRST="1", DEPTH_FIRST_SHADERS=names(work)[0])
    ahead = compare(work, name + "-front", apart, front, mode="front", made_want=(4, 1, 1))
    faded = compare(work, name + "-front-zero", apart, dict(front, ZERO_ALPHA="1"), mode="front faded", made_want=(4, 1, 1))
    both = compare(work, name + "-front-turns", apart, dict(front, SHADER_ABBA="zero-alpha"), mode="front", made_want=(7, 2, 1), second=faded[2])
    total += sum(x[0] for x in (zero, turns, every, ahead, faded, both))
    print(f"PASS {total} counted pixels met the fate that the model expects. {8 * FRAMES} images are the same with and without the counts. "
          f"Two more pipelines took {slow} ms")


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
