#!/usr/bin/env python3
"""Do to DXMT what a fight may do to it, one thing at a time, and say how long a frame got and which DX12 call held it.

setup  as check61_wine.py: a new private Wine prefix with a clean engine and the fixture.
run    launches with every event a few times in a shuffled order. Arms are sets of environment variables, whole launches in turn.
No window: a frame is the time from one submission to the next, and from one end of GPU work to the next. Nothing here is a display time.
"""
import argparse
from collections import defaultdict
import json
import os
from pathlib import Path
import random
import statistics
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check61_wine as base

EVENTS = ("none", "draw_cold", "draw_warm", "wait_cold", "back_cold", "back_warm", "buffers", "buffers_back", "big_buffer", "textures",
          "textures_back", "heaps", "descriptors", "lists", "draws", "queries")
FREED = ("buffers", "big_buffer", "textures", "heaps", "descriptors")


def read(lines):
    """Each event with its frames: (submit step, completion step, longest calls of the frame) in ms."""
    frames, events, held = [], [], defaultdict(list)
    for s in lines:
        w = s.split()
        if s.startswith("FRAME12 "):
            frames.append([float(x) / 1000 for x in w[2:]])
        elif s.startswith("EVENT12 "):
            events.append((int(w[1]), w[2]))
        elif s.startswith("HELD12 "):
            held[w[1], int(w[2])].append((w[3], int(w[4]), float(w[5]) / 1000, float(w[6]) / 1000))
    out, last = [], None
    for (start, name), (end, _) in zip(events, [*events[1:], (len(frames), "")]):
        label = name
        if name == "free":
            label = "free " + last
        last = name if name != "free" else last
        rows = []
        for i in range(max(start, 1), end):
            a, b = frames[i - 1], frames[i]
            rows.append((b[3] - a[3], b[4] - a[4], i))
        workers = [x for (who, f), v in held.items() if who == "worker" and start <= f < end for x in v]
        out.append((label, rows, held, workers))
    return out



class Press:
    """Beside the launch, fight_press holds memory until macOS compresses, and goes on using it."""
    def __init__(self, gib, rate, path):
        self.process, self.path = None, path
        if not gib:
            return
        self.folder = tempfile.TemporaryDirectory(dir=path.parent)
        program = Path(self.folder.name) / "fight_press"
        subprocess.run(["/usr/bin/clang", "-O2", "-Wall", "-Wextra", "-Werror", "-o", program, HERE / "fight_press.c"], check=True, timeout=60)
        with path.open("x") as out:
            self.process = subprocess.Popen([program, str(gib), str(rate), "150"], stdout=out)
        end = time.monotonic() + 40
        while time.monotonic() < end and self.process.poll() is None and "full=1" not in path.read_text():
            time.sleep(.5)
        self.skip = len(self.rows())

    def rows(self):
        return [{k: int(v) for k, v in (x.split("=") for x in s.split()[2:])} for s in self.path.read_text().splitlines() if s.count("=") == 8]

    def stop(self):
        if not self.process:
            return ""
        self.process.terminate()
        self.process.wait()
        self.folder.cleanup()
        rows = self.rows()[self.skip:]
        return "held {held} MiB, free {free}, compressed {compressed}, pressure {pressure}, a second: {compressions} compressed, {decompressions} decompressed, {swapouts} swapped out".format(
            **{k: round(statistics.median(r[k] for r in rows)) for k in rows[0]}) if rows else "no rows"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("setup", "run"))
    parser.add_argument("work", type=Path)
    parser.add_argument("--engine", type=Path)
    parser.add_argument("--build", type=Path)
    parser.add_argument("--name", default="run")
    parser.add_argument("--events", default=",".join(EVENTS))
    parser.add_argument("--repeats", type=int, default=2, help="of every event in each launch")
    parser.add_argument("--launches", type=int, default=1, help="of every arm")
    parser.add_argument("--seed", type=int, required=False, help="also makes the shaders: a used seed is no longer new to Metal")
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument("--statements", type=int, default=60)
    parser.add_argument("--existing", type=int, default=4000, help="buffers of 64 KiB that exist from the start")
    parser.add_argument("--quiet", type=int, default=45, help="ordinary frames between events")
    parser.add_argument("--busy", type=int, default=0, help="threads that compute beside the scene")
    parser.add_argument("--press", type=int, default=0, metavar="GIB", help="hold up to this much memory until macOS compresses")
    parser.add_argument("--press-rate", type=int, default=20000, help="pages of it used a second")
    parser.add_argument("--arm", action="append", default=[], metavar="NAME[:VARIABLE=VALUE,...]")
    a = parser.parse_args()
    os.umask(0o077)
    work = Path(os.path.abspath(a.work))
    if a.action == "setup":
        return base.setup(work, a.engine.resolve(strict=True), a.build.resolve(strict=True), ("fight12",))
    arms = [(x.partition(":")[0], dict(v.split("=", 1) for v in x.partition(":")[2].split(",") if v)) for x in a.arm or ["off"]]
    seed, table = a.seed if a.seed is not None else int.from_bytes(os.urandom(3), "big"), defaultdict(list)
    for n in range(a.launches):
        for k, (arm, env) in enumerate(arms if n % 2 == 0 else arms[::-1]):
            names = a.events.split(",") * a.repeats
            random.Random(seed + n).shuffle(names)  # The same order for every arm, but shaders of its own.
            press = Press(a.press, a.press_rate, work / f"{a.name}-{n}-{arm}.press")
            try:
                lines, _ = base.launch(work, f"{a.name}-{n}-{arm}", [r"C:\fight12.exe", str(a.rounds), str(seed + 1000 * n + 100 * k), str(a.statements), str(a.existing),
                                                                  str(a.quiet), str(a.busy), *names], "off", env)
            finally:
                state = press.stop()
            base.probe.require(any(s.startswith("FIGHT12 end ") for s in lines), "Incomplete run: " + " | ".join(lines[-3:]))
            print(arm, n, next(s for s in lines if s.startswith("READY12")), state, flush=True)
            for label, rows, held, workers in read(lines):
                table[label, arm].append((rows, held, workers))
    print(f"fixture, seed {seed}, ms. Longest frame of each event: median and largest of its repeats.")
    print(f"{'event':18} {'arm':8} {'n':>2} {'frames':>6} | submit: median largest p99 | GPU end: median largest p99 | frames >=20 ms | longest calls of the main thread in the worst frame | workers' longest")
    for (label, arm), v in sorted(table.items(), key=lambda x: (EVENTS.index(x[0][0].split()[-1]), x[0][0].startswith("free"), x[0][1])):
        sub, end = [max(r[0] for r in rows) for rows, _, _ in v], [max(r[1] for r in rows) for rows, _, _ in v]
        every = [r for rows, _, _ in v for r in rows]
        q = lambda i: sorted(r[i] for r in every)[int(.99 * len(every))]
        rows, held, _ = max(v, key=lambda x: max(r[0] for r in x[0]))
        worst = max(rows, key=lambda r: r[0])
        calls = sorted(held["main", worst[2]], key=lambda x: -x[2])[:4]
        slow = {}
        for _, _, w in v:
            for name, count, total, longest in w:
                slow[name] = max(slow.get(name, 0), longest)
        print(f"{label:18} {arm:8} {len(v):2} {len(every):6} | {statistics.median(sub):6.1f} {max(sub):6.1f} {q(0):5.1f} | {statistics.median(end):6.1f} {max(end):6.1f} {q(1):5.1f} | "
              f"{sum(max(r[0], r[1]) >= 20 for r in every):3} | " + ", ".join(f"{name} x{count} {total:.1f}" for name, count, total, _ in calls) + " | " + ", ".join(f"{k} {x:.0f}" for k, x in sorted(slow.items(), key=lambda x: -x[1])[:2]))


if __name__ == "__main__":
    main()
