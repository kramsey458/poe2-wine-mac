#!/usr/bin/env python3
"""Measure how long a thread that draws waits for threads that load. Real DX12 driver, offscreen, no game.

setup    clones a clean engine into a new private Wine prefix and compiles the fixture.
compare  interleaves whole processes without and with DXMT_LAB_RESIDENCY=sets.
"""
import argparse
import os
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check61_wine as lab

NAMES = ("bind", "create", "release", "record", "execute", "frame", "load")


def one(work, name, on, threads, length):
    logs = work / "Prefix/drive_c/logs"
    for f in logs.glob("*d3d12*"):  # made by the previous run in this private prefix
        f.unlink()
    extra = {"DXMT_LAB_RESIDENCY": "sets"} if on else {}
    lines, _ = lab.launch(work, name, [r"C:\residency12.exe", str(threads), str(length)], "off", extra)
    said = [s for f in logs.glob("*d3d12*") for s in f.read_text(errors="replace").splitlines()]
    rows = {s.split()[1]: dict((k, float(v)) for k, v in re.findall(r"(\w+)=([\d.]+)", s)) for s in lines if s.startswith("RESIDENCY12 ")}
    lab.probe.require("end" in rows and rows["end"]["checked"] and not rows["end"]["wrong"], f"Wrong data or an incomplete run: {lines[-3:]}")
    lab.probe.require(not any("Device error" in s for s in said), "The GPU reported an error.")
    sets = [s[s.index("LABRESIDENCY"):] for s in said if "LABRESIDENCY" in s]
    lab.probe.require(bool(sets) == on and (not on or sets[0].endswith("sets=16")), f"Unexpected renderer log: {sets}")
    slow = [s[17:] for s in lines if s.startswith("RESIDENCY12 slow ")]
    print(f"{'sets' if on else 'off':4} " + " ".join(f"{n} {rows[n]['p99']:.3f}/{rows[n]['max']:.2f}" for n in NAMES if n in rows)
          + f" | loaded {rows['end']['loaded']:.1f} GiB/s, {rows['end']['checked']:.0f} values right" + "".join(f" | {s[13:]}" for s in sets[1:])
          + f"\n     longest {slow[0]}", flush=True)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("setup", "compare"))
    parser.add_argument("work", type=Path)
    parser.add_argument("--engine", type=Path, help="setup: clean grid Wine engine")
    parser.add_argument("--build", type=Path, help="setup: output folder of iterate.py build or build.py")
    parser.add_argument("--name", default="run")
    parser.add_argument("--threads", type=int, default=10)
    parser.add_argument("--milliseconds", type=int, default=4000)
    parser.add_argument("--order", default="0110", help="compare: 0 without and 1 with the option")
    a = parser.parse_args()
    os.umask(0o077)
    work = Path(os.path.abspath(a.work))
    if a.action == "setup":
        lab.setup(work, a.engine.resolve(strict=True), a.build.resolve(strict=True), ("residency12",))
        return
    print("Milliseconds, 99th percentile/longest")
    runs = [(c == "1", one(work, f"{a.name}-{i}{c}", c == "1", a.threads, a.milliseconds)) for i, c in enumerate(a.order)]
    for name in NAMES:
        worst = [max((r[name]["max"] for on, r in runs if on == side and name in r), default=0) for side in (False, True)]
        print(f"longest {name:8} off {worst[0]:8.3f} ms, sets {worst[1]:8.3f} ms")


if __name__ == "__main__":
    main()
