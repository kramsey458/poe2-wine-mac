"""Synthetic checks for abba.py. Every time below is invented."""
import io
from pathlib import Path
import random
import re
import sys
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import abba
import passes
from PassCheck import capture, MS, START


def rows(early, first, gpu, clears=2, behind=None):
    """12 drawing passes and some clears. With early, all but the first start their vertices at once.

    behind puts clears in front of three passes. It says whether the largest of them starts early.
    """
    out, step = [], gpu / 12
    for i in range(12):
        a = first + i * step
        begin = first + MS // 100 if early and i else a
        if behind is not None and i in (3, 6, 9):
            out.append((0, 0, a, a, a, a))
            begin = a - step / 2 if i == 6 and behind else a
        out.append((0, 400 if i == 6 else 5, begin, begin + step / 9, a + step / 9, a + step))
    for i in range(clears):  # Always early, on and off.
        out.append((0, 0, first + i + 1, first + i + 2, first + gpu, first + gpu + 1))
    return out


def recording(blocks, change=0., noise=.1, drift=0., shift=0, rule=abba.switched_on, clears=False, every=7, jolt=0., seed=3, flags=lambda n: 0, base=11.):
    rng, body, shown = random.Random(seed), [], START
    for n in range(blocks * abba.BLOCK):
        on = rule(n + shift)
        ms = base + drift * n / 1000 + change * on + rng.gauss(0, noise)
        if (n + shift) % abba.BLOCK < abba.SETTLE:
            ms += jolt * (1 if on else -1)
        shown += int(ms * MS)
        first, gpu, kept = shown - 30 * MS, int(ms * MS), n % every == 0
        made = [tuple(map(int, r)) for r in (rows(True, first, gpu, 0, on) if clears else rows(on, first, gpu))] if kept else []
        packed = b"".join(passes.ROW.pack(kind, 0, 0, 1, 1000, 1000, 1, 0, 0, 0, 1, 1, 70, *(0,) * 9, draws, 0, 1, 0, 0, draws, 3 * draws, 1, 1, *times)
                          for kind, draws, *times in made)
        head = passes.HEAD.pack(passes.FRAME, passes.HEAD.size + len(packed), n + 1, first - MS, first, shown, first, first + gpu, gpu, 0,
                                MS, first, 0, 0, len(made), 0, 0, 60, 0, 0, 0, 0, len(made), 0, 0, 0, 0, flags(n) | (passes.KEPT if kept else 0), 0, 0, 0, 0)
        body.append(head + packed)
    return passes.read_binary(capture(body, every)).frames


def result(frames, **more):
    r = abba.compare(frames, **more)
    return r, {x["title"]: x for x in r["rows"]}


class AbbaCheck(unittest.TestCase):
    def test_the_blocks_are_the_drivers(self):
        patch = (HERE / "patches/14-vertex-lead.patch").read_text()
        self.assertIn(f"lead_abba_ || ((presents_ / {abba.BLOCK} + 1) & 2)", patch)
        self.assertEqual([abba.switched_on(n) for n in (0, 239, 240, 719, 720, 1199, 1200)], [False, False, True, True, False, False, True])

    def test_a_known_change_is_found_through_noise_and_drift(self):
        # The GPU slows by 1 ms over the recording, five times the change.
        r, x = result(recording(24, change=-.2, drift=.18))
        self.assertEqual((r["shift"], r["agree"], len(x)), (0, 1, 8))
        for title, row in x.items():
            if "p9" in title:  # Few frames decide these.
                self.assertLess(abs(row["change"] + .2), .15, title)
                continue
            self.assertEqual(row["pairs"], 12)
            self.assertLess(row["high"], 0)
            self.assertLess(abs(row["change"] + .2), .05)
            self.assertLessEqual(row["low"], -.2 + .03)
        out = io.StringIO()
        abba.show(r, out)
        self.assertGreaterEqual(out.getvalue().count("  clear\n"), 4)

    def test_no_change_stays_unproven(self):
        misses = 0
        for seed in range(12):
            r, x = result(recording(14, seed=seed, every=20))
            misses += sum(not row["low"] <= 0 <= row["high"] for row in x.values())
        self.assertLessEqual(misses, 9)  # 96 intervals of 95 %, in groups that move together.

    def test_a_switch_behind_clears_has_its_own_mark(self):
        frames = recording(14, change=-.2, clears=True)
        r, x = result(frames, option="clear-lead-abba")
        self.assertEqual((r["shift"], r["agree"], r["early_on"], r["early_off"]), (0, 1, 1, 0))
        self.assertLess(abs(x["GPU elapsed, mean"]["change"] + .2), .05)
        out = io.StringIO()
        abba.show(r, out)
        self.assertIn("Early vertex work behind a clear: 100% of the largest passes behind a clear in on blocks, 0% in off blocks.", out.getvalue())
        with self.assertRaisesRegex(ValueError, r"Early vertex work never changed \(always on\)"):
            abba.compare(frames)
        for on in (True, False):
            with self.assertRaisesRegex(ValueError, "behind a clear never changed.*--option clear-lead-abba"):
                abba.compare(recording(14, rule=lambda n: on, clears=True), option="clear-lead-abba")
        with self.assertRaisesRegex(ValueError, "Too few detailed"):
            abba.compare(recording(14), option="clear-lead-abba")  # No pass sits behind a clear.

    def test_a_late_frame_in_every_block_shows_in_the_tail(self):
        frames = recording(14, noise=.01)
        blocks = abba.gather(frames, 0)
        slow = {n: dict(b, gpu=[v + 5 * (i % 60 == 0 and not abba.switched_on(n * abba.BLOCK)) for i, v in enumerate(b["gpu"])]) for n, b in blocks.items()}
        change = {kind: [on - off for _, off, on in abba.pairs(slow, "gpu", kind)] for kind in abba.MEASURES}
        self.assertTrue(all(abs(v) < .02 for v in change["median"] + change["p95"]))
        self.assertTrue(all(v < -4 for v in change["p99"]))

    def test_presents_after_a_switch_do_not_count(self):
        clean, x = result(recording(12, jolt=6, noise=.01))
        self.assertTrue(all(abs(row["change"]) < .02 for row in x.values()), x)
        self.assertGreater(abs(result(recording(12, jolt=6, noise=.01), settle=1)[1]["GPU elapsed, mean"]["change"]), 1)

    def test_a_shifted_count_is_found_from_the_passes(self):
        r, x = result(recording(24, change=.5, shift=100))
        self.assertLessEqual(abs(r["shift"] - 100), 7)  # One detailed frame in seven.
        self.assertLess(abs(x["GPU elapsed, median"]["change"] - .5), .05)

    def test_files_without_these_blocks_are_refused(self):
        for rule, why in ((lambda n: True, "always on"), (lambda n: False, "always off"), (lambda n: n // 100 % 2 == 0, "do not follow the switch")):
            with self.assertRaisesRegex(ValueError, why):
                abba.compare(recording(14, rule=rule))
        with self.assertRaisesRegex(ValueError, "Only 4 complete pairs"):
            abba.compare(recording(9))
        with self.assertRaisesRegex(ValueError, "Too few detailed"):
            abba.compare(recording(14, every=1000))

    def test_a_pair_needs_both_blocks(self):
        frames = recording(14)
        r, x = result(frames[300:])  # Half of the first on block is outside the range.
        self.assertEqual(x["GPU elapsed, median"]["pairs"], 6)
        self.assertEqual([p["present"] for p in x["GPU elapsed, median"]["each"]], [480 * i for i in range(1, 7)])

    def test_gaps_and_failed_frames_are_not_intervals(self):
        frames = recording(12, noise=0, flags=lambda n: passes.DROPPED if n == 100 else passes.GPU_ERROR if n == 110 else 0)
        del frames[150]
        b = abba.gather(frames, 0)[0]
        self.assertEqual((len(b["gpu"]), len(b["interval"])), (180 - 2, 180 - 4))
        self.assertLess(max(b["interval"]), 12)

    def test_only_drawing_passes_show_early_vertices(self):
        share = lambda early, clears: abba.early_share([r for r in recording(1, rule=lambda n: early, every=1)[0].rows()][:12 + clears])
        self.assertEqual((share(True, 0), share(True, 2), share(False, 0), share(False, 2)), (1, 1, 0, 0))

    def test_quantiles_match_the_tables(self):
        for df, want in ((1, 12.706), (4, 2.776), (9, 2.262), (19, 2.093), (200, 1.972)):
            self.assertAlmostEqual(abba.student(.95, df), want, 3)


if __name__ == "__main__":
    unittest.main()
