#!/usr/bin/env python3
"""Checks motion.py with invented recordings."""
import contextlib
import io
import json
import math
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import motion  # noqa: E402
import passes  # noqa: E402
from PassCheck import MS, START, capture, pack, row  # noqa: E402

STEP = 15
SCENE = [row(2000, 1000, 9, 100, shader=1), row(2000, 1000, 3, 50, shader=2, blended=50)]  # Solid things and effects


def film(starts, pictures=None, every=7, covered=None, slow=(), scene=SCENE):
    """A recording. starts and pictures are ms. covered(i) gives the pixels of both rows. slow: places kept for being slow."""
    pictures = [s + 40 for s in starts] if pictures is None else pictures
    frames = []
    for i, (a, b) in enumerate(zip(starts, pictures)):
        kept = (i + 1) % every == 0 or i in slow
        frames.append(pack(i + 1, scene, int(START + (a + 1) * MS), int(START + b * MS) if b else 0, flags=passes.KEPT if kept else 0,
                           covered=covered(i) if covered and kept else None))
    return passes.read_binary(capture(frames, every=every))


def even(n, step=STEP):
    return [i * step for i in range(n)]


def moved(places, by, n):
    """Even starts, but these ones come late. The pictures stay even."""
    return [i * STEP + (by if i in places else 0) for i in range(n)]


def told(m, runs=None):
    out = []
    r = m.describe(runs or [range(len(m.heads))])
    motion.words(r, m.counted, out.append)
    motion.numbers(r, out.append)
    return r, "\n".join(out)


class Starts(unittest.TestCase):
    def test_even_play_is_called_even(self):
        r, text = told(motion.Motion(film(even(1000))))
        self.assertEqual((r["late"], r["slower"], r["far_off"], r["long"]), (0, 0, 0, 0))
        self.assertAlmostEqual(r["fps"], 1000 / STEP, 3)
        self.assertEqual(r["age"], dict(p50=40, p95=40))
        self.assertIn("Starts   Even. 0.0 %", text)
        self.assertNotIn("Pictures", text)

    def test_a_late_start_that_is_made_up_shows_in_the_motion_only(self):
        late = set(range(10, 990, 11))
        r, text = told(motion.Motion(film(moved(late, 5, 1000), [i * STEP + 40 for i in range(1000)])))
        self.assertAlmostEqual(r["late"], len(late) / 999)
        self.assertAlmostEqual(r["late_ms"], 5)
        self.assertEqual(r["step"]["p99"], STEP)  # The pictures come evenly, so no list of long steps shows it.
        self.assertAlmostEqual(r["off"]["p95"], 5)
        self.assertEqual((r["far_offs"], r["far_off_at_late"]), (2 * len(late),) * 2)
        self.assertIn("Starts   UNEVEN. 9.0 %", text)
        self.assertIn("in steps of 11 frames. This stretch was too steady to tell", text)  # 11 frames always took 165 ms.
        self.assertNotIn("Pictures", text)

    def test_a_game_that_gets_slower_did_not_start_late(self):
        starts = even(300)
        for step in [22] * 40 + [STEP] * 300:  # A dearer scene for a while
            starts.append(starts[-1] + step)
        m = motion.Motion(film(starts))
        r, _ = told(m)
        self.assertLess(r["late"], 1.5 / len(starts))  # The one frame at which the pace changes back can look late.
        self.assertGreater(r["slower"], 0)
        # One slow frame after which everything goes on as before: nobody made up for it.
        m = motion.Motion(film([s + (15 if i > 100 else 0) for i, s in enumerate(even(300))]))
        self.assertEqual([x for x in m.late if x], [(15, False)])
        # The same frame, and the next two win it back.
        m = motion.Motion(film([s + {100: 15, 101: 8}.get(i, 0) for i, s in enumerate(even(300))]))
        self.assertEqual([x for x in m.late if x], [(15, True)])

    def test_steps_that_take_turns_are_uneven(self):
        starts = [0]
        for i in range(600):
            starts.append(starts[-1] + (10, 20)[i % 2])
        r, _ = told(motion.Motion(film(starts)))  # The true pace is 15 ms. Neither 10 nor 20 is usual.
        self.assertAlmostEqual(r["late"], .5, 1)
        self.assertEqual((r["late_ms"], r["slower"]), (5, 0))

    def test_a_lost_frame_is_a_gap_and_no_step(self):
        c = film(even(200))
        del c.frames[100]
        m = motion.Motion(c)
        self.assertIsNone(m.steps[100])
        self.assertFalse([x for x in m.late if x])

    def test_frames_kept_because_they_were_slow_do_not_accuse_the_recorder(self):
        rnd = random.Random(4)
        late = {i for i in range(10, 2990) if rnd.random() < .06}
        starts, pictures = moved(late, 5, 3000), [i * STEP + 40 for i in range(3000)]
        r, text = told(motion.Motion(film(starts, pictures, slow={i - 1 for i in late})))
        self.assertLess(abs(r["sampled"]["sigma"]), 3)
        self.assertNotIn("CAREFUL", text)
        # Details that really cost the next frame its start.
        r, text = told(motion.Motion(film(moved(set(range(7, 2990, 7)), 5, 3000), pictures)))
        self.assertGreater(r["sampled"]["after"], .9)
        self.assertIn("CAREFUL", text)

    def test_pictures_can_be_uneven_although_the_game_is_not(self):
        rnd = random.Random(5)
        r, text = told(motion.Motion(film(even(1000), [i * STEP + 40 + (7 if rnd.random() < .06 else 0) for i in range(1000)])))
        self.assertEqual(r["late"], 0)
        self.assertIn("Starts   Even", text)
        self.assertIn("Pictures UNEVEN", text)

    def test_long_steps_are_slow_frames_or_freezes(self):
        r, text = told(motion.Motion(film([s + (15 if i > 100 else 0) for i, s in enumerate(even(400))])))
        self.assertEqual((r["long"], r["very_long"]), (1, 0))
        self.assertIn("slow frames, not freezes", text)
        r, text = told(motion.Motion(film([s + (90 if i > 100 else 0) for i, s in enumerate(even(400))])))
        self.assertEqual((r["long"], r["very_long"], r["worst"]), (1, 1, 105))
        self.assertIn("freezes.py", text)


class Beats(unittest.TestCase):
    def pace(self, n):
        """Starts of a game whose pace changes, so that frames and milliseconds can be told apart."""
        at = [0.0]
        for i in range(n - 1):
            at.append(at[-1] + 14 + 3 * math.sin(i / 57) + 2 * math.sin(i / 23))
        return at

    def result(self, late, starts):
        m = motion.Motion(film([s + (5 if i in late else 0) for i, s in enumerate(starts)], [s + 40 for s in starts]))
        return told(m)

    def test_something_that_counts_frames(self):
        rnd, starts = random.Random(1), self.pace(4000)
        r, text = self.result({i for i in range(20, 3980, 16) if rnd.random() < .7}, starts)
        self.assertEqual(r["cycle"]["frames"], 16)
        self.assertLess(r["cycle"]["chance"], .01)
        self.assertGreater(r["cycle"]["strength"], 2 * r["cycle"]["clock"])
        self.assertIn("in steps of 16 frames", text)
        self.assertIn("not a clock or the network", text)

    def test_a_clock_is_not_taken_for_frames(self):
        starts, late, due = self.pace(4000), set(), 300
        for i, s in enumerate(starts):
            if s >= due:
                late.add(i)
                due += 230
        r, text = self.result(late, starts)
        self.assertGreater(r["cycle"]["clock"], r["cycle"]["strength"])
        self.assertNotIn("not a clock or the network", text)

    def test_luck_is_no_beat(self):
        rnd = random.Random(2)
        r, text = self.result({i for i in range(20, 3980) if rnd.random() < .06}, self.pace(4000))
        self.assertGreater(r["cycle"]["chance"], .01)
        self.assertNotIn("follow the frame count", text)

    def test_too_few_are_not_searched(self):
        self.assertIsNone(self.result(set(range(100, 900, 80)), self.pace(1000))[0]["cycle"])


class World(unittest.TestCase):
    def play(self, stop=range(0), solid=.005, effects=.06, jump=(), n=1000, slow=()):
        """Pixels that wander by these shares from one detailed frame to the next, except in stop."""
        rnd, at, now = random.Random(7), {}, [1500000, 400000]
        for i in range(n):
            if i not in stop and (i + 1) % 7 == 0:
                side = 1 if i // 7 % 2 else -1  # Taking turns, so that two samples are never alike by luck.
                now = [int(1500000 * (1 + solid * side * rnd.uniform(.5, 1))), int(400000 * (1 + effects * side * rnd.uniform(.5, 1)))]
            if i in jump:
                now = [100000, 0]
            at[i] = list(now)
        return motion.Motion(film(even(n), covered=lambda i: at[i], slow=slow))

    def test_a_fight_that_stands_still(self):
        m = self.play(range(500, 545))
        r, text = told(m)
        found, = r["still"]
        self.assertEqual(found["kind"], "fight")
        self.assertTrue(found["seconds"] <= 45 * STEP / 1000 + .11 and found["at_most"] >= 45 * STEP / 1000 - .01, found)
        self.assertIn("STOOD STILL once in the middle of a fight", text)
        self.assertAlmostEqual(found["fps"], 1000 / STEP, 1)
        self.assertFalse(told(m, [range(0, 400)])[0]["still"])  # Only the stretch that was asked for

    def test_a_player_who_stops_is_no_waiting_game(self):
        r, text = told(self.play(range(500, 545), effects=.004))  # Walking through a place without a fight
        self.assertEqual([s["kind"] for s in r["still"]], ["calm"])
        self.assertIn("Never stood still in the middle of a fight", text)
        self.assertIn("The player may simply have stood still", text)
        r, _ = told(self.play(range(200, 900)))
        self.assertNotIn("fight", [s["kind"] for s in r["still"]][1:])

    def test_a_menu_is_no_waiting_game(self):
        r, text = told(self.play(range(507, 560), jump=range(500, 560)))
        self.assertEqual([s["kind"] for s in r["still"]], ["screen"])
        self.assertIn("Never stood still in the middle of a fight", text)

    def test_neighbours_kept_for_being_slow_are_no_standstill(self):
        self.assertFalse(told(self.play(slow=range(500, 545)))[0]["still"])

    def test_a_lost_sample_leaves_a_hole_and_not_a_longer_step(self):
        c = film(even(300), covered=lambda i: [1000 + i, 1000])
        pairs = [(c.frames[a].head.ticket, c.frames[b].head.ticket) for a, b, *_ in motion.changes(c)]
        self.assertEqual(pairs, [(t, t + 7) for t in range(7, 288, 7)])
        del c.frames[69]  # Ticket 70
        self.assertEqual([(c.frames[a].head.ticket, c.frames[b].head.ticket) for a, b, *_ in motion.changes(c)], [x for x in pairs if 70 not in x])

    def test_without_pixels_nobody_knows(self):
        r, text = told(motion.Motion(film(even(500))))
        self.assertIn("World    Not known", text)
        self.assertFalse(r["still"])


class Command(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="motion-check-")
        self.addCleanup(folder.cleanup)
        self.top = Path(folder.name)

    def run_it(self, *args):
        return subprocess.run([sys.executable, "-IB", str(HERE / "motion.py"), *map(str, args)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)

    def save(self, frames, name="Passes-x.bin"):
        path = self.top / name
        path.write_bytes(capture(frames, every=7))
        return path

    def test_heavy_play_ranges_timeline_and_json(self):
        scene = lambda i: SCENE if i >= 700 else [row(2000, 1000, 5, 100)]
        path = self.save([pack(i + 1, scene(i), START + (i * STEP + 1) * MS, START + (i * STEP + 40) * MS, flags=0 if i % 7 else passes.KEPT) for i in range(1400)])
        got = self.run_it(path, "--range", "calm=1:8", "--heavy", "11", "--timeline", "--json", self.top / "out.json")
        self.assertEqual((got.returncode, got.stderr), (0, ""))
        self.assertIn("\ncalm\n", got.stdout)
        self.assertIn("all heavy play, 2 blocks of 5 s", got.stdout)
        self.assertEqual(got.stdout.count("World    Not known"), 3)
        numbers = json.loads((self.top / "out.json").read_text())
        self.assertAlmostEqual(numbers["calm"]["gpu_ms"], 5)
        self.assertEqual(len(numbers), 3)
        self.assertNotIn(str(self.top), got.stdout)

    def test_a_hidden_window_and_a_short_range_are_said(self):
        path = self.save([pack(i + 1, SCENE, START + (i * STEP + 1) * MS, 0, flags=0) for i in range(700)])
        got = self.run_it(path, "--range", "0:9", "--range", "0:0.2", "--timeline")
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn("The window was hidden", got.stdout)
        self.assertEqual(got.stdout.count("Fewer than 60 frames"), 3)
        self.assertIn("loading or hidden", got.stdout)

    def test_bad_files_and_ranges_end_with_one_line(self):
        (self.top / "Passes-bad.bin").write_bytes(b"x" * 200)
        for args in ((self.top / "Passes-bad.bin",), (self.save([pack(1, SCENE, START, START + MS)]), "--range", "5:4")):
            got = self.run_it(*args)
            self.assertEqual(got.returncode, 1)
            self.assertRegex(got.stderr, r"^motion\.py: [^\n]+\n$")

    def test_the_game_is_read_and_not_its_patcher(self):
        self.save([pack(i + 1, SCENE, START + i * STEP * MS, START + (i * STEP + 40) * MS) for i in range(5)], "Passes-x.bin")
        self.save([pack(i + 1, SCENE, START + i * STEP * MS, START + (i * STEP + 40) * MS) for i in range(90)], "Passes-x.bin.1")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(len(motion.longest(self.top / "Passes-x.bin").frames), 90)


if __name__ == "__main__":
    unittest.main()
