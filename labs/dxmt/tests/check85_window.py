#!/usr/bin/env python3
"""See patch 85 on the screen: does the brightness stay steady, and does macOS keep showing the picture directly?

  measure  Fills the screen for about a minute per run, off and on in turns. A banner of ours comes at 21 s and goes at 26 s.
           It reads the system's own log for brightness changes and the frame times of the window.
  show     40 seconds for a person: two still pictures, first as now, then with the option.

It takes no picture of the screen and changes no setting. Escape ends it. The Mac must be unlocked, and the pointer is best left alone.
"""
import argparse
import bisect
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import driver85  # noqa: E402

SECONDS, IN, OUT = 56, 21, 26
HOLD = 15  # macOS waits this long before it lowers the headroom.
CHANGES = HOLD, IN, OUT + HOLD  # Where it changes without the option, in seconds after the window filled the screen
RAMP = 2
LATE_MS = 6
ENDS = {3: "Escape was pressed.", 4: "The stop file is there.", 5: "The Mac is locked.", 6: "The window did not fill the screen."}


def read(text):
    r = dict(F=[], H=[], W=[], E={})
    lines = text.splitlines()
    if not lines or lines[-1] != "DONE":
        raise ValueError("The run did not end.")
    for line in lines[:-1]:
        kind, *rest = line.split()
        if kind == "E":
            r["E"][rest[0]] = float(rest[1]), float(rest[2])
        elif kind in "FHW":
            r[kind].append(tuple(map(float, rest)))
    zero = r["E"]["FULL"][0]
    r["F"] = [(a - zero, b - zero, c - zero) for a, b, c in r["F"] if b > 0 and c > 0]
    for kind in "HW":
        r[kind] = [(t - zero, *v) for t, *v in r[kind]]
    return r


def ramps(first, last):
    """Seconds after first at which the system began to move the headroom, from its own log."""
    said = subprocess.run(["/usr/bin/log", "show", "--style", "ndjson", "--info", "--start", f"{datetime.fromtimestamp(first - 1):%F %T}",
                           "--end", f"{datetime.fromtimestamp(last) + timedelta(seconds=2):%F %T}",
                           "--predicate", 'process == "corebrightnessd" AND eventMessage CONTAINS "Insert ramp" AND eventMessage CONTAINS "EDR_RAMP"'],
                          check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=110).stdout
    at = [datetime.strptime(json.loads(s)["timestamp"], "%Y-%m-%d %H:%M:%S.%f%z").timestamp() - first for s in said.splitlines() if '"timestamp"' in s]
    return [t for t in at if 1 < t < last - first]


def path(r, windows):
    """(median wait after the GPU, share over 6 ms, steps over 20 ms, pictures, pictures a second) inside the windows."""
    shown = sorted(r["F"], key=lambda f: f[2])
    inside = [i for i, f in enumerate(shown) if any(a <= f[2] < b for a, b in windows)]
    wait = [1000 * (shown[i][2] - shown[i][1]) for i in inside]
    steps = [1000 * (shown[i][2] - shown[i - 1][2]) for i in inside if i]
    return dict(wait=statistics.median(wait), late=sum(w > LATE_MS for w in wait) / len(wait), long=sum(s > 20 for s in steps), pictures=len(wait),
                rate=round(len(wait) / sum(b - a for a, b in windows), 1)) if wait else None


def power(r, a, b):
    v = [w for w in r["W"] if a <= w[0] < b and w[1] >= 0 and w[2] >= 0]
    return dict(backlight=statistics.fmean(w[1] for w in v), mac=statistics.fmean(w[2] for w in v), readings=len(v)) if v else None


def judge(r, found):
    """Everything one run says."""
    end = r["E"]["END"][0] - r["E"]["FULL"][0]
    # The same seconds with and without the option. The Dock can leave a second before the window says that it fills the screen.
    moving = [(t - 1.2, t + RAMP + .2) for t in CHANGES]
    quiet = [(5, CHANGES[0] - 1.5), (CHANGES[0] + 2.5, IN), (IN + 2.5, CHANGES[2] - 1.5), (CHANGES[2] + 2.5, end)]
    return dict(ramps=[round(t, 2) for t in found], changing=path(r, moving), quiet=path(r, quiet),
                headroom=[round(f(h[1] for h in r["H"] if h[0] > 3), 3) for f in (min, max)],
                driver=[round(f(h[2] for h in r["H"] if h[0] > 3), 3) for f in (min, max)],
                before=power(r, 30, 40), after=power(r, 45, end))


def answers(runs):
    """The three questions, from [(option on, judge())]."""
    off, on = [r for x, r in runs if not x], [r for x, r in runs if x]
    fits = lambda r: len(r["ramps"]) == len(CHANGES) and all(-1.5 < a - b < .6 for a, b in zip(r["ramps"], CHANGES))
    if not off or not on:
        return ["NOT PROVEN: it needs runs of both kinds."]
    out = []
    if not all(map(fits, off)):
        out.append(f"NOT PROVEN: without the option, changes should begin at about {CHANGES} s. Seen: {[r['ramps'] for r in off]}")
    else:
        kept = all(not r["ramps"] and r["headroom"][0] > 1.15 for r in on)
        out.append(("YES" if kept else "NO") + f": 1. The brightness stays steady with the option. Changes: {[r['ramps'] for r in on]}, headroom {[r['headroom'] for r in on]}")
    direct = all(r["quiet"]["wait"] < 3 for r in off)
    if not direct:
        out.append("NOT PROVEN: 2. macOS does not show this window directly even without the option.")
    else:
        good = all(r[k]["wait"] < 3 and r[k]["late"] < .05 for r in on for k in ("quiet", "changing"))
        out.append(("YES" if good else "NO") + ": 2. macOS keeps showing the picture directly.")
    reads = all(r["driver"] == [1, 1] for _, r in runs)
    seen = all(r["headroom"][1] > 1.15 for r in on)
    out.append(("YES" if reads and seen else "NO" if not reads else "NOT PROVEN") + ": 3. The driver still reads HDR as off.")
    return out


def start(program, env, *args):
    got = subprocess.run([program, *map(str, args)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=120)
    if got.returncode:
        raise SystemExit(ENDS.get(got.returncode, f"The window ended with {got.returncode}.") + " " + got.stderr.strip())
    return got


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("source", type=Path, help="Patched renderer src directory from the source build")
    parser.add_argument("what", choices=("measure", "show"))
    parser.add_argument("--arms", nargs="+", choices=("off", "on"), default=["off", "on", "on", "off"])
    parser.add_argument("--variant", choices=sorted(driver85.VARIANTS), default="driver", help="another way to ask, for comparison")
    parser.add_argument("--helper", action="store_true", help="on means a tiny window of ours that asks, instead of the game's layer")
    parser.add_argument("--stop", type=Path, help="end at once if this file exists")
    parser.add_argument("--output", type=Path, help="write the numbers to a new file")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="headroom-window-") as name:
        folder = Path(name)
        subprocess.run(driver85.compile_line(args.source, folder, "window85.m", args.variant), check=True, timeout=120)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("DXMT_", "CHECK85_"))}
        if args.stop:
            env["CHECK85_STOP"] = str(args.stop)
        asks = {**env, "DXMT_LAB_STEADY_HEADROOM": "1"}
        if args.what == "show":
            got = start(folder / "program", asks, "show")
            r = read(got.stdout)
            one, two = (r["E"][x][0] - r["E"]["FULL"][0] for x in ("ONE", "TWO"))
            for title, a, b in (("1, as now", one + 2.5, two), ("2, option", two + 2.5, two + 10)):  # The backlight needs a moment after each change.
                level = [h[1] for h in r["H"] if a <= h[0] < b]
                print(f"{title}: headroom {min(level):.2f} to {max(level):.2f}, {power(r, a, b)}")
            return
        width = None
        for width in (3008, 0):  # The game's own size first, then the whole screen.
            args_ = "play", 7, 0, 0, width or 3024, 0
            r = read(start(folder / "program", env, *args_).stdout)
            tried = path(r, [(4, 7)])
            if not tried:
                raise SystemExit("No picture was shown. Did the window come to the front?")
            print(f"width {width or 3024}: GPU end to screen {tried['wait']:.1f} ms, {tried['late']:.1%} over {LATE_MS} ms", flush=True)
            if tried["wait"] < 3:
                break
        runs = []
        for arm in args.arms:
            on = arm == "on"
            got = start(folder / "program", asks if on and not args.helper else env, "play", SECONDS, IN, OUT, width or 3024, int(on and args.helper))
            if ("LABHEADROOM 1.2" in got.stderr) != (on and not args.helper) and args.variant != "missing":
                raise SystemExit("The option did not do what it should: " + got.stderr)
            r = read(got.stdout)
            runs.append((on, judge(r, ramps(r["E"]["FULL"][1], r["E"]["END"][1]))))
            print(arm, json.dumps(runs[-1][1]), flush=True)
        print("\n".join(answers(runs)))
        if args.output:
            with args.output.open("x") as f:
                json.dump(runs, f, indent=1)


if __name__ == "__main__":
    main()
