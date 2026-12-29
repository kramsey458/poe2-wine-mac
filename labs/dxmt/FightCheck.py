"""Synthetic checks for fight.py. Every scene and time below is invented."""
import io
import json
import math
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import fight
import passes
from PassCheck import MS, START, capture, pack, row

DEPTH = 252
ORDER = "10011010100101100110101010100110"  # Halves of 12 frames that get small tiles, from the first present on.
SHADOW, SCENE, LARGE, SMALL, FILTER = "D32F", "RGBA8/D32F", "RGBA16F/D32F", "500x500 RGBA16F", "#"


def scene(shadow=1, draws=100, effect=1.0, effects=20, small=0.0, slower=1.0, more=0):
    """One invented frame: shadows, scene, blended effects and three screen filters."""
    s = slower
    out = [row(1000, 1000, .5 * s, 10, color=0, depth=DEPTH) for _ in range(shadow)]
    out += [row(2000, 1000, .02 * draws * s, draws, depth=DEPTH, load=0),
            row(2000, 1000, effect * s, effects, color=115, depth=DEPTH, load=17, blended=effects, shader=5)]
    if small:
        out.append(row(500, 500, small * s, 8, color=115, depth=DEPTH, load=16, blended=8, shader=6))
    out += [row(2000, 1000, .4 * s, 1, shader=11 + i, color=70 + 10 * i) for i in range(3)]
    return out + [row(2000, 1000, .1, 1, shader=20 + i, color=90, load=1, overlap=0) for i in range(more)]


def recording(quiet, fighting, n=400, every=1, gap=20, covered=lambda i, rows: None):
    """Quiet frames, then a fight. Both take the scene of frame i. covered: samples of each pass, if counted."""
    frames = [pack(i + 1, quiet(i), START + i * gap * MS, START + (i * gap + 15) * MS, covered=covered(i, quiet(i))) for i in range(n)]
    for i in range(n):
        at = START + (n + i) * gap * MS
        rows = fighting(i)
        slow = sum(r["ms"] for r in rows) >= 20
        kept = slow or (n + i) % every == 0
        frames.append(pack(n + i + 1, rows, at, at + 15 * MS, passes.KEPT * kept | passes.SLOW * slow, busy=sum(r["ms"] for r in rows),
                           covered=covered(n + i, rows)))
    c = passes.read_binary(capture(frames, every=every))
    c.name = "Passes-invented.bin"
    return c, f"t1:t{n + 1}", f"t{n + 1}:t{2 * n + 1}"


def find(r, text, kind=None):
    return next(x for x in r["rows"] if text in x["name"] and (kind is None or x["kind"] == kind))


def spike(i, n=400):
    """0 for most frames, 1 for the worst 3 to 7 %, 2 for the worst 2 %."""
    place = i * 37 % n / n
    return 2 if place >= .98 else 1 if place >= .92 else 0


class FightCheck(unittest.TestCase):
    def test_the_tail_is_read_and_not_the_mean(self):
        c, quiet, fights = recording(lambda i: scene(), lambda i: scene(effect=(1.5, 5, 9)[spike(i)]))
        r = fight.analyse(c, quiet, fights)
        for got, want in zip(r["gpu_ms"], (4.7, 5.2, 8.7, 12.7)):
            self.assertAlmostEqual(got, want, 3)
        x = find(r, LARGE)
        self.assertEqual(x["kind"], "effects")
        for got, want in zip(x["growth"], (.5, 4, 8)):
            self.assertAlmostEqual(got, want, 4)
        self.assertAlmostEqual(x["causes"][1]["rest"], 4, 4)  # The same draws cost more.
        self.assertEqual(r["targets"][0]["kind"], "effects")
        self.assertAlmostEqual(r["targets"][0]["ms"][2], 8, 4)
        for v in r["clock"]:
            self.assertAlmostEqual(v, 1, 9)

    def test_every_cause_lands_in_its_column_and_the_sum_is_exact(self):
        c, quiet, fights = recording(lambda i: scene(), lambda i: scene(shadow=3, draws=200, effect=3, small=1.5))
        r = fight.analyse(c, quiet, fights)
        at = lambda text, kind=None: find(r, text, kind)["causes"][1]
        self.assertAlmostEqual(at("1000x1000", "depth")["passes"], 1.0, 5)
        self.assertAlmostEqual(at("RGBA8/D32F", "scene")["draws"], 2.0, 5)
        self.assertAlmostEqual(at("2000x1000 RGBA16F")["rest"], 2.0, 5)
        self.assertAlmostEqual(at("500x500", "small effects")["passes"], 1.5, 5)
        for x in r["rows"]:
            for i in range(3):
                self.assertAlmostEqual(sum(x["causes"][i].values()), x["growth"][i], 6)
        self.assertAlmostEqual(sum(x["growth"][1] for x in r["rows"]), r["gpu_ms"][2] - r["gpu_ms"][0], 5)
        self.assertEqual([t["kind"] for t in r["targets"]][:4], ["effects", "scene", "small effects", "depth"])
        self.assertAlmostEqual(sum(t["ms"][1] for t in r["targets"]), 6.5, 4)

    def test_a_slower_clock_is_not_blamed_on_effects(self):
        c, quiet, fights = recording(lambda i: scene(), lambda i: scene(slower=1.25))
        r = fight.analyse(c, quiet, fights)
        self.assertAlmostEqual(r["clock"][1], 1.25, 4)
        self.assertEqual([t["kind"] for t in r["targets"]], ["clock"])
        self.assertAlmostEqual(r["targets"][0]["ms"][1], 4.7 * .25, 3)
        # A dearer effect at the same time keeps its own part.
        c, quiet, fights = recording(lambda i: scene(), lambda i: scene(slower=1.25, effect=3))
        r = fight.analyse(c, quiet, fights)
        x = find(r, LARGE)["causes"][1]
        self.assertGreater(x["rest"], 1.9)
        self.assertEqual(r["targets"][0]["kind"], "effects")

    def test_without_fixed_work_the_clock_is_not_guessed(self):
        plain = lambda **k: scene(**k)[:-3]
        c, quiet, fights = recording(lambda i: plain(), lambda i: plain(slower=1.5))
        r = fight.analyse(c, quiet, fights)
        self.assertEqual((r["clock"], r["fixed_ms"]), ([1.0] * 3, [0.0] * 3))
        out = io.StringIO()
        fight.show(r, 9, lambda *a: print(*a, file=out))
        self.assertIn("Too few passes with unchanged work", out.getvalue())

    def test_frames_kept_for_being_slow_do_not_count_twice(self):
        # One in twelve frames is slow and always kept. The others are kept one time in seven.
        def fighting(i):
            return scene(effect=17 if i % 12 == 5 else 14 if i % 4 == 1 else 2)
        c, quiet, fights = recording(lambda i: scene(), fighting, 840, 7)
        frames = passes.pick(c, fights)
        picked, gpu, part = fight.band(frames, 0, 1)
        self.assertAlmostEqual(sum(w for _, w in picked), 1)
        slow = sum(w for f, w in picked if f.head.flags & passes.SLOW)
        self.assertAlmostEqual(slow, sum(bool(f.head.flags & passes.SLOW) for f in part) / len(part), 6)
        self.assertGreater(sum(bool(f.head.flags & passes.SLOW) for f, _ in picked) / len(picked), 2 * slow)
        self.assertAlmostEqual(sum(w * f.head.busy for f, w in picked) / 1e6, gpu, 0)

    def test_counts_that_explain_the_time_are_told_from_layers(self):
        def by_draws(i):
            n = 20 + i * 7 % 60
            return scene(effects=n, effect=n / 20)
        c, quiet, fights = recording(lambda i: scene(), by_draws)
        r = fight.analyse(c, quiet, fights)
        self.assertGreater(next(f["r2"] for f in r["fits"] if LARGE in f["name"]), .99)
        self.assertGreater(find(r, LARGE)["causes"][1]["draws"], 2)
        c, quiet, fights = recording(lambda i: scene(), lambda i: scene(effect=1 + i * 7 % 60 / 20))
        r = fight.analyse(c, quiet, fights)
        self.assertLess(next(f["r2"] for f in r["fits"] if LARGE in f["name"]), .05)
        out = io.StringIO()
        fight.show(r, 9, lambda *a: print(*a, file=out))
        self.assertIn("layers and covered pixels", out.getvalue())

    def test_pixel_counts_separate_layers_from_dearer_pixels(self):
        # Two million pixels in the pass. The fight draws over it three times as often and each pixel costs twice as much.
        def covered(i, rows):
            return [6_000_000 if i >= 400 and r["shader"] == 5 else 2_000_000 for r in rows]
        c, quiet, fights = recording(lambda i: scene(), lambda i: scene(effect=6), covered=covered)
        r = fight.analyse(c, quiet, fights)
        self.assertTrue(r["counted"])
        x = find(r, LARGE)
        self.assertEqual([round(w["covered"] / w["pixels"], 9) for w in x["work"]], [1, 3, 3, 3])
        for v in x["coverage"]:
            self.assertAlmostEqual(v["more"] / v["dearer"], math.log(3) / math.log(2), 6)
            self.assertAlmostEqual(sum(v.values()), 5, 4)
        self.assertEqual([round(v) for v in next(s for s in r["shaders"] if s["shader"] == "00000005")["covered"]], [2_000_000] + [6_000_000] * 3)
        out = io.StringIO()
        fight.show(r, 9, lambda *a: print(*a, file=out))
        self.assertRegex(out.getvalue(), r"1\.00   3\.00   3\.00   3\.00 \|       0\.50   1\.00 \|")
        self.assertRegex(out.getvalue(), r"2000     6000     6000     6000 \| 00000005")
        # Two more passes on the same targets add their layers. They do not dilute them.
        again = lambda **k: scene(**k) + 2 * [scene(**k)[2]]
        c, quiet, fights = recording(lambda i: again(), lambda i: again(effect=6), covered=covered)
        self.assertEqual([round(fight.layers(w), 9) for w in find(fight.analyse(c, quiet, fights), LARGE)["work"]], [3, 9, 9, 9])
        # A few frames without counts are left out. They must neither hide the others nor count as empty.
        c, quiet, fights = recording(lambda i: scene(), lambda i: scene(effect=6), covered=lambda i, rows: covered(i, rows) if i % 9 else None)
        r = fight.analyse(c, quiet, fights)
        self.assertTrue(r["counted"] and r["without"] > 0)
        self.assertEqual([round(w["covered"] / w["pixels"], 9) for w in find(r, LARGE)["work"]], [1, 3, 3, 3])
        out = io.StringIO()
        fight.show(r, 9, lambda *a: print(*a, file=out))
        self.assertRegex(out.getvalue(), r"\d+ detailed frames have no counts")
        # Without the counts of every third frame the rest may be another kind of frame, so none are used.
        c, quiet, fights = recording(lambda i: scene(), lambda i: scene(effect=6), covered=lambda i, rows: covered(i, rows) if i % 3 else None)
        r = fight.analyse(c, quiet, fights)
        self.assertFalse(r["counted"])
        self.assertTrue(all(v is None for x in r["rows"] for v in x["coverage"]))
        self.assertAlmostEqual(find(r, LARGE)["causes"][1]["rest"], 5, 4)

    def test_time_without_a_pass_has_its_own_target(self):
        c, quiet, fights = recording(lambda i: scene(), lambda i: scene())
        frames = passes.pick(c, fights)
        for f in frames:  # 2 ms in which nothing of this frame ran
            f.head = f.head._replace(busy=f.head.busy + 2 * MS)
        r = fight.analyse(c, quiet, fights)
        self.assertEqual([t["kind"] for t in r["targets"]], ["gaps"])
        self.assertAlmostEqual(r["targets"][0]["ms"][1], 2, 4)
        # If the frame before still ran then, it is no gap.
        for f in frames:
            f.head = f.head._replace(first=f.head.first - 2 * MS)
        ends = {f.head.ticket - 1: f.head.first + 2 * MS for f in frames}
        gap, shared = fight.outside([(f, 1 / len(frames)) for f in frames], ends)
        self.assertAlmostEqual(gap, 2, 4)
        self.assertAlmostEqual(shared, 2, 4)

    def test_long_intervals_without_gpu_work_are_named(self):
        frames, at = [], START
        for i in range(1, 801):
            at += (60 if i > 400 and i % 25 == 0 else 10) * MS
            frames.append(pack(i, scene(effect=1 if i <= 400 else 2), at, at + 15 * MS))
        c = passes.read_binary(capture(frames))
        r = fight.analyse(c, "t1:t401", "t401:t801")
        self.assertEqual((r["late"]["frames"], r["late"]["longest_ms"], r["late"]["filled"]), (19, 60, 0))
        out = io.StringIO()
        fight.show(r, 9, lambda *a: print(*a, file=out))
        self.assertIn("not GPU cost", out.getvalue())

    def steps(self, ms, late=()):
        """400 quiet frames, then frames of so much GPU work without a pause, shown in steps of 1/120 s. late: frames that wait longer for the display."""
        frames, step, wait = [], 25 / 3, 0
        for i in range(800):
            rows, wait = scene(effect=1 if i < 400 else ms - 3.7), wait + 30 * (i in late)
            done = 4.7 * min(i + 1, 400) + ms * max(i + 1 - 400, 0)
            shown = START + int((math.ceil(done / step + .01) * step + wait) * MS)
            frames.append(pack(i + 1, rows, START + int((done - ms) * MS), shown, busy=sum(r["ms"] for r in rows)))
        r, out = fight.analyse(passes.read_binary(capture(frames)), "t1:t401", "t401:t801"), io.StringIO()
        fight.show(r, 9, lambda *a: print(*a, file=out))
        return r, out.getvalue()

    def test_a_gpu_that_never_rests_is_the_reason_whatever_the_display_steps(self):
        r, text = self.steps(18)
        self.assertAlmostEqual(r["ranges"][1]["intervals"]["max_ms"], 25, 1)
        self.assertEqual(r["late"]["filled"], r["late"]["frames"])
        self.assertNotIn("not GPU cost", text)

    def test_a_picture_that_waits_for_the_display_is_not_blamed_on_a_busy_gpu(self):
        r, _ = self.steps(18, late=(500, 600, 700))
        self.assertEqual((r["late"]["frames"] - r["late"]["filled"], round(r["late"]["longest_ms"]) > 45), (3, True))

    def test_a_gpu_that_waits_within_a_frame_rests(self):
        head = lambda first, last, busy: passes_head._replace(first=first * MS, last=last * MS, busy=busy * MS)
        passes_head = passes.read_binary(capture([pack(1, scene(), START, START)])).frames[0].head
        self.assertEqual(fight.rested(head(0, 10, 10), head(12, 30, 13)), 2 + 5)
        # Two of the five were still work of the frame before.
        self.assertEqual(fight.rested(head(0, 14, 10), head(12, 30, 13)), 3)

    def alternating(self, on=fight.turn, effect=(4.0, 3.5), n=6000, counted=False, late=(), seed=5):
        """A launch with a restless fight that takes turns between its tiles. The scene gets slowly dearer as well."""
        frames, rng, level, at = [], random.Random(seed), 0.0, START
        for i in range(n):
            tiles, drift = on(i), i / n
            level = .99 * level + rng.gauss(0, .2)  # Moves by a millisecond within a second.
            rows = scene(draws=int(100 + 50 * drift), effect=max(.2, effect[tiles] + drift + level + rng.gauss(0, .05)))
            rows = [dict(r, small=tiles and r["shader"] == 5) for r in rows]
            at += (60 if i in late else 20) * MS
            frames.append(pack(i + 1, rows, at, at + 15 * MS, passes.KEPT if (i + 1) % 7 == 0 else 0, busy=sum(r["ms"] for r in rows),
                               covered=[2_000_000] * len(rows) if counted else None))
        return passes.read_binary(capture(frames, every=7))

    def said(self, r):
        out = io.StringIO()
        fight.show_alternate(r, lambda *a: print(*a, file=out))
        return out.getvalue()

    def test_the_order_of_the_halves_is_balanced_and_the_same_as_in_the_driver(self):
        # The driver's patch holds the rule in C++. check68_wine.py turns compares both on every frame.
        self.assertEqual("".join(str(int(fight.turn(i * 12))) for i in range(32)), ORDER)
        first = [fight.turn(24 * k) for k in range(4000)]
        for k in range(4000):
            self.assertEqual([fight.turn(24 * k + i) for i in range(24)], [first[k]] * 12 + [not first[k]] * 12)
        self.assertLess(abs(sum(first) - 2000), 100)
        self.assertLess(abs(sum(a == b for a, b in zip(first, first[1:])) - 2000), 100)

    def test_short_halves_find_a_small_change_in_a_restless_fight(self):
        r = fight.alternate(self.alternating(counted=True))
        self.assertEqual((r["pairs"], r["frames"], r["shift"], len(r["passes"])), (250, 250 * 18, 0, 1))
        rows = {x["name"]: x for x in r["rows"]}
        for name in ("mean", "p50", "heavy", "own"):
            self.assertLess(rows[name]["low"], -.5, name)
            self.assertGreater(rows[name]["high"], -.5, name)
            self.assertLess(rows[name]["high"], 0, name)
        self.assertAlmostEqual(rows["other"]["change"], 0, 2)
        self.assertLess(rows["mean"]["limit"], .1)
        self.assertLess(rows["ns"]["change"], 0)
        text = self.said(r)
        self.assertRegex(text, r"Median frames: small tiles were faster, by 0\.\d\d ms")
        self.assertRegex(text, r"could detect.*ms on average, .*ms at p50, .*ms at p95, .*ms at p99\. Anything smaller can hide")
        self.assertIn("Switching itself showed no cost", text)
        self.assertNotIn("CAUTION", text)

    def test_no_difference_is_never_called_none(self):
        r = fight.alternate(self.alternating(effect=(4, 4), seed=1))
        self.assertNotIn("ns", [x["name"] for x in r["rows"]])  # Nothing was counted.
        self.assertFalse([x["name"] for x in r["rows"] if fight.judge(x)])
        text = self.said(r)
        self.assertEqual(text.count("no difference SEEN, which is not the same as none"), 5)
        self.assertRegex(text, r"could detect.*ms on average, .*ms at p50, .*ms at p95, .*ms at p99")

    def test_a_difference_that_only_the_slow_frames_show_may_be_chance(self):
        # Both halves cost the same here. One of twenty intervals misses the truth, and this seed is such a case.
        r = fight.alternate(self.alternating(effect=(4, 4)))
        self.assertEqual([x["name"] for x in r["rows"] if fight.judge(x)], ["p95"])
        self.assertEqual([("CHANCE" in x) for x in fight.words(r)[:5]], [False, False, False, True, False])
        real = fight.words(fight.alternate(self.alternating()))
        self.assertIn("small tiles were faster", real[0])
        self.assertNotIn("CHANCE", " ".join(real))

    def test_a_dry_run_reads_the_same_halves(self):
        c = self.alternating(on=lambda i: False)
        r = fight.alternate(c, dry=True)
        self.assertEqual((r["pairs"], r["passes"], [x["name"] for x in r["rows"]]), (250, [], ["mean", "p50", "p95", "p99", "heavy"]))
        self.assertIn("DRY RUN", self.said(r))
        with self.assertRaisesRegex(ValueError, "no dry run"):
            fight.alternate(self.alternating(n=600), dry=True)

    def test_a_cost_of_switching_is_found(self):
        after = {i for i in range(12, 6000, 12) if fight.turn(i) != fight.turn(i - 1)}
        r = fight.alternate(self.alternating(late=after))
        self.assertGreater(r["switching"]["frame"]["low"], 5)
        self.assertEqual([x[0] for x in r["switching"]["late"]], [sum(i % 24 == 0 for i in after), 0])
        self.assertIn("Switching itself COSTS TIME", self.said(r))

    def test_the_rhythm_of_the_game_is_no_cost_of_switching(self):
        # Some work every 24 frames falls on the middle of each pair, where the tiles always switch.
        r = fight.alternate(self.alternating(late=set(range(12, 6000, 24))))
        x = r["switching"]["frame"]
        self.assertTrue(x["low"] <= 0 <= x["high"], x)
        self.assertEqual([x[0] for x in r["switching"]["late"]], [0, 0])
        self.assertAlmostEqual(r["rows"][0]["change"], -.5, 1)

    def test_a_scene_that_differs_between_the_halves_is_named(self):
        c = self.alternating()
        for f in c.frames:
            if f.kept and fight.turn(f.head.ticket - 1):
                f._rows = [r if r.formats[8] and r.flags & passes.SMALL_TILES else r._replace(times=tuple(
                    r.times[0] + (t - r.times[0]) * 13 // 10 for t in r.times)) for r in f.rows()]
        self.assertIn("CAUTION", self.said(fight.alternate(c)))

    def test_another_count_of_presents_is_found(self):
        r = fight.alternate(self.alternating(on=lambda i: fight.turn(i + 777)))
        self.assertEqual((r["shift"], r["pairs"]), (777, 249))
        self.assertLess(r["rows"][0]["high"], 0)

    def test_tiles_that_did_not_alternate_are_refused(self):
        old = lambda i: bool((i // 240 + 1) & 2)
        for on, text in ((lambda i: False, "Only 0 detailed frames"), (lambda i: True, "do not follow"), (old, "do not follow")):
            with self.assertRaisesRegex(ValueError, text):
                fight.alternate(self.alternating(on, n=2400))
        with self.assertRaisesRegex(ValueError, "complete pairs"):
            fight.alternate(self.alternating(n=700))

    def test_early_vertices_are_compared_by_the_same_halves(self):
        def launch(on, clear=0, n=3000):
            """A clear, then a scene whose vertices start in front of it in one half. The shadow pass always starts early."""
            frames, rng, at = [], random.Random(3), START
            for i in range(n):
                rows = scene(effect=4 + rng.gauss(0, .05))
                rows[0]["early"] = True
                rows.insert(1, dict(row(600, 300, .05, clear, color=115), small=False))
                rows[2].update(early=on(i), ms=rows[2]["ms"] - .5 * on(i))
                at += 20 * MS
                frames.append(pack(i + 1, rows, at, at + 15 * MS, passes.KEPT if (i + 1) % 7 == 0 else 0, busy=sum(r["ms"] for r in rows)))
            return passes.read_binary(capture(frames, every=7))
        r = fight.alternate(launch(fight.turn), waits=True)
        self.assertEqual((r["pairs"], r["shift"], r["passes"], [x["name"] for x in r["rows"]]), (125, 0, [], ["mean", "p50", "p95", "p99", "heavy"]))
        self.assertAlmostEqual(r["rows"][0]["change"], -.5, 1)
        text = self.said(r)
        self.assertRegex(text, r"Median frames: early vertices were faster, by 0\.\d\d ms")
        self.assertNotIn("small tiles", text)
        self.assertEqual(fight.alternate(launch(lambda i: fight.turn(i + 50)), waits=True)["shift"], 50)
        # Without the option vertices only start early behind a pass that draws, and that marks nothing.
        for on, pixels, why in ((lambda i: False, 0, "Only 0 .*vertex-waits-abba"), (lambda i: True, 0, "early vertices do not follow"), (fight.turn, 1, "Only 0 ")):
            with self.assertRaisesRegex(ValueError, why):
                fight.alternate(launch(on, pixels, 1200), waits=True)
        with self.assertRaisesRegex(ValueError, "effect-tiles-abba"):
            fight.alternate(launch(fight.turn, n=1200))

    def test_command_and_errors(self):
        c, quiet, fights = recording(lambda i: scene(), lambda i: scene(effect=3, more=2))
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "Passes-one.bin"
            path.write_bytes(bytes(c.frames[0].source))
            run = lambda *a: subprocess.run([sys.executable, "-IB", HERE / "fight.py", path, *a], capture_output=True, text=True)
            p = run("--quiet", quiet, "--fight", fights, "--json", Path(d) / "out.json")
            self.assertEqual((p.returncode, p.stderr), (0, ""))
            self.assertIn("1. Full-size blended effects: +2.00 ms at p50", p.stdout)
            self.assertEqual(json.loads((Path(d) / "out.json").read_text())["targets"][0]["kind"], "effects")
            self.assertEqual(run().returncode, 0)  # Splits the recording by itself.
            self.assertIn("effect draws", run("--timeline").stdout)
            for a, text in ((("--fight", fights), "Give both"), (("--quiet", "t9000:t9001", "--fight", fights), "No frame")):
                p = run(*a)
                self.assertEqual(p.returncode, 1)
                self.assertIn(text, p.stderr)

    def test_every_kind_has_a_target(self):
        r = passes.Signatures([[]])
        sides = [{}]
        self.assertEqual(fight.kinds(sides), ({}, 0))
        self.assertTrue(set(fight.DRAWN) <= set(fight.TARGETS))
        self.assertEqual(r.name, {})


if __name__ == "__main__":
    unittest.main()
