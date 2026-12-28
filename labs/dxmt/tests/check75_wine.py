#!/usr/bin/env python3
"""Compare blended DX12 draws with and without patch 75, in a new private Wine prefix. Offscreen.

setup  clones a clean engine, installs one source-built driver and compiles the fixture. The shaders need a native DXC.
check  the option may change no color, depth or stencil. An occlusion query shows which pipelines it applied to.
"""
import argparse
import json
import os
from pathlib import Path
import pwd
import shutil
import signal
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import run as probe

OPTION = "DXMT_LAB_ZERO_ALPHA"


def helpers(work):
    """Processes that still use this folder's Wine. Their command lines do not name it."""
    found = subprocess.run(["/usr/sbin/lsof", "-t", "--", work / "Wine/lib/wine/x86_64-unix/ntdll.so"], stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, text=True, timeout=20).stdout
    return [int(pid) for pid in found.split()]


def end(work, identity, env):
    """Stop the server of this prefix and leave none of its helpers behind, also after a failure or a signal."""
    try:
        if sys.exc_info()[0]:
            probe.check_prefix(work, identity, env)
            subprocess.run([env["WINESERVER"], "-k"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
        probe.stop_server(work, identity, env)
    finally:
        for sign in (None, None, signal.SIGTERM, signal.SIGKILL):
            left = helpers(work)
            if not left:
                break
            for pid in left if sign else ():
                try:
                    os.kill(pid, sign)
                except ProcessLookupError:
                    pass
            time.sleep(1)
        else:
            probe.require(not helpers(work), "Wine helpers of this folder are still running.")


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
    subprocess.run([compiler, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-static", HERE / "alpha12.cpp", "-ld3d12",
                    "-ldxgi", "-ldxguid", "-o", drive / "alpha12.exe"], check=True, timeout=120)
    for name, entry, flags in (("vs", "vs", ()), ("ps", "ps", ()), ("deep", "ps", ("-DDEEP=1",))):  # DXIL, the only format that the option looks at.
        subprocess.run([dxc, "-T", entry + "_6_0", "-E", entry, "-O3", *flags, HERE / "alpha.hlsl", "-Fo", drive / f"alpha-{name}.bin"], check=True, timeout=60)
    try:
        probe.command([env["WINELOADER"], "reg.exe", "add", r"HKCU\Software\Wine\WineDbg", "/v", "ShowCrashDialog", "/t",
                       "REG_DWORD", "/d", "0", "/f"], drive, env, work / "setup.log", 120)
    finally:
        end(work, identity, env)
    (work / "env.json").write_text(json.dumps(env))
    print("Ready", work)


def launch(work, name, value):
    env, log, identity = json.loads((work / "env.json").read_text()), work / (name + ".log"), (work / "Prefix").stat()
    probe.check_prefix(work, identity, env)
    probe.require(not log.exists(), "Choose a new run name.")
    env.pop(OPTION, None)
    if value:
        env[OPTION] = value
    try:
        probe.command([env["WINELOADER"], r"C:\alpha12.exe"], work / "Prefix/drive_c", env, log, 110)
    finally:
        end(work, identity, env)
    lines = log.read_text(errors="replace").splitlines()
    probe.require("ALPHA12 end" in lines, "Incomplete run. See " + str(log))
    # name, whether zero alpha has no effect, hash of the colors, hash of depth and stencil, samples, changed bytes
    return [s.split()[1:] for s in lines if s.startswith("ALPHA12 ") and s != "ALPHA12 end"], any("Occlusion queries miss" in s for s in lines)


def check(work, name):
    off, warned = launch(work, name + "-off", None)
    odd, still = launch(work, name + "-odd", "yes")
    on, told = launch(work, name + "-on", "1")
    probe.require(off == odd and not warned and not still, "Off is not the default.")
    probe.require(told, "No warning about occlusion queries.")
    probe.require(len(off) == len(on) == 11, "Missing cases")
    dropped = []
    for a, b in zip(off, on):
        probe.require(a[:4] == b[:4] and a[5] == b[5] and int(a[5]) > 10000, f"{a[0]} differs or is empty: {a} and {b}")
        before, after = int(a[4]), int(b[4])
        # Depth and stencil of the cases that write them prove that no pixel went missing there.
        probe.require(after < .95 * before if a[1] == "1" else after == before > 1000, f"{a[0]}: {before} samples, then {after}")
        dropped += [f"{a[0]} {100 * (before - after) / before:.0f} %"] if a[1] == "1" else []
    print(f"PASS {len(on)} kinds of draw give the same color, depth and stencil. Discarded only where nothing can change: {', '.join(dropped)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("setup", "check"))
    parser.add_argument("work", type=Path)
    parser.add_argument("--engine", type=Path)
    parser.add_argument("--build", type=Path)
    parser.add_argument("--dxc", type=Path)
    parser.add_argument("--name", default="alpha")
    a = parser.parse_args()
    if a.action == "setup":
        probe.require(a.engine and a.build and a.dxc, "setup needs --engine, --build and --dxc")
        setup(a.work.absolute(), a.engine.resolve(strict=True), a.build.resolve(strict=True), a.dxc.resolve(strict=True))
    else:
        check(a.work.resolve(strict=True), a.name)


if __name__ == "__main__":
    os.umask(0o077)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit("Stopped"))  # so that end() still runs
    main()
