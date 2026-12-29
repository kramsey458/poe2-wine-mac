"""Synthetic checks for shader_abba.py. Every time below is invented."""
import io
import json
import math
from pathlib import Path
import random
import re
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import passes
import shader_abba as tool
from PassCheck import capture, pack, row, MS, START


def recording(frames, change=0., base=11., noise=.8, swing=3., shift=0, lost=(), jolt=0., seed=3, overlap=lambda n: 0., idle=lambda n: 0.,
              flags=lambda n, on: passes.SECOND if on else passes.FIRST):
    """A fight whose load moves by several ms within seconds. change can depend on the load, and base on the frame. A frame starts by overlap beside the one
    before, or the GPU is idle in front of it. at is the end of its GPU work."""
    rng, out, at = random.Random(seed), [], START
    for n in range(frames):
        on = tool.second(n + shift)
        ms = (base(n) if callable(base) else base) + swing * math.sin(n / 90) + rng.gauss(0, noise)
        ms += on * (change(ms) if callable(change) else change) + (jolt if (n + shift) % tool.BLOCK in (0, 1, tool.BLOCK - 1) else 0)
        first, at = at + int((idle(n) - overlap(n)) * MS), at + int((idle(n) + ms) * MS)
        if n not in lost:
            out.append(pack(n + 1, [row(1000, 1000, (at - first) / MS)], first - MS, at + 15 * MS, flags(n, on), busy=(at - first) / MS))
    return capture(out)


class ShaderAbbaCheck(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.count = 0

    def file(self, *args, **more):
        self.count += 1
        path = Path(self.tmp.name) / f"Passes-{self.count}.bin"
        path.write_bytes(recording(*args, **more))
        return path

    def result(self, *paths, spans=("0:",), pretend=False, limit=tool.HEAVY):
        r = tool.compare([tool.collect(p, spans, pretend) for p in paths], limit)
        return r, {(x["fake"], x["name"].partition(",")[0]): x for x in r["rows"]}

    def test_the_order_is_the_drivers(self):
        patch = (HERE / "patches/82-shader-abba.patch").read_text()
        self.assertIn(f"/ {tool.BLOCK} + 1) & 2", patch)
        self.assertIn("P_FIRST = 4096, P_SECOND = 8192", patch)
        self.assertEqual((passes.FIRST, passes.SECOND), (4096, 8192))
        self.assertEqual([n for n in range(97) if tool.second(n) != tool.second(n - 1)], [11, 33, 55, 77])
        self.assertFalse(tool.second(0))

    def test_a_known_change_is_found_in_a_restless_fight(self):
        r, x = self.result(self.file(5000, change=-.5))
        for name in ("all frames", "heavy"):
            y = x[False, name]
            self.assertLess(y["high"], 0)
            self.assertLess(abs(y["change"] + .5), .12)
            self.assertTrue(y["low"] < -.5 < y["high"], y)
            self.assertTrue(x[True, name]["low"] < 0 < x[True, name]["high"], x[True, name])
        self.assertEqual((r["files"][0]["marked"], r["files"][0]["both"], r["files"][0]["shift"]), (5000, 0, 0))
        self.assertEqual(x[False, "all frames"]["pairs"], 5000 // 22)
        self.assertEqual(x[False, "all frames"]["off"]["frames"], 8 * (5000 // 22))
        said = "\n".join(tool.words(r))
        self.assertIn("All frames: faster with the patch, by 0.", said)
        self.assertNotIn("CAUTION", said)

    def test_false_labels_do_not_see_the_real_change(self):
        # A large change without noise. Every false comparison has the same version on both sides.
        _, x = self.result(self.file(2000, change=-4, noise=.01, swing=0))
        self.assertAlmostEqual(x[False, "all frames"]["change"], -4, 1)
        self.assertLess(abs(x[True, "all frames"]["change"]), .01)

    def test_without_a_change_the_ranges_hold_what_they_promise(self):
        missed = {False: 0, True: 0}
        for seed in range(40):
            for (fake, name), y in self.result(self.file(1500, seed=seed))[1].items():
                if name == "all frames":
                    missed[fake] += not y["low"] <= 0 <= y["high"]
        for n in missed.values():  # 4 of 40 expected.
            self.assertLessEqual(n, 9)

    def test_drift_is_not_a_change(self):
        _, x = self.result(self.file(3000, noise=.05, swing=0, base=9, change=lambda ms: 0, jolt=0))
        self.assertLess(abs(x[False, "all frames"]["change"]), .02)

    def test_time_that_two_frames_share_counts_once(self):
        # Vertices beside the frame before come and go for seconds. The work stays the same, and the GPU is never idle.
        beside = lambda n: .75 if n // 170 % 2 else 0.
        _, x = self.result(self.file(4000, change=-.3, noise=.05, swing=0, base=14, overlap=beside))
        self.assertAlmostEqual(x[False, "all frames"]["off"]["mean"], 14, 1)
        self.assertLess(x[False, "all frames"]["off"]["p95"], 14.2)
        self.assertLess(abs(x[False, "all frames"]["change"] + .3), .02)
        # The same if only the frames with the patch start early.
        _, x = self.result(self.file(4000, noise=.05, swing=0, base=14, overlap=lambda n: .75 * tool.second(n)))
        self.assertLess(abs(x[False, "all frames"]["change"]), .02)

    def test_waiting_for_the_cpu_does_not_count(self):
        _, x = self.result(self.file(4000, change=-.3, noise=.05, swing=0, idle=lambda n: 2. if tool.second(n) else .5))
        self.assertAlmostEqual(x[False, "all frames"]["off"]["mean"], 11, 1)
        self.assertLess(abs(x[False, "all frames"]["change"] + .3), .02)
        # Idle within a frame is in its span, but not in its own work.
        head = passes.Head(*[0] * len(passes.HEAD_NAMES.split()))
        this, prior = head._replace(ticket=8, first=20 * MS, last=34 * MS, busy=11 * MS), head._replace(ticket=7, last=19 * MS)
        self.assertEqual([tool.cost(this, p) for p in (prior, prior._replace(last=25 * MS), None, prior._replace(ticket=6), prior._replace(last=0),
                                                       prior._replace(last=34 * MS), prior._replace(flags=passes.GPU_ERROR))], [11, 9] + [None] * 5)

    def test_frames_beside_another_version_do_not_count(self):
        _, x = self.result(self.file(2000, noise=.01, swing=0, jolt=20))
        self.assertLess(x[False, "all frames"]["off"]["p95"], 11.1)
        self.assertLess(x[False, "all frames"]["on"]["p95"], 11.1)

    def test_heavy_moments_are_chosen_by_both_versions_together(self):
        # The patch helps only where a frame takes 13 ms, and pushes many of those below the limit.
        _, x = self.result(self.file(9000, base=12, change=lambda ms: -1. if ms > 13 else 0.))
        heavy, all_ = x[False, "heavy"], x[False, "all frames"]
        self.assertLess(heavy["change"], all_["change"] - .2)
        self.assertGreater(heavy["pairs"], 50)
        self.assertLess(heavy["pairs"], all_["pairs"])
        _, x = self.result(self.file(9000, base=12))
        self.assertLess(abs(x[False, "heavy"]["change"]), .15)

    def test_another_count_lost_and_unmarked_frames(self):
        lost = set(range(300, 340)) | {777}
        r, x = self.result(self.file(4000, change=-.5, shift=17, lost=lost,
                                     flags=lambda n, on: 0 if n % 50 == 3 else passes.SECOND if on else passes.FIRST))
        self.assertEqual((r["files"][0]["shift"], r["files"][0]["frames"]), (17, 4000 - 41))
        self.assertLess(x[False, "all frames"]["high"], 0)
        # A frame that the recorder could not measure does not count.
        _, y = self.result(self.file(4000, change=-.5, shift=17, flags=lambda n, on: (passes.SECOND if on else passes.FIRST) | (passes.GPU_ERROR if n % 5 == 0 else 0)))
        self.assertNotIn("change", y[False, "all frames"])  # Neither does the frame after it, so too little is left here.

    def test_what_cannot_be_judged_is_refused(self):
        for words, more in (("Record with --option shader-abba", dict(flags=lambda n, on: 0)),
                            ("follow the order", dict(flags=lambda n, on: passes.SECOND if n // tool.BLOCK % 2 else passes.FIRST)),
                            ("used both versions", dict(flags=lambda n, on: passes.FIRST | passes.SECOND if n % 10 == 0 else passes.SECOND if on else passes.FIRST))):
            with self.assertRaisesRegex(ValueError, words):
                self.result(self.file(1000, **more))
        r, x = self.result(self.file(300))
        self.assertEqual(x[False, "all frames"]["pairs"], 13)
        self.assertIn("All frames: only 13 pairs of blocks, and 20 are the least.", tool.words(r))

    def test_recordings_and_ranges_count_together(self):
        a, b = self.file(1500, seed=1), self.file(1500, seed=2, shift=5)
        self.assertEqual(self.result(a, b)[1][False, "all frames"]["pairs"], sum(self.result(p)[1][False, "all frames"]["pairs"] for p in (a, b)))
        parts = self.result(a, spans=("t1:t440", "t441:t880", "t400:t500"))
        self.assertEqual((parts[0]["files"][0]["frames"], parts[1][False, "all frames"]["pairs"]), (879, 40))

    def test_an_older_recording_can_only_pretend(self):
        old = self.file(3000, flags=lambda n, on: 0)
        r, x = self.result(old, pretend=True)
        self.assertTrue(x[False, "all frames"]["low"] < 0 < x[False, "all frames"]["high"])
        with self.assertRaisesRegex(ValueError, "Leave out --pretend"):
            self.result(self.file(3000), pretend=True)

    def test_the_command_prints_and_writes_the_numbers(self):
        path, out = self.file(3000, change=-.6), Path(self.tmp.name) / "r.json"
        run = lambda *args: subprocess.run([sys.executable, "-B", HERE / "shader_abba.py", *args], capture_output=True, text=True)
        done = run(path, "--json", out)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertRegex(done.stdout, r"(?m)^all frames +1\d\.\d{3} +1\d\.\d{3} +-0\.\d{3} ")
        self.assertRegex(done.stdout, r"(?m)^false labels, all frames ")
        self.assertIn("faster with the patch", done.stdout)
        self.assertEqual([x["fake"] for x in json.loads(out.read_text())["rows"]], [False, False, True, True])
        self.assertIn("shader_abba.py: Hardly any frame", run(self.file(200, flags=lambda n, on: 0)).stderr)

    def test_a_difference_under_false_labels_is_a_warning(self):
        row_ = dict(pairs=30, change=-.3, low=-.5, high=-.1, limit=.3, least=.2, off=dict(mean=10), on=dict(mean=9.7))
        r = dict(files=[], rows=[dict(name="all frames", fake=False, **row_), dict(name="all frames", fake=True, **row_)])
        self.assertIn("CAUTION, all frames: false labels show a difference too (-0.50 to -0.10 ms).", tool.words(r)[1])
        self.assertEqual(sum("CAUTION" in line for line in tool.words(r, True)), 2)

    def test_a_change_below_the_least_is_not_shown(self):
        # Without noise the range is far too good for a real recording.
        quiet = dict(change=-.02, noise=.001, swing=0, base=lambda n: 14 if n % 220 >= 132 else 11)  # Two fifths are heavy.
        r, x = self.result(self.file(2000, **quiet))
        for name, least in zip(("all frames", "heavy"), tool.LEAST):
            y = x[False, name]
            self.assertTrue(y["high"] < 0 and y["limit"] == y["least"] == least, y)
        said = tool.words(r)
        self.assertIn("All frames: a difference is NOT SHOWN. -0.020 ms is below 0.04 ms, the least that counts here, whatever its range says.", said)
        self.assertFalse(any("faster" in line or "CAUTION" in line for line in said))
        self.assertFalse(any("CAUTION" in line for line in tool.words(r, True)))
        # Four recordings show half of it.
        r, x = self.result(*(self.file(1000, seed=n, **{**quiet, "change": -.03}) for n in range(4)))
        self.assertAlmostEqual(x[False, "all frames"]["least"], .02)
        self.assertTrue(tool.words(r)[0].startswith("All frames: faster with the patch, by 0.03 ms"), tool.words(r))
        self.assertIn("NOT SHOWN", tool.words(r)[1])
        out = []
        tool.show(r, out.append)
        self.assertIn("\nNot shown: anything below 0.02 ms for all frames and 0.10 ms for heavy ones (4 recordings).", out)
        # A range with little but a fight is as restless as its heavy moments.
        r, x = self.result(self.file(2000, change=-.1, noise=.001, swing=0, base=14))
        self.assertEqual((r["least"], [y["least"] for y in r["rows"]]), ([.2, .2], [.2] * 4))
        self.assertIn("NOT SHOWN", tool.words(r)[0])


if __name__ == "__main__":
    unittest.main()
