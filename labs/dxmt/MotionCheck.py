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
import freezes  # noqa: E402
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


def pixels(solid=.005, effects=.06):
    """A scene that moves by these shares from one detailed frame to the next."""
    side = lambda i: 1 if i // 7 % 2 else -1
    return lambda i: [int(1500000 * (1 + solid * side(i))), int(400000 * (1 + effects * side(i)))]


def switched(n, change=lambda i, on: (0, 0), noise=1, **options):
    """A launch in blocks of 240 frames. change says by how many ms start and picture of a frame move, off or on."""
    rnd = random.Random(8)
    both = [(i * STEP + rnd.random() * noise, i * STEP + 40, change(i, bool((i // 240 + 1) & 2))) for i in range(n)]
    return motion.Motion(film([a + d[0] for a, _, d in both], [b + d[1] for _, b, d in both], covered=options.pop("covered", pixels()), **options))


class Beside(unittest.TestCase):
    def told(self, m, back={}):
        out, sides = [], motion.turns(m, back)
        for name in sides[0]:
            r = motion.table(name, sides[0][name], sides[1][name], ("off", "on"), out.append, True)
        return r, "\n".join(out)

    def test_a_younger_picture_is_found_and_nothing_else(self):
        r, text = self.told(switched(6000, lambda i, on: (8 * on, 0)))
        self.assertRegex(text, r"heavy play: \d+ s off, \d+ s on")
        self.assertRegex(r["words"]["Input delay"], r"^SHORTER: age, first GPU command to screen 39\.\d to 31\.\d")
        self.assertEqual([r["words"][k] for k in ("Speed", "Smoothness", "Gaps")], ["no clear difference"] * 3)
        self.assertAlmostEqual(r["rows"]["done"][1] - r["rows"]["done"][0], -0, 1)  # The GPU ran right after the start in both.

    def test_no_change_is_not_claimed(self):
        r, text = self.told(switched(6000))
        self.assertEqual(set(r["words"].values()), {"no clear difference"})
        self.assertNotIn("CAREFUL", text)

    def test_a_drift_of_the_scene_is_no_change(self):
        r, _ = self.told(switched(6000, lambda i, on: (0, i / 400)))  # The age grows by 15 ms over the launch.
        self.assertEqual(r["words"]["Input delay"], "no clear difference")

    def test_new_gaps_and_uneven_starts_are_named(self):
        r, _ = self.told(switched(6000, lambda i, on: (0, 14 if on and i % 100 == 99 else 0)))
        self.assertRegex(r["words"]["Gaps"], r"^MORE: gaps over 25 ms, each minute 0\.0 to (39|4\d)\.")
        r, _ = self.told(switched(6000, lambda i, on: (6 if on and i % 11 == 0 else 0, 0)))
        self.assertRegex(r["words"]["Smoothness"], r"^LESS SMOOTH: motion error.*late starts")

    def test_work_that_moves_in_front_of_the_first_command_is_no_gain(self):
        m = switched(6000, lambda i, on: (3 * on, 0), noise=.2)
        back = {i: h.begin - int((7 if (i // 240 + 1) & 2 else 4) * MS) for i, h in enumerate(m.heads)}
        self.assertRegex(self.told(m, back)[0]["words"]["Input delay"], "^MIXED: age.* the game's work before")

    def test_what_nobody_would_feel_is_not_named(self):
        r, _ = self.told(switched(6000, lambda i, on: (0, .3 * on), noise=.05))
        self.assertLessEqual(r["rows"]["age"][4], motion.SURE / 3)  # Real, but tiny
        self.assertEqual(r["words"]["Input delay"], "no clear difference")

    def test_the_frames_right_after_a_switch_are_left_out(self):
        r, _ = self.told(switched(6000, lambda i, on: (0, 30 * (on and i % 240 < 55 and i % 5 == 0))))
        self.assertEqual(set(r["words"].values()), {"no clear difference"})

    def test_a_pair_needs_the_same_kind_of_scene(self):
        fight, walk = pixels(), pixels(.005, .004)
        m = switched(2400, covered=lambda i: (fight if i // 240 % 2 else walk)(i))
        self.assertEqual([dict(side) for side in motion.turns(m, {})], [{}, {}])

    def test_a_short_launch_claims_nothing(self):
        r, text = self.told(switched(2400, lambda i, on: (8 * on, 0)))
        self.assertEqual(r["words"], {})
        self.assertIn("Too little play", text)

    def test_scenes_are_told_by_what_moves_and_not_by_speed(self):
        for (solid, effects), want in (((0, 0), "standing"), ((.005, .004), "walking"), ((.005, .06), "heavy play")):
            for ms in (5, 20):
                m = motion.Motion(film(even(350), covered=pixels(solid, effects), scene=[row(2000, 1000, ms, 100, shader=1), SCENE[1]]))
                self.assertEqual(motion.scene(m, range(350)), want)
        self.assertIsNone(motion.scene(m, range(20)))
        for ms, want in ((5, "the rest"), (20, "heavy play")):
            self.assertEqual(motion.scene(motion.Motion(film(even(350), scene=[row(2000, 1000, ms, 100)])), range(350)), want)


def shown(n, slow=range(0), wait=1.3, starts=None):
    """Pictures as macOS shows them: at once, or 13 ms later for three of four frames in some places."""
    return [s + 13 + wait + (13 if i in slow and i % 4 else 0) for i, s in enumerate(starts or even(n))]


class Aside(unittest.TestCase):
    def test_a_brightness_ramp_is_found_by_the_way_to_the_screen(self):
        ramp = range(1000, 1000 + 2000 // STEP)
        m = motion.Motion(film(even(2000), shown(2000, ramp), covered=pixels()))
        (a, b), = m.ramps()
        self.assertLessEqual(abs(a - ramp[0]) + abs(b - ramp[-1]), 2)
        out = motion.aside(m, None)
        times, seconds, gaps = motion.left_out(m, out)["ramps"]
        self.assertEqual((times, round(seconds)), (1, 2))
        self.assertGreater(gaps, 20)
        blocks = [v for v, _ in m.blocks()]
        rate = lambda **o: motion.sums(motion.grouped(m, blocks, {}, **o)["heavy play"])["gap25"]
        self.assertGreater(rate(), 60)
        self.assertEqual(rate(out_of=out), 0)

    def test_what_is_no_ramp_stays_in(self):
        self.assertEqual(motion.Motion(film(even(2000), shown(2000, range(1000, 1030)))).ramps(), [])  # Half a second
        self.assertEqual(motion.Motion(film(even(2000), shown(2000, range(800, 1300)))).ramps(), [])  # 7.5 s: something else is wrong, and it must show.
        self.assertEqual(motion.Motion(film(even(2000), shown(2000, range(900, 1030), wait=14))).ramps(), [])  # Never the short way
        self.assertEqual(motion.Motion(film(even(300), [None] * 300)).ramps(), [])

    def test_only_what_is_left_makes_a_run(self):
        self.assertEqual(motion.rest(range(10), {0: "loads", 4: "ramps", 5: "ramps"}), [[1, 2, 3], [6, 7, 8, 9]])
        self.assertEqual(motion.rest(range(3), dict.fromkeys(range(3), "loads")), [])

    def test_a_ramp_takes_its_whole_pair_out(self):
        n = 6000
        plain = switched(n)
        for places, lost in ((range(0), 0), (range(2500, 2550), 1)):
            sides = motion.turns(plain, {}, out_of=dict.fromkeys(places, "ramps"))
            self.assertEqual([len(s["heavy play"]) for s in sides], [n // 480 - lost] * 2)

    def load(self, folder, reads, freeze=0, after=0, gpu=True):
        """A launch in which frame 1000 takes freeze ms longer and the next ones after ms, while the disk reads that many MiB."""
        starts = [0]
        for i in range(1, 2000):
            starts.append(starts[-1] + STEP + (freeze if i == 1000 else after if 1000 < i <= 1100 else 0))
        path = folder / f"Passes-{reads}-{freeze}-{after}.bin"
        frames = [pack(i + 1, SCENE, int(START + (a + 1) * MS), int(START + (a + 40) * MS), flags=0) for i, a in enumerate(starts)]
        path.write_bytes(capture(frames, every=7))
        notes = b""
        for i, a in enumerate(starts):
            at = START + (a + 1) * MS + 300  # The other recorder looks at the clock a moment later.
            notes += freezes.NOTE.pack(freezes.FRAME, 0, 1, i + 1, at, 0, 0, 0, 0, 0, 0, 0, (reads if i >= 1000 else 0) << 20)
            notes += freezes.NOTE.pack(freezes.FRAME_GPU, 0, 1, i + 1, at, 0, 0, 0, 0, 4000, 0, 0, 0) if gpu else b""
        path.with_name(path.name.replace("Passes", "Stalls")).write_bytes(freezes.FILE.pack(freezes.MAGIC, 2, freezes.NOTE.size, 0, 0, *(0,) * 5) + notes)
        m = motion.Motion(motion.longest(path))
        return path, m, motion.loads(path, m)

    def test_a_load_needs_the_disk_or_new_memory(self):
        with tempfile.TemporaryDirectory(prefix="motion-check-") as folder:
            folder = Path(folder)
            _, m, found = self.load(folder, 60, 200)
            (a, b), = found
            self.assertTrue(a < 1000 <= b and b - a < 80, (a, b))
            self.assertEqual(motion.left_out(m, motion.aside(m, found))["loads"][::2], (1, 1))
            self.assertEqual(self.load(folder, 0, 200)[2], [])  # A freeze. Nothing was read, so it stays in.
            self.assertEqual(self.load(folder, 60, 0)[2], [])  # Textures for the next hill
            self.assertEqual(len(self.load(folder, 120, 0)[2]), 1)
            self.assertEqual(len(self.load(folder, 120, 0, gpu=False)[2]), 1)
            (a, b), = self.load(folder, 120, 200, 15)[2]  # 1.5 s at half the pace, although the GPU has time
            self.assertTrue(1080 <= b <= 1130, b)
            path = folder / "Passes-alone.bin"
            path.write_bytes((folder / "Passes-0-200-0.bin").read_bytes())
            self.assertIsNone(motion.loads(path, m))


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

    def test_the_return_of_present_comes_from_the_other_file(self):
        path = self.save([pack(i + 1, SCENE, START + i * STEP * MS, START + (i * STEP + 40) * MS) for i in range(50)])
        heads = motion.longest(path).frames
        call = lambda i, a, b, kind="api_present": freezes.NOTE.pack(freezes.CALL, freezes.KINDS.index(kind), 1, i, START + int((i * STEP + a) * MS), START + int((i * STEP + b) * MS), *(0,) * 7)
        self.assertEqual(motion.returned(path, [f.head for f in heads]), {})
        # Around the request of the first, not around that of the second, and of another kind around the third.
        notes = call(10, -2, 6) + call(20, 1, 9) + call(30, -2, 6, "encode") + b"cut"
        (self.top / "Stalls-x.bin").write_bytes(freezes.FILE.pack(freezes.MAGIC, 2, freezes.NOTE.size, 0, 0, *(0,) * 5) + notes)
        self.assertEqual(motion.returned(path, [f.head for f in heads]), {11: START + (10 * STEP + 6) * MS})

    def test_two_launches_side_by_side(self):
        def launch(name, age, draws, seed):
            rnd = random.Random(seed)
            scene = [row(2000, 1000, 9, draws, shader=1), SCENE[1]]
            return self.save([pack(i + 1, scene, int(START + (i * STEP + 1 + rnd.random()) * MS), START + (i * STEP + age) * MS, flags=passes.KEPT if i % 7 == 6 else 0,
                                   covered=pixels()(i) if i % 7 == 6 else None) for i in range(5000)], f"Passes-{name}.bin")
        old, new = launch("old", 40, 100, 1), launch("new", 31, 100, 2)
        got = self.run_it(new, "--before", old, "--json", self.top / "pair.json")
        self.assertEqual((got.returncode, got.stderr), (0, ""))
        self.assertRegex(got.stdout, r"Input delay SHORTER: age, first GPU command to screen \d\d\.\d to 3\d\.\d")
        self.assertIn("Speed       no clear difference", got.stdout)
        self.assertNotIn("CAREFUL", got.stdout)
        self.assertNotIn("all heavy play", got.stdout)
        self.assertIn("Brightness ramps of macOS:  0 times, 0 s, 0 gaps over 25 ms before, 0 times, 0 s, 0 gaps over 25 ms now", got.stdout)
        self.assertIn("Loads are still inside. To find them, both launches need --option stalls.", got.stdout)
        self.assertEqual(json.loads((self.top / "pair.json").read_text())["left_out"], dict(before=dict(ramps=[0, 0, 0]), now=dict(ramps=[0, 0, 0])))
        self.assertEqual(json.loads((self.top / "pair.json").read_text())["heavy play"]["words"]["Speed"], "no clear difference")
        got = self.run_it(launch("other", 40, 200, 3), "--before", old, "--range", "boss=5:60", "--before-range", "boss=3:58")
        self.assertRegex(got.stdout, r"\nboss: 5\d s before, 5\d s now\n")
        self.assertIn("CAREFUL     Not the same scene: draws of a frame 150 and 250.", got.stdout)
        for wrong in (["--turns", "--before", old], ["--before-range", "a=1:2"], ["--before", old, "--range", "a=1:2"], ["--before", old, "--range", "a=1:2", "--before-range", "b=1:2"]):
            self.assertEqual(self.run_it(new, *wrong).returncode, 2, wrong)
        got = self.run_it(new, "--turns")
        self.assertEqual((got.returncode, got.stdout.count("no clear difference")), (0, 4))
        self.assertIn("Brightness ramps of macOS:  0 times, 0 s, 0 gaps over 25 ms\n", got.stdout)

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
