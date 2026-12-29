#!/usr/bin/env python3
"""Hold a commit back shortly before the GPU is done with the frame in front (patch 91), in a small DX12 window.

It uses the folder that check81_wine.py setup made, with a build that has patch 91. The frames are those of patch 81.
Each one begins a little later or earlier, so that some reach the GPU just before the frame in front ends.
In the runs with copies, each frame also submits a copy of its own in front of its passes, sometimes a long one.
Every run must give the exact last image, and the log must count every frame. With the rule of "hold", no recorded
commit may come while the GPU still runs the last small job in front of it. The display must be on. The window is
nearly black. It is small, except for the runs with copies or patch 80. --grid also shows the others as the game does,
larger and through the pixel grid. Its present ends later behind the passes, so "hold" has more time to see a commit.
"""
import argparse
from collections import Counter
import os
from pathlib import Path
import re
import statistics
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check81_wine as even
from check81_wine import passes, probe

KEYS = ("frames", "unfit", "done", "early", "slipped", "held", "us", "longest", "over", "over500", "aimed", "missed")
GRID = {k: v for k, v in even.PACED.items() if "FRESH" not in k}
PACED = {**even.PACED, "DXMT_LAB_EVEN_STARTS": "1", "DXMT_LAB_FRESH_RESERVE": "0"}  # Without a reserve, patch 80 lets frames come close to the end.
REST, SIZES = 1200, (("bare", 200), ("held", 1200), ("held", 1200), ("bare", 200))  # Presents, as in commit_window.hpp


def aimed(present):
    """The block of aim that this present belongs to, and how many us behind the signal its frame is committed."""
    cycle, n = divmod(present, sum(REST + size for _, size in SIZES))
    for part, (block, size) in enumerate(SIZES):
        if n < REST:
            return "usual", None
        n -= REST
        if n < size:
            first = (11, 3, 19, 7, 26, 15)[(cycle * 2 + part // 2) % 6]
            return block, (100, 0, 50)[n % 3] if n < first else (200, 50, 250, 100, 0, 150)[(n - first) % 6]
        n -= size


def rows(text):
    """The LABCOMMIT lines of one run: (kind, presents, counts)."""
    return [(kind, int(n), dict(zip(KEYS, map(int, rest.split()[1::2])))) for kind, n, rest in
            re.findall(r"LABCOMMIT (hold|aim \w+) presents (\d+) ((?:\w+ \d+ ?)+)", text)]


def distances(path):
    """{ticket: ms} from the end of the frame in front to the commit of the passes, and from the end of all work in front of them.
    Also how long before its end a frame's passes are done."""
    frames, out, tail = passes.read(path).frames, {}, []
    for a, b in zip(frames, frames[1:]):
        if not b.kept or b.head.ticket != a.head.ticket + 1 or not a.head.last:
            continue
        used = Counter(r.buffer for r in b.rows() if r.kind == 0)
        buffers = b.buffers()
        k = used.most_common(1)[0][0] if used else len(buffers)
        if k < len(buffers) and buffers[k][1] and buffers[k][3]:
            own = [x[3] for x in buffers[:k] if x[4] == buffers[k][4]]
            out[b.head.ticket] = (buffers[k][1] - a.head.last) / 1e6, (buffers[k][1] - max([a.head.last, *own])) / 1e6
            tail.append((b.head.last - buffers[k][3]) / 1e6)
    return out, statistics.median(tail)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("work", type=Path)
    parser.add_argument("--name", default="window")
    parser.add_argument("--loops", type=int, default=600, help="work for each pixel. The GPU should need 4 to 6 ms for a frame.")
    parser.add_argument("--spread", type=int, default=8000, help="us by which the start of a frame varies. It should be a little more than the GPU needs.")
    parser.add_argument("--grid", action="store_true", help="the larger window and the pixel grid for every run but silent")
    parser.add_argument("--only", action="append", help="one run by its name")
    a = parser.parse_args()
    os.umask(0o077)
    work, lead = Path(os.path.abspath(a.work)), {**even.LEAD, **even.WAITS}
    turns = 2800
    for arm, value, extra, frames, spread in (
            ("off", None, {}, turns, a.spread), ("hold", "hold", {}, turns, a.spread),
            ("aim", "aim", {}, 2 * REST + 1400, 1000),  # It chooses the moment itself, so the frames should be there early.
            ("silent", "hold", {}, 600, a.spread),  # Its only signal is behind the present, so nothing may be held.
            ("off-copies", None, {}, turns, a.spread), ("hold-copies", "hold", {}, turns, a.spread),
            ("off-81-80", None, PACED, turns, 3000), ("hold-81-80", "hold", PACED, turns, 3000)):
        if a.only and arm not in a.only:
            continue
        if a.grid and arm != "silent":
            extra = {**GRID, **extra}
        both, loops = "DXMT_LAB_FRESH_PACING" in extra, a.loops
        if both:
            loops = max(loops, 1500)  # Patch 80 only waits if the GPU needs 12.5 ms or more.
        path = work / f"{a.name}-{arm}.bin"
        env = {**lead, **extra, **({"DXMT_LAB_COMMIT_WINDOW": value} if value else {}), "DXMT_LAB_HITCHES": "all", "DXMT_LAB_PASSES": str(path)}
        text = even.launch(work, f"{a.name}-{arm}", None, env, "window", str(frames), str(loops), str(spread), *(["silent"] if arm == "silent" else ["copies"] if arm.endswith("copies") else ["queued"] if both else ["large"] if extra else []), exe=even.GAME)
        probe.require(re.search(r"(?m)^EVEN12 window pixels 8192 wrong 0\r?$", text), arm + ": wrong pixels")
        seen = rows(text)
        if both:
            paced = re.findall(r"LABFRESH frames \d+ paced (\d+)", text)
            probe.require(paced and int(paced[-1]) > 600, f"{arm}: patch 80 kept {paced} frames waiting, so this run says nothing about both.")
        if not value:
            probe.require(not seen and "LABCOMMIT" not in text, "off must not count anything")
        elif value == "hold":
            last = seen[-1][2]
            probe.require({k for k, _, _ in seen} == {"hold"} and last["frames"] == frames, f"{arm}: {seen}")
            probe.require(last["frames"] == sum(last[k] for k in ("unfit", "done", "early", "held")), f"{arm}: the counts do not add up: {last}")
            probe.require(last["unfit"] == frames and not last["held"] if arm == "silent" else (last["held"] or both) and last["unfit"] <= 5, f"{arm}: {last}")  # Beside patch 80, hardly any commit comes that late.
        else:
            probe.require([k for k, _, _ in seen[:4]] == ["aim usual", "aim bare", "aim usual", "aim held"] and [x["frames"] for _, _, x in seen[:4]] == [REST, 200, REST, 1200], f"{arm}: {seen}")
            probe.require(all(x["aimed"] > 100 and x["held"] <= x["frames"] for _, _, x in seen[1:4:2]) and seen[3][2]["held"] > 800 and not any(x["held"] for _, _, x in seen[:3]), f"{arm}: {seen}")
        print(f"PASS {arm}: {frames} frames, last one exact.", " | ".join(f"{k} {x}" for k, _, x in (seen[:4] if value == "aim" else seen[-1:])), f"Patch 80 kept {paced[-1]} waiting." if both else "", flush=True)
        found, tail = distances(path)
        for block in ("usual", "bare", "held") if value == "aim" else ("all",):
            # The recorder counts from one, and the frame behind present n is the one that n decides.
            some = {t: x for t, x in found.items() if value != "aim" or aimed(t - 1)[0] == block}
            d = [x for x, _ in some.values()]
            share = lambda lo, hi: f"{sum(lo <= x < hi for x in d)}"
            # Late enough for the signal to be there, but something in front still ran.
            caught = sum(x > .06 - tail and all_work < 0 for x, all_work in some.values())
            print(f"  {block}: {len(d)} recorded, median {statistics.median(d):+.3f} ms against the end in front, "
                  f"-0.3 to -0.2: {share(-.3, -.2)}, -0.2 to -0.1: {share(-.2, -.1)}, -0.1 to 0: {share(-.1, 0)}, 0 to 0.3: {share(0, .3)}. "
                  f"Beside the last small job: {caught}. Passes done {tail:.3f} ms before the end.", flush=True)
            if value == "hold" or block == "held":
                probe.require(caught <= seen[-1 if value == "hold" else 3][2]["over"], f"{arm}: {caught} commits came beside the last small job in front.")
            elif arm == "off-copies":
                probe.require(caught, f"{arm}: no commit came beside a copy, so the comparison says nothing.")
            if block == "bare":
                steps = {us: [x for t, (x, _) in some.items() if aimed(t - 1)[1] == us] for us in range(0, 300, 50)}
                print("  bare, us behind the signal:", ", ".join(f"{us}: {statistics.median(x):+.3f} ({len(x)})" for us, x in steps.items() if x), flush=True)


if __name__ == "__main__":
    main()
