#!/usr/bin/env python3
"""Review of patch 63 on the real DX12 driver, offscreen, no game. Private Wine prefix only.

setup  clones a clean engine into a new private prefix and compiles release12.cpp.
burst  several threads release what one thread created while another one draws. Compares its longest call.
views  textures, placed textures, descriptor heaps and indirect arguments made by loading threads, read through a table only.
"""
import argparse
import os
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check61_wine as lab


def one(work, name, on, program):
    logs = work / "Prefix/drive_c/logs"
    for f in logs.glob("*d3d12*"):  # made by the previous run in this private prefix
        f.unlink()
    lines, _ = lab.launch(work, name, [r"C:\release12.exe", *map(str, program)], "off", {"DXMT_LAB_RESIDENCY": "sets"} if on else {})
    said = [s for f in logs.glob("*d3d12*") for s in f.read_text(errors="replace").splitlines()]
    end = next((s for s in lines if s.startswith("RELEASE12 end ")), "")
    lab.probe.require(end, f"Incomplete run: {lines[-3:]}")
    lab.probe.require(not any("Device error" in s for s in said), "The GPU reported an error.")
    sets = [s[s.index("LABRESIDENCY"):] for s in said if "LABRESIDENCY" in s]
    lab.probe.require(bool(sets) == on and (not on or sets[0].endswith("sets=16")), f"Unexpected renderer log: {sets}")
    print(f"{'sets' if on else 'off':4} {end[14:]}" + "".join(f" | {s[13:]}" for s in sets[1:]), flush=True)
    return dict((k, float(v)) for k, v in re.findall(r"(\w+)=([\d.]+)", end)), [s[16:] for s in lines if s.startswith("RELEASE12 burst ")]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("setup", "burst", "views"))
    parser.add_argument("work", type=Path)
    parser.add_argument("--engine", type=Path, help="setup: clean grid Wine engine")
    parser.add_argument("--build", type=Path, help="setup: output folder of iterate.py build or build.py")
    parser.add_argument("--name", default="run")
    parser.add_argument("--threads", type=int, default=6)
    parser.add_argument("--count", type=int, default=1600, help="burst: resources in a round. views: items")
    parser.add_argument("--rounds", type=int, default=12)
    parser.add_argument("--share", action="store_true", help="burst: the thread that draws also releases some of them")
    parser.add_argument("--loaded", action="store_true", help="burst: a loading thread created them, not the one that draws")
    parser.add_argument("--mib", type=int, default=1, help="burst: size of every fourth resource, a written upload buffer")
    parser.add_argument("--order", default="0110", help="0 without and 1 with the option")
    a = parser.parse_args()
    os.umask(0o077)
    work = Path(os.path.abspath(a.work))
    if a.action == "setup":
        lab.setup(work, a.engine.resolve(strict=True), a.build.resolve(strict=True), ("release12",))
        return
    program = ("burst", a.threads, a.count, a.rounds, int(a.share), a.mib, int(a.loaded)) if a.action == "burst" else ("views", a.threads, a.count)
    for i, c in enumerate(a.order):
        end, rows = one(work, f"{a.name}-{i}{c}", c == "1", program)
        for s in sorted(rows, key=lambda s: -float(re.search(r"longest=([\d.]+)", s)[1]))[:3]:
            print("       " + s)
        if a.action == "views":
            lab.probe.require(end["checked"] == a.count * 48 and not end["wrong"], "The GPU read wrong values.")


if __name__ == "__main__":
    main()
