#!/usr/bin/env python3
"""Clear a target that nothing draws into, with and without a draw that writes nothing (patch 92), under Wine.

It uses the folder that check81_wine.py setup made, with a build that has patch 92.
check   offscreen: the same pixels with every value of the option, and how many clears got a draw. Only a clear of a
        compressed target may get one, not in a color that a draw would change, and only beside even starts, which must
        begin to hold vertices there. Two runs have Metal's own validation on, which ends the program at the first call
        that breaks a rule.
window  with a Present after each frame, in a window that is never shown. The recording must show that without the draw
        the clear starts only after all earlier pixels, and with it long before. With abba, the frames must follow the
        order that shader_abba.py expects. "busy" also has many light vertices behind the clear. There, the frames with
        the draw must be shorter by at least half the time that those vertices take.
"""
import argparse
import os
from pathlib import Path
import re
import statistics
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check81_wine as even
from check81_wine import passes, probe
import shader_abba

COLOR = dict(DXMT_LAB_COLOR="1")  # Without it no target is compressed.
BASE = {**even.LEAD, **even.WAITS, **COLOR}
DRAWN = "DXMT_LAB_DRAWN_CLEARS"
MODES = ("quick", "layer", "both", "placed", "viewed", "samples", "signed")
VALID = dict(MTL_DEBUG_LAYER="1", METAL_DEVICE_WRAPPER_TYPE="1")
# Three frames without a Present, so the rule of even starts stays on after the first clear with a draw. Behind that one come 14
# passes, or 16 with the marked pair of "both". Later frames also have the 9 in front of it. Without the draw, the marked pass of
# "both" starts the rule, and 13 passes of the first frame are left.
HELD = {"quick": 14 + 2 * 23, "layer": 14 + 2 * 23, "both": 16 + 2 * 25}
MARKED = 13 + 2 * 25
RGBA16F = 115
FRAMES, TURNS = 300, 440  # window: ten rounds of 44 for abba
BUSY = 12_000_000  # vertices, about 1 ms on an M5 Pro


def counts(text, word):
    parts = re.split(r"(?m)^EVEN12 (\w+) pixels \d+ wrong 0\r?$", text)
    return {name: [int(n) for n in re.findall(word + r" (\d+)", part)] for name, part in zip(parts[1::2], parts[2::2])}


def check(work, name):
    for arm, starts, extra, acts in (
            ("off", "1", {}, None), ("odd", "1", {DRAWN: "yes"}, None), ("on", "1", {DRAWN: "1"}, True),
            ("alone", None, {DRAWN: "1"}, False),  # Even starts are off, so nothing would hold the vertices.
            ("full", "full", {DRAWN: "1"}, False), ("tail", "tail", {DRAWN: "1"}, False),
            ("abba", "1", {DRAWN: "abba"}, False),  # The first block is without the draw, and there is no Present to end it.
            ("plain", "1", {DRAWN: "1", "DXMT_LAB_COLOR": "0"}, False),
            ("valid", "1", {DRAWN: "1", **VALID}, True), ("valid-abba", "1", {DRAWN: "abba", **VALID}, False)):
        text = even.launch(work, f"{name}-{arm}", starts, {**BASE, **extra})
        probe.require(("Metal API Validation Enabled" in text) == arm.startswith("valid"), f"{arm}: validation")
        kept = re.findall(r"(?m)^EVEN12 signs of NaN kept (\d+) of (\d+)\r?$", text)
        probe.require(len(kept) == 1 and (arm == "plain" or kept[0][0] == kept[0][1]), f"{arm}: signs of NaN {kept}")
        drawn, held = counts(text, "LABDRAWN"), counts(text, "LABEVEN")
        probe.require(set(MODES) <= set(drawn), f"{arm}: only {sorted(drawn)}")
        for mode in MODES:
            want = [] if acts is None else [3 if acts and mode in HELD else 0]
            probe.require(drawn[mode] == want, f"{arm} {mode}: {drawn[mode]} clears with a draw and not {want}")
        if starts == "1":
            want = {m: HELD.get(m, 0) if acts else MARKED if m == "both" else 0 for m in MODES}
            probe.require({m: held[m] for m in MODES} == {m: [n] for m, n in want.items()}, f"{arm}: held {held} and not {want}")
        others = [n for m, v in drawn.items() if m not in MODES for n in v]
        probe.require(not any(others), f"{arm}: {drawn}")
        print(f"PASS {arm}: {len(drawn)} modes exact, clears with a draw {sum(map(sum, drawn.values()))}", flush=True)


def starts(frame):
    """us from the end of all earlier pixels to the start of the vertices of the lone clear, and of the pass behind it, and how long
    those take."""
    rows = list(frame.rows())
    for i, row in enumerate(rows):
        if row.kind == 0 and tuple(x for x in row.formats if x) == (RGBA16F,):
            end = max(r.times[3] for r in rows[:i])
            return (row.times[0] - end) / 1e3, (rows[i + 1].times[0] - end) / 1e3, (rows[i + 1].times[1] - rows[i + 1].times[0]) / 1e3
    return None


def window(work, name, loops):
    for arm, value, frames, more in (("off", None, FRAMES, 0), ("on", "1", FRAMES, 0), ("abba", "abba", TURNS, 0), ("busy", "abba", 2 * TURNS, BUSY)):
        path = work / f"{name}-{arm}.bin"
        extra = {**BASE, **({DRAWN: value} if value else {}), "DXMT_LAB_HITCHES": "all", "DXMT_LAB_PASSES": str(path)}
        text = even.launch(work, f"{name}-{arm}", "1", extra, "clears", str(frames), str(loops), str(more))
        probe.require(re.search(r"(?m)^EVEN12 window pixels 8192 wrong 0\r?$", text), arm + ": wrong pixels")
        every = passes.read(path).frames
        kept = [f for f in every if f.kept and passes.complete(f.head)]  # Short frames come faster than the recorder can keep all.
        seen = {None: [], False: [], True: []}
        for f in kept:
            at = starts(f)
            probe.require(at, f"{arm}: a frame without its clear")
            seen[passes.version(f.head)].append(at)
        probe.require(all(len(v) >= 20 if k in ((False, True) if value == "abba" else (None,)) else not v for k, v in seen.items()),
                      f"{arm}: {len(kept)} frames recorded, by version { {k: len(v) for k, v in seen.items()} }")
        for version, rows in seen.items():
            if not rows:
                continue
            drawn = value == "1" or version is True
            waits = statistics.fmean(row[0] >= 0 for row in rows)
            print(f"  {arm}, {'with' if drawn else 'without'} the draw: {len(rows)} frames, clear waits for all pixels in {waits:.0%}, "
                  f"starts {statistics.median(row[0] for row in rows):+.0f} us after them, the next pass {statistics.median(row[1] for row in rows):+.0f} us", flush=True)
            probe.require(waits < .05 if drawn else waits > .95, f"{arm}: the clear waits in {waits:.0%} of the frames")
        if value == "abba":
            shift, marked, both = shader_abba.line_up(every)
            probe.require(not both and marked >= .98 * len(every), f"{arm}: {marked} of {len(every)} frames marked, {both} twice")
        if more:
            alone = statistics.median(row[2] for row in seen[False]) / 1e3
            found = shader_abba.compare([shader_abba.collect(path, [":"], False)])["rows"][0]
            print(f"  {arm}: {alone:.2f} ms of vertices behind the clear, frames {found['change']:+.3f} ms with the draw "
                  f"({found['low']:+.3f} to {found['high']:+.3f}, {found['pairs']} pairs)", flush=True)
            probe.require(found["high"] < -alone / 2, f"{arm}: less than half of the vertices' time is gone")
        drawn = counts(text, "LABDRAWN").get("window")
        want = {None: [], "1": [frames], "abba": [sum(map(shader_abba.second, range(frames)))]}[value]
        probe.require(drawn == want, f"{arm}: {drawn} clears with a draw and not {want}")
        print(f"PASS window {arm}: {frames} frames, last one exact, {sum(drawn)} clears with a draw. Recording: {path}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("check", "window"))
    parser.add_argument("work", type=Path)
    parser.add_argument("--name", default="clears")
    parser.add_argument("--loops", type=int, default=4000, help="window: work for each pixel")
    a = parser.parse_args()
    os.umask(0o077)
    work = Path(os.path.abspath(a.work))
    if a.action == "check":
        check(work, a.name)
    else:
        window(work, a.name, a.loops)


if __name__ == "__main__":
    main()
