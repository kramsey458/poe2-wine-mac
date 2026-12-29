#!/usr/bin/env python3
"""Review of patch 68: can fight.py give a wrong verdict? Invented recordings only, so the truth is known.

The three tests of Wrong fail on fight.py as reviewed. Those of Sound are attacks that it withstands.
"""
import io
import math
from pathlib import Path
import random
import statistics
import sys
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import fight
import passes
from FightCheck import scene
from PassCheck import MS, START, capture, pack

ORDER = lambda block: bool((block + 1) & 2)  # default, small, small, default
EVERY = 7  # The recorder keeps one frame in seven, and every frame of 20 ms or more.


def launch(effect, pairs, rest=lambda i: 1.0):
    """An alternating launch as the recorder keeps it. effect(i, small): ms of the blended pass. rest: factor for everything else."""
    frames = []
    for i in range(480 * pairs):
        small = ORDER(i // 240)
        rows = [dict(r, ms=r["ms"] * rest(i)) for r in scene()]
        rows[2] = dict(rows[2], ms=effect(i, small), small=small)
        busy = sum(r["ms"] for r in rows)
        slow, at = busy >= 20, START + i * 16 * MS
        frames.append(pack(i + 1, rows, at, at + 15 * MS, passes.KEPT * (slow or (i + 1) % EVERY == 0) | passes.SLOW * slow, busy=busy))
    return passes.read_binary(capture(frames, every=EVERY))


def change(capture):
    rows = {x["name"].strip(): x for x in fight.alternate(capture)["rows"]}
    return rows["passes that can get small tiles"], rows["GPU time of a frame"]


class Wrong(unittest.TestCase):
    def test_slow_frames_do_not_count_more_than_others(self):
        # One frame in five is heavy. Small tiles save 2 % of each pass, which takes the heavy ones just below 20 ms.
        cost = lambda i, small: (16.5 if i % 5 == 0 else 4.0) * (.98 if small else 1)
        true = -.02 * (16.5 + 4 * 4) / 5
        own, whole = change(launch(cost, 4))
        self.assertAlmostEqual(whole["change"], true, 2)  # This row uses every frame.
        self.assertAlmostEqual(own["change"], true, 1, f"true change {true:.2f} ms, reported {own['change']:.2f} +- {2 * own['error']:.2f}")

    def test_tiles_without_any_effect_seldom_pass_for_a_result(self):
        # A fight that wanders for seconds and differs from frame to frame. The tiles change nothing. 45 seconds are the stated minimum.
        blank, found, runs = passes.read_binary(capture([pack(1, scene(), START, START)])).frames[0], 0, 300
        r, pass_ = random.Random(68), blank.rows()
        for _ in range(runs):
            frames, slowly, quickly = [], 0.0, 0.0
            for i in range(4 * 480):
                slowly = .998 * slowly + r.gauss(0, 1.5 * math.sqrt(1 - .998 ** 2))
                quickly = .8 * quickly + r.gauss(0, .5)
                ns = int(max(.5, 6 + slowly + quickly) * MS)
                kept = (i + 1) % EVERY == 0
                rows = [pass_[2]._replace(times=(0, 0, 1, 1 + ns), flags=passes.SMALL_TILES * ORDER(i // 240))] if kept else []
                frames.append(passes.Frame(blank.head._replace(ticket=i + 1, busy=ns + 9 * MS, flags=passes.KEPT * kept), rows=rows, psos=[]))
            own = fight.alternate(passes.Capture(frames, EVERY, 20000))["rows"][0]
            found += abs(own["change"]) > 2 * own["error"]
        self.assertLess(found / runs, .1, "share of launches without any effect whose change is larger than +-")

    def test_a_gpu_that_never_rests_is_named_as_the_reason(self):
        # 18 ms of GPU work in every frame, without a pause. macOS composites, so pictures appear in steps of 1/120 s.
        frames, step, ms = [], 25 / 3, 18
        for i in range(800):
            rows = scene(effect=1 if i < 400 else ms - 3.7)
            done = 4.7 * min(i + 1, 400) + ms * max(i + 1 - 400, 0)
            shown = math.ceil(done / step + .01) * step
            frames.append(pack(i + 1, rows, START + int((done - ms) * MS), START + int(shown * MS), busy=sum(r["ms"] for r in rows)))
        r = fight.analyse(passes.read_binary(capture(frames)), "t1:t401", "t401:t801")
        out = io.StringIO()
        fight.show(r, 9, lambda *a: print(*a, file=out))
        self.assertAlmostEqual(r["ranges"][1]["intervals"]["max_ms"], 25, 1)
        self.assertNotIn("not GPU cost", out.getvalue(), f"{r['late']}")


class Sound(unittest.TestCase):
    noise = staticmethod(lambda i, r=[random.Random(i).gauss(0, .5) for i in range(4000)]: r[i])

    def nothing(self, *a, **k):
        own, whole = change(launch(*a, **k))
        for x in (own, whole):
            self.assertLessEqual(abs(x["change"]), 2 * x["error"], x)

    def test_a_fight_that_starts_in_the_middle_is_no_result(self):
        for start in (240, 700, 1200):  # Each falls into a pair of blocks.
            self.nothing(lambda i, small: (9 if i >= start else 2) + self.noise(i), 4)

    def test_a_clock_that_drops_is_no_result(self):
        for start in (300, 700, 1300):
            slower = lambda i: 1.25 if i >= start else 1.0
            self.nothing(lambda i, small: (6 + self.noise(i)) * slower(i), 4, slower)

    def test_a_steady_drift_is_no_result(self):
        self.nothing(lambda i, small: 4 + i / 480 + self.noise(i), 4)

    def test_a_real_gain_is_found(self):
        own, _ = change(launch(lambda i, small: (6 + self.noise(i)) * (.9 if small else 1), 6))
        self.assertAlmostEqual(own["change"], -.6, 1)
        self.assertGreater(-own["change"], 2 * own["error"])


if __name__ == "__main__":
    unittest.main()
