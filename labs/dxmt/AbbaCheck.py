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


def rows(early, first, gpu, clears=2):
    """12 drawing passes and some clears. With early, all but the first start their vertices at once."""
    out, step = [], gpu / 12
    for i in range(12):
        a = first + i * step
        begin = first + MS // 100 if early and i else a
        out.append((0, 5, begin, begin + step / 9, a + step / 9, a + step))
    for i in range(clears):  # Always early, on and off.
        out.append((0, 0, first + i + 1, first + i + 2, first + gpu, first + gpu + 1))
    return out


def recording(blocks, change=0., noise=.1, drift=0., shift=0, rule=abba.switched_on, every=7, jolt=0., seed=3, flags=lambda n: 0, base=11., wait=0.,
              held=lambda n, on: False, late=lambda n, on: 0, asked=lambda n, on: 0):
    rng, body, shown = random.Random(seed), [], START
    for n in range(blocks * abba.BLOCK):
        on = rule(n + shift)
        ms = base + drift * n / 1000 + change * on + rng.gauss(0, noise)
        if (n + shift) % abba.BLOCK < abba.SETTLE:
            ms += jolt * (1 if on else -1)
        shown += int(ms * MS)
        first, gpu, kept = shown - 30 * MS, int(ms * MS), n % every == 0
        made = [tuple(map(int, r)) for r in rows(on, first, gpu)] if kept else []
        flag = passes.HELD if held(n, on) else 0
        packed = b"".join(passes.ROW.pack(kind, 0, 0, 1, 1000, 1000, 1, 0, flag, 0, 1, 1, 70, *(0,) * 9, draws, 0, 1, 0, 0, draws, 3 * draws, 1, 1, *times)
                          for kind, draws, *times in made)
        head = passes.HEAD.pack(passes.FRAME, passes.HEAD.size + len(packed), n + 1, first - MS - int((0 if on else wait) * MS) + int(late(n, on) * MS), first + int(asked(n, on) * MS), shown, first, first + gpu, gpu, 0,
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
        self.assertEqual((r["shift"], r["agree"], len(x)), (0, 1, 4))
        for row in x.values():
            self.assertEqual(row["pairs"], 12)
            self.assertLess(row["high"], 0)
            self.assertLess(abs(row["change"] + .2), .05)
            self.assertLessEqual(row["low"], -.2 + .03)
        out = io.StringIO()
        abba.show(r, out)
        self.assertEqual(out.getvalue().count("  clear\n"), 4)

    def test_counted_frames_stay_out(self):
        frames = recording(10, change=-.2, flags=lambda n: passes.TESTED if n % 101 == 0 else 0)
        for block, b in abba.gather(frames, 0).items():
            kept = lambda after: sum(n % 101 > after for n in range(block * abba.BLOCK + abba.SETTLE, (block + 1) * abba.BLOCK))
            # Without the frame itself, the interval behind it, and the step from there to the next one.
            self.assertEqual([len(b[k]) for k in ("gpu", "interval", "age", "start", "shown")], [kept(0), kept(1), kept(1), kept(2), kept(2)])
        self.assertEqual([row["pairs"] for row in result(frames)[1].values()], [5] * 4)

    def test_no_change_stays_unproven(self):
        misses = 0
        for seed in range(12):
            r, x = result(recording(14, seed=seed, every=20))
            misses += sum(not row["low"] <= 0 <= row["high"] for row in x.values())
        self.assertLessEqual(misses, 6)  # 48 intervals of 95 %, in groups of four that move together.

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

    def test_the_wait_after_present_is_read_from_the_age(self):
        self.assertIn(f"!(((id - 1) / {abba.BLOCK} + 1) & 2)", (HERE / "present_lead.hpp").read_text())
        for shift in (0, 300):
            r, x = result(recording(24, wait=10, change=.02, shift=shift), pacing=True)
            self.assertLessEqual(abs(r["shift"] - shift), 20)
            for name in ("First command to screen, median", "First command to screen, p95"):
                self.assertGreaterEqual(x[name]["pairs"], 11)
                self.assertLess(abs(x[name]["change"] + 10), .1)
            self.assertLess(abs(x["Uneven pictures, p95"]["change"]), .1)
        out = io.StringIO()
        abba.show(r, out)
        self.assertIn("frames of the on blocks are 10.0 ms younger", out.getvalue())
        r, x = result(recording(24), pacing=True)  # Nothing changed, so nothing is found and no count is invented.
        self.assertEqual(r["shift"], 0)
        self.assertLess(abs(x["First command to screen, median"]["change"]), .1)

    def test_even_starts_are_found_by_the_held_vertices(self):
        patch = (HERE / "patches/81-even-starts.patch").read_text()
        self.assertIn(f"mode() != Turns || ((present / {abba.BLOCK} + 1) & 2)", patch)
        self.assertIn(f"P_ROW_HELD = {passes.HELD} ", patch)
        off = dict(rule=lambda n: True)  # The vertices start early on both sides.
        # Without the option, every fifth start is 2.4 ms late. Half of the scene lacks the pass that starts the rule.
        for shift in (0, 300):
            on = lambda n, shift=shift: abba.switched_on(n + shift)
            r, x = result(recording(24, held=lambda n, _: on(n) and n % 2000 < 1000, late=lambda n, _: 0 if on(n) or n % 5 else 2.4, shift=shift, **off), even=True)
            self.assertLessEqual(abs(r["shift"] - shift), 7)
            self.assertEqual((r["agree"], r["held_off"]), (1, 0))
            self.assertLess(x["Uneven starts, p95"]["high"], -1)
            self.assertLess(abs(x["Uneven presents, p95"]["change"]), .05)  # Only the first commands were late.
            self.assertLess(abs(x["GPU elapsed, median"]["change"]), .05)
        out = io.StringIO()
        abba.show(r, out)
        self.assertIn("Held vertices: in ", out.getvalue())
        on = abba.switched_on
        r, x = result(recording(24, held=lambda n, _: on(n), asked=lambda n, _: 0 if on(n) or n % 5 else 2.4, **off), even=True)
        self.assertLess(x["Uneven presents, p95"]["high"], -1)
        self.assertLess(abs(x["Uneven starts, p95"]["change"]), .05)
        with self.assertRaisesRegex(ValueError, "Too few frames with held vertices"):
            abba.compare(recording(14, **off), even=True)
        with self.assertRaisesRegex(ValueError, "Too few frames. A shorter range"):
            abba.compare(recording(24, held=lambda n, _: abba.switched_on(n), **off)[:900], even=True)
        with self.assertRaisesRegex(ValueError, "do not follow the switch"):
            abba.compare(recording(14, held=lambda n, _: n // 100 % 2 == 0, **off), even=True)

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
