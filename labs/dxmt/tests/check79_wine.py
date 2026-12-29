#!/usr/bin/env python3
"""Compare DX12 pipelines with and without vertex outputs in selections, in a new private Wine prefix. Offscreen.

setup  clones a clean engine, installs one source-built driver and compiles the fixture and its DXIL programs.
check  every kind of varying, converted from DXBC and from DXIL: the same bits with the option off, on, taken from the shader
       store and off again. The stored stages prove which pipelines used it.
"""
import argparse
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import signal
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import run as probe

OPTION = "DXMT_LAB_NARROW_OUTPUTS"
SELECTION = re.compile(rb"user\([A-Za-z0-9_]+_x?y?z?w?\)")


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


def programs(drive, env):
    """Compile the fixture's HLSL to DXIL too. The game's shaders are DXIL."""
    folder = drive / "Compiler"
    text = (HERE / "outputs12.cpp").read_text()
    parts = re.findall(r'R"HLSL\((.*?)\)HLSL"', text, re.S)
    entries = sorted({n for n in re.findall(r'"((?:vs|ps|gs)(?:_[a-z_]+)?)"', text)})
    probe.require(len(parts) == 2 and len(entries) > 12, "Unexpected fixture source.")
    (folder / "outputs.hlsl").write_text("".join(parts))
    opts = dict(env, WINEDLLOVERRIDES=env["WINEDLLOVERRIDES"] + ";dxcompiler,dxil=n")
    with (folder / "outputs.dxil.h").open("x") as header:
        header.write("#pragma once\n")
        for name in entries:
            probe.command([env["WINELOADER"], r"C:\Compiler\dxc.exe", "-T", name[:2] + "_6_2", "-E", name, "-O3", "outputs.hlsl", "-Fo",
                           name + ".dxil"], folder, opts, folder / "dxc.log", 45)
            data = (folder / (name + ".dxil")).read_bytes()
            probe.require(data.startswith(b"DXBC") and b"DXIL" in data and len(data) < 300000, f"Incomplete program {name}")
            header.write(f"alignas(16) static const unsigned char d_{name}[]={{{','.join(map(str, data))}}};\n")
        header.write("static const struct { const char *name; const unsigned char *data; size_t size; } dxil_programs[]={\n")
        header.writelines(f'{{"{n}",d_{n},sizeof(d_{n})}},\n' for n in entries)
        header.write("};\n")


def setup(work, engine, build, dxc):
    probe.require(work.parent.is_dir() and not work.exists(), "Choose a new folder.")
    files = {name + ".dll": build / "obj/src" / name / (name + ".dll") for name in probe.DLLS}
    files["winemetal.so"] = build / "winemetal.so"
    hashes = {name: probe.digest(path) for name, path in files.items()}
    data = dxc.read_bytes()
    probe.require(probe.digest(dxc) == probe.DXC, "Use the pinned DXC archive.")
    work.mkdir(mode=0o700)
    host, env = probe.profile(work, pwd.getpwuid(os.getuid()).pw_name)
    probe.clone(engine, work, host, files, hashes, True)
    compiler = shutil.which("x86_64-w64-mingw32-clang++")
    probe.require(compiler, "Add llvm-mingw's bin directory to PATH.")
    drive, identity = work / "Prefix/drive_c", (work / "Prefix").stat()
    try:
        probe.stage_dxc(data, drive)
        programs(drive, env)
        probe.command([env["WINELOADER"], "reg.exe", "add", r"HKCU\Software\Wine\WineDbg", "/v", "ShowCrashDialog", "/t",
                       "REG_DWORD", "/d", "0", "/f"], drive, env, work / "setup.log", 120)
        for name in hashes:
            if name.endswith(".dll"):
                probe.require(probe.digest(drive / "windows/system32" / name) == hashes[name], "Wrong prefix DLL " + name)
    finally:
        end(work, identity, env)
    subprocess.run([compiler, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-static", "-I", drive / "Compiler", HERE / "outputs12.cpp",
                    "-ld3d12", "-ldxgi", "-ld3dcompiler_47", "-ldxguid", "-o", drive / "outputs12.exe"], check=True, timeout=120)
    (work / "env.json").write_text(json.dumps(env))
    print("Ready", work)


def trial(work, name, value, store, extra=()):
    env, log, identity = dict(json.loads((work / "env.json").read_text()), **dict(extra)), work / (name + ".log"), (work / "Prefix").stat()
    probe.check_prefix(work, identity, env)
    probe.require(not log.exists(), "Choose a new run name.")
    env.pop(OPTION, None)
    env.update(DXMT_LAB_STAGE_STORE="reuse", DXMT_LAB_STAGE_STORE_PATH=str(store))
    if value:
        env[OPTION] = value
    try:
        probe.command([env["WINELOADER"], r"C:\outputs12.exe"], work / "Prefix/drive_c", env, log, 110)
    finally:
        end(work, identity, env)
    lines = log.read_text(errors="replace").splitlines()
    probe.require("OUTPUTS12 end" in lines, "Incomplete run. See " + str(log))
    # Every refused pipeline writes a line, the others at 1, 2, 4, 8 and so on. Geometry pipelines are not counted.
    counts = [tuple(map(int, s.split()[-2:])) for s in lines if "LABOUTPUTS " in s]
    probe.require(bool(counts) == (value == "1") and (not counts or max(counts)[0] >= 32), "Unexpected count of pipelines. See " + str(log))
    return [s.split()[1:] for s in lines if s.startswith("OUTPUT12 ")], max((bad for _, bad in counts), default=0)


def stages(store):
    """The stored stages: file name to whether it offers or takes a selection of an output's numbers."""
    found = {}
    for path in store.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            if data.startswith(b"DXSTAGE"):
                found[path.name] = bool(SELECTION.search(data))
    return found


def check(work, name, extra=(), refused=None):
    store = work / (name + "-stages")
    store.mkdir(mode=0o700)
    seen, rows = {}, {}
    for arm, value in (("off", None), ("odd", "yes"), ("on", "1"), ("stored", "1"), ("back", None)):
        rows[arm], misfits = trial(work, f"{name}-{arm}", value, store, extra)
        seen[arm] = stages(store)
        probe.require(misfits == 0 if value != "1" or refused is None else misfits == refused, f"{arm}: {misfits} pipelines went back")
    plain = rows["off"]
    probe.require(len(plain) == 39 and all(int(r[2]) > 5000 for r in plain), "A case is missing or empty.")
    for arm, other in rows.items():
        wrong = [a[0] for a, b in zip(plain, other) if a != b]
        probe.require(not wrong and len(other) == len(plain), f"{arm} differs from off in {', '.join(wrong)}")
    whole, new = seen["off"], {k: v for k, v in seen["on"].items() if k not in seen["off"]}
    probe.require(seen["odd"] == whole and len(whole) > 20 and not any(whole.values()), "Off is not the default.")
    # Four vertex shaders from each compiler, and twelve pixel shaders that read a part. Where a compiler takes numbers of two inputs
    # in one step, both inputs stay whole.
    chosen = sum(new.values())
    probe.require(chosen == 28, f"{chosen} stages use selections, expected 28")
    probe.require(seen["on"] == seen["stored"] == seen["back"], "A later run stored other stages.")
    print(f"PASS {len(plain)} pipelines give the same bits with the option off, on, from the store and off again. "
          f"{chosen} of {len(new)} new stages used selections")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("setup", "check"))
    parser.add_argument("work", type=Path)
    parser.add_argument("--engine", type=Path)
    parser.add_argument("--build", type=Path)
    parser.add_argument("--dxc", type=Path)
    parser.add_argument("--name", default="check")
    parser.add_argument("--env", action="append", default=[], metavar="NAME=VALUE", help="also set this in every run")
    args = parser.parse_args()
    os.umask(0o077)
    if args.action == "setup":
        probe.require(args.engine and args.build and args.dxc, "Setup needs --engine, --build and --dxc.")
        setup(args.work.resolve(), args.engine.resolve(), args.build.resolve(), args.dxc.resolve())
    else:
        probe.require(re.fullmatch(r"[a-z0-9-]+", args.name), "Use small letters, digits and dashes for the name.")
        check(args.work.resolve(), args.name, [tuple(x.split("=", 1)) for x in args.env])


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit("Stopped"))  # so that end() still runs
    main()
