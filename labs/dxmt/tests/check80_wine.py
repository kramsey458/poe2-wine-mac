#!/usr/bin/env python3
"""Repeat recorded or invented frame times in a real DX12 window under Wine and time the pacing after Present.

setup  as check61_wine.py: a new private Wine prefix with a clean engine, and the fixture.
bench  whole processes in mirrored order: no pacing (0), DXMT_LAB_INPUT_PACING=1 (1), and
       DXMT_LAB_FRESH_PACING=1 that keeps none (2), 5 ms (3) or 8 ms (4) of the queue.
       "turns" switches pacing off, on, on, off in one process and compares the blocks. Give it 1,920 frames or more.
A trace has "need gpu gate" in microseconds per line, as fresh_pacing.cpp reads it. Without --trace: invented loads.
The window is 416 x 234 points and takes no input. The display must be on.
Our Wine only applies POE_WINE_TWO and POE_WINE_SURFACE to a program with the game's file name, so the fixture has it.
"""
import argparse
import os
from pathlib import Path
import random
import re
import shutil
import statistics
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import check61_wine as base
import session

NAME = "fixture/PathOfExile.exe"
# What the launcher sets for the game, without the full-screen space.
ENV = {k: v for k, v in session.LAUNCHER.items() if k.startswith(("DXMT_LAB_", "POE_WINE_")) and k not in ("POE_WINE_GAME_SPACE", "POE_WINE_FILE_RESERVE")}


def invented(count):
    r = random.Random(5)
    need = lambda i: r.gauss(6500, 400)
    # This window gets its next drawable only at the end of the GPU's work, the game sooner. So the queue here is shorter,
    # and pacing with a reserve of 5 ms has something to remove from about 17 ms of GPU time.
    return {
        "even": [(need(i), 20000) for i in range(count)],
        "steady": [(need(i), 11100) for i in range(count)],
        "random": [(need(i), r.choice((10000, 20000))) for i in range(count)],
        "blocks": [(need(i), 20000 if i // 40 % 2 else 10000) for i in range(count)],
        "ramp": [(need(i), 9000 + 11000 * abs(i % 40 / 20 - 1)) for i in range(count)],
        # One at a time, after pacing had 450 frames to come back.
        "stalls": [({450: 12000, 900: 26000, 1350: 47000}.get(i, need(i)), 20000) for i in range(count)],
        "often": [({100: 14000, 200: 18000, 300: 22000, 400: 30000, 500: 47000}.get(i, need(i)), 14000) for i in range(count)],
        "spikes": [(need(i) if i % 200 else 25000, 14000) for i in range(count)],
    }


def at(values, part):
    values = sorted(values)
    return values[min(len(values) - 1, int(part * len(values)))]


def score(lines, frames, turns=False):
    stamps, shown, count = {}, {}, len(frames)
    for s in lines:
        if s.startswith("FIGHT12 ") and s[8].isdigit():
            n, *v = map(float, s.split()[1:])
            if len(v) == 3 and v[0] <= v[1] <= v[2] < v[0] + 1e6:  # Another thread's line can cut one in two.
                stamps[int(n)] = v
        elif s.startswith("LABHITCH n="):
            d = {k: int(v) for k, v in re.findall(r"(\w+)=(\d+)", s)}
            shown[d["n"]] = d
    base.probe.require("FIGHT12 end" in lines and len(stamps) >= .99 * count, "Incomplete run.")
    # Both clocks count the same time. The request lies inside the call of Present.
    ids = [n for n in stamps if n in shown]
    low, high = max(shown[n]["req"] - stamps[n][2] for n in ids), min(shown[n]["req"] - stamps[n][1] for n in ids)
    base.probe.require(low <= high + 200, "The clocks do not agree.")
    # It comes at the end of the call, only pacing waits after it. So the frame with the shortest rest gives the offset.
    # The middle would be up to 2 ms off in a run where no call was short.
    offset = low
    rows = [(shown[n]["show"] - offset, stamps[n][0], shown[n]["gpuGap"] - shown[n]["busy"], stamps[n][2] - stamps[n][1], stamps[n][1] - stamps[n][0], shown[n]["busy"], shown[n]["show"] - shown[n]["end"])
            for n in ids if n > 60 and shown[n]["show"]]
    if turns:  # The blocks of 240 frames, without the first 40 after each switch. The frame time counts to the end of the GPU's work.
        sides = {True: ([], []), False: ([], [])}
        for a, b in zip(ids, ids[1:]):
            if b == a + 1 and b > 60 and (b - 1) % 240 >= 40:
                side = sides[bool(((b - 1) // 240 + 1) & 2)]
                side[0].append((shown[b]["end"] - shown[a]["end"]) / 1000)
                side[1].append((shown[b]["end"] - offset - stamps[b][0]) / 1000)
        return dict(off_frames=len(sides[False][0]), on_frames=len(sides[True][0]), frame_off=statistics.fmean(sides[False][0]), frame_on=statistics.fmean(sides[True][0]),
                    done_off=at(sides[False][1], .5), done_on=at(sides[True][1], .5), done95_off=at(sides[False][1], .95), done95_on=at(sides[True][1], .95))
    ages = [(r[0] - r[1]) / 1000 for r in rows]
    shows = [(b[0] - a[0]) / 1000 for a, b in zip(rows, rows[1:])]
    starts = [(b[1] - a[1]) / 1000 for a, b in zip(rows, rows[1:])]
    done = [a - r[6] / 1000 for a, r in zip(ages, rows)]  # The same, up to the end of the GPU's work.
    jump = lambda v: [abs(b - a) for a, b in zip(v, v[1:])]
    # screen95 is the way from the end of the GPU's work to the display. Beyond 5 ms macOS composes the window. Then read done instead of age.
    # The longest step between the ends of two frames' GPU work. The display is not in it.
    ends = [shown[b]["end"] - shown[a]["end"] for a, b in zip(ids, ids[1:]) if b == a + 1 and b > 60]
    # How far into the GPU work of the frame before Present comes back, and the longest step around each long CPU frame.
    back = at([(stamps[n][2] + offset - shown[n - 1]["end"] + shown[n - 1]["busy"]) / 1000 for n in ids if n > 60 and n - 1 in shown], .5)
    long = [i + 1 for i in range(60, count - 3) if frames[i][0] >= 12000]
    steps = " ".join(f"{frames[n - 1][0] / 1000:.0f}:{max((shown[k]['end'] - shown[k - 1]['end']) / 1000 for k in range(n, n + 3)):.1f}" for n in long[:8] if all(k in shown for k in range(n - 1, n + 3)))
    return dict(back=back, steps=steps or "-", gaps25=sum(x > 25000 for x in ends), longest=max(ends) / 1000, screen95=at([r[6] / 1000 for r in rows], .95), age=at(ages, .5), age95=at(ages, .95), done=at(done, .5), done95=at(done, .95), frame=statistics.fmean(shows), shown99=at(shows, .99), shown_jump95=at(jump(shows), .95),
                start_jump95=at(jump(starts), .95), motion95=at([abs(a - b) for a, b in zip(starts, shows)], .95), idle=sum(max(0, r[2]) for r in rows) / 1000 / len(rows),
                present=statistics.fmean(r[3] for r in rows) / 1000, need=statistics.fmean(r[4] for r in rows) / 1000, gpu=statistics.fmean(r[5] for r in rows) / 1000,
                frames=len(rows))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("action", choices=("setup", "bench"))
    p.add_argument("work", type=Path)
    p.add_argument("--engine", type=Path, help="setup: clean grid Wine engine")
    p.add_argument("--build", type=Path, help="setup: output folder of iterate.py build or build.py")
    p.add_argument("--name", default="run")
    p.add_argument("--trace", type=Path, action="append")
    p.add_argument("--loads", default="even,steady,random,blocks,ramp,spikes,often")
    p.add_argument("--arms", default="0,1,2,3,4")
    p.add_argument("--frames", type=int, default=900)
    p.add_argument("--skip", type=int, default=0, help="first frame of a trace")
    p.add_argument("--set", action="append", default=[], metavar="NAME=VALUE", help="bench: one more variable")
    a = p.parse_args()
    os.umask(0o077)
    work = Path(os.path.abspath(a.work))
    if a.action == "setup":
        base.setup(work, a.engine.resolve(strict=True), a.build.resolve(strict=True))
        (work / "Prefix/drive_c" / NAME).parent.mkdir()
        subprocess.run([shutil.which("x86_64-w64-mingw32-clang++"), "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-static", HERE / "fight12.cpp", "-ld3d12", "-ldxgi",
                        "-ld3dcompiler_47", "-ldxguid", "-luser32", "-o", work / "Prefix/drive_c" / NAME], check=True, timeout=120)
        return
    loads = {t.stem: [tuple(map(float, s.split()[:2])) for s in t.read_text().splitlines() if s.strip()][a.skip:a.skip + a.frames] for t in a.trace or ()}
    if not loads:
        loads = {k: v for k, v in invented(a.frames).items() if k in a.loads.split(",")}
    arms = a.arms.split(",")
    for load, frames in loads.items():
        file = work / "Prefix/drive_c/trace.txt"
        file.write_text("".join(f"{x:.0f} {y:.0f} 0\n" for x, y in frames))
        found = {}
        for k, arm in enumerate(arms + arms[::-1]):
            extra = dict(ENV, **dict(x.split("=", 1) for x in a.set))
            if arm != "0":
                extra["DXMT_LAB_INPUT_PACING" if arm == "1" else "DXMT_LAB_FRESH_PACING"] = "1"
            if arm > "1":
                extra["DXMT_LAB_FRESH_RESERVE"] = {"2": "0", "4": "8"}.get(arm, "5")
            if arm == "turns":
                extra["DXMT_LAB_FRESH_PACING"] = "abba"
            lines, _ = base.launch(work, f"{a.name}-{load}-{k}{arm}", ["C:\\" + NAME.replace("/", "\\"), r"C:\trace.txt"], "intervals", extra)
            base.probe.require(arm < "2" or any("LABFRESH on" in s for s in lines), "Fresh pacing was off: " + " ".join(s for s in lines if "LABFRESH" in s))
            r = score(lines, frames, arm == "turns")
            found.setdefault(arm, []).append(r)
            print(f"{load:8} {arm} " + " ".join(f"{k} {v:.2f}" if isinstance(v, float) else f"{k} {v}" for k, v in r.items()), *(s.split("LABFRESH ")[1] for s in lines if "LABFRESH" in s), flush=True)
        for arm in [x for x in arms[1:] if x != "turns"]:
            print(f"{load:8} {arm} minus {arms[0]}: " + " ".join(f"{k} {statistics.fmean(r[k] for r in found[arm]) - statistics.fmean(r[k] for r in found[arms[0]]):+.2f}"
                                                            for k in ("back", "gaps25", "longest", "screen95", "age", "age95", "done", "done95", "frame", "shown_jump95", "start_jump95", "motion95", "idle")), flush=True)


if __name__ == "__main__":
    main()
