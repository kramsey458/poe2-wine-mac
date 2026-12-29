"""Synthetic checks for verdict.py. Every scene and time below is invented."""
import io
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import fight
import passes
import verdict
from FightCheck import scene
from PassCheck import MS, START, capture, pack
from StallCheck import Session


def launch(spans=((30, 90), (92, 110)), seconds=130, saves=.0, packed=0.0, slower=1.0, seed=3, layers=None, late=None):
    """Fifty frames a second. Seconds within spans are a fight, in which effects cover the screen so many layers deep. Compression saves time only in the passes that write those targets.
    late: {ticket: ms} by which this frame and all after it come later."""
    frames, rng, level, at = [], random.Random(seed), 0.0, START - 20 * MS
    for i in range(seconds * 50):
        at += (20 + (late or {}).get(i + 1, 0)) * MS
        level = .97 * level + rng.gauss(0, .1)
        busy, on = any(a <= i / 50 < b for a, b in spans), fight.turn(i)
        rows = scene(effect=(6 + level) * (1 - saves * on) if busy else 1.0, slower=slower)
        rows = [dict(r, small=on and r["shader"] == 5) for r in rows]
        for r in rows:
            if r["shader"] in (11, 12):  # Two of the three filters write a packed target.
                r["color"], r["ms"] = passes.PACKED, r["ms"] * (1 - packed)
        frames.append(pack(i + 1, rows, at, at + 15 * MS, passes.KEPT if (i + 1) % 7 == 0 else 0, busy=sum(r["ms"] for r in rows),
                           covered=[2_000_000 * (layers if busy and r["shader"] == 5 else 1) for r in rows] if layers else None))
    return capture(frames, every=7)


class VerdictCheck(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "Passes-one-20270101-000000.bin"

    def say(self, data, *a, **k):
        self.path.write_bytes(data)
        out = io.StringIO()
        verdict.verdict(self.path, *a, say=lambda s: print(s, file=out), **k)
        return out.getvalue()

    def test_the_fight_is_found_and_pauses_in_it_belong_to_it(self):
        self.path.write_bytes(launch())
        c = fight.longest(self.path)
        quiet, busy, spans = verdict.find(c)
        self.assertEqual(spans, [(30, 110)])
        self.assertTrue(all((f.head.ticket - 1) // 50 < 30 or (f.head.ticket - 1) // 50 >= 110 for f in quiet))
        self.assertEqual(len(busy), 80 * 50)
        # Two seconds of effects are no fight.
        self.path.write_bytes(launch(spans=((40, 42),), seconds=60))
        self.assertEqual(verdict.find(fight.longest(self.path))[2], [])

    def test_a_saving_and_the_reason_for_slow_frames_are_named(self):
        text = self.say(launch(saves=.1))
        self.assertRegex(text, r"THE FIGHT: .*80 seconds.*30-110")
        self.assertRegex(text, r"Median frames: small tiles were faster, by 0\.\d\d ms")
        self.assertRegex(text, r"could detect, .*at p50, .*at p95, .*at p99")
        self.assertRegex(text, r"\+\d\.\d ms at p95, \+\d\.\d at p99\. Mostly 2000x1000 RGBA16F/D32F")
        self.assertIn("No gap log belongs to this recording", text)
        self.assertNotIn("COMPRESSED", text)

    def test_counted_pixels_say_why_a_pass_grew(self):
        text = self.say(launch(layers=3))
        # From 1 to more than 6 ms with three times the pixels: ln 3 of the ratio is area, the rest a dearer shader.
        self.assertRegex(text, r"Why 2000x1000 RGBA16F/D32F.* grew by \d\.\d\d ms at p95: more covered pixels \+[23]\.\d\d, dearer pixels \+[23]\.\d\d, GPU speed [+-]0\.00\.")
        self.assertIn("1.0 times in a quiet frame and 3.0 times at p95", text)
        self.assertNotIn("nobody can tell", text)
        self.assertIn("nobody can tell", self.say(launch()))

    def test_tiles_that_never_changed_have_nothing_to_compare(self):
        with mock.patch.object(fight, "turn", lambda present: 1):
            data = launch()
        text = self.say(data)
        self.assertIn("They were on the whole time", text)
        self.assertRegex(text, r"3\. WHAT MADE FRAMES SLOW\n +A median quiet frame needs")

    def test_nothing_seen_is_not_nothing(self):
        text = self.say(launch())
        self.assertGreaterEqual(text.count("no difference SEEN, which is not the same as none"), 3)
        self.assertRegex(text, r"could detect, .*at p50, .*at p95, .*at p99")

    def test_without_a_fight_the_question_stays_open(self):
        text = self.say(launch(spans=(), seconds=60))
        self.assertIn("does NOT answer the question about fights", text)
        self.assertIn("Needs a fight and a quiet part", text)

    def test_given_seconds_win(self):
        self.assertRegex(self.say(launch(), [(40.0, 70.0)]), "THE FIGHT: .* 30 seconds.*40-70")

    def test_compression_is_judged_against_passes_that_cannot_change(self):
        plain = self.path.with_name("Passes-plain-20270101-000000.bin")
        plain.write_bytes(launch(seed=9))
        self.assertRegex(self.say(launch(packed=.2), plain=plain), r"0\.80 ms without, 0\.64 with compression \(-0\.16\)\. .*0\.40 and 0\.40[^!]*The saving is larger")
        self.assertIn("this shows no saving", self.say(launch(), plain=plain))
        # A launch in which everything ran 15 % faster proves nothing about compression.
        self.assertIn("this shows no saving", self.say(launch(packed=.02, slower=.85), plain=plain))

    def test_freezes_come_from_the_gap_log_of_the_same_launch(self):
        self.path.write_bytes(launch())
        c = fight.longest(self.path)
        self.assertIsNone(verdict.beside(self.path))
        other = self.path.with_name("Stalls-one-20270101-000000.bin")
        other.write_bytes(b"")
        self.assertEqual(verdict.beside(self.path), other)
        shown = lambda t: START + 5000 * MS + t * 20 * MS + (60 * MS if t >= 2000 else 0)
        frames = [mock.Mock(ticket=t, request=START + 5000 * MS + t * 20 * MS, shown=shown(t)) for t in range(1, 6500)]
        recording = mock.Mock(frames=frames, by_ticket={f.ticket: f for f in frames}, clock=lambda ns: "12:00:00")
        gap = mock.Mock(ns=80 * MS, place="fight", share=[(mock.Mock(cause="pipeline"), 45 * MS)], left=15 * MS, cause="pipeline", side="inside DXMT",
                        cur=mock.Mock(request=START + 5000 * MS + 60_000 * MS))
        away = mock.Mock(ns=300 * MS, place="quiet", share=[], left=0, cause="game_working", side="outside DXMT")
        seen = []
        def analyse(r, spans):
            seen.append(spans)
            return dict(gaps=[gap, away], not_recorded=[], rates=dict(fight=dict(minutes=1.3, frames=4000)))
        with mock.patch.object(verdict.freezes, "Recording", return_value=recording), mock.patch.object(verdict.freezes, "analyse", analyse):
            lines = verdict.freeze_lines(other, c, [(30, 110)])
        self.assertEqual([[round(x, 3) for x in s] for s in seen[0]], [[25, 115]])  # With the moments around it.
        self.assertRegex(lines[0], "1 came more than 25 ms.*1 more than 50 ms, 0 more than 100 ms")
        self.assertIn("shader conversion and pipeline creation 75%, not explained 25%", lines[1])
        self.assertEqual(lines[2], "  80 ms at 12:00:00: shader conversion and pipeline creation (inside DXMT)")
        self.assertIn("Far from the fight, 1 more came over 50 ms after the one before, the longest 300 ms", lines[3])

    def frozen(self, late, **k):
        """The report on a launch and its gap log, in which the same frames are late."""
        Session(count=130 * 50, step=20, late=late).write(self.path.with_name("Stalls-one-20270101-000000.bin"))
        return self.say(launch(late=late, **k))

    def test_a_freeze_that_ends_a_part_of_the_fight_is_still_reported(self):
        # After the death of the character the effects are gone, so the second of the freeze is as light as a quiet one.
        text = self.frozen({61 * 50: 160}, spans=((30, 60), (68, 100)))
        self.assertRegex(text, "THE FIGHT: .*:.* to .*:.*, .*:.* to .*:.*, 62 seconds")
        self.assertIn("1 came more than 25 ms after the one before, 1 more than 50 ms, 1 more than 100 ms", text)
        self.assertRegex(text, r"180 ms at .*, in a calmer moment beside the fight")
        self.assertNotIn("No freeze", text)
        # The same for one just after the last part, and for one inside a part, which needs no remark.
        self.assertIn("in a calmer moment beside the fight", self.frozen({103 * 50: 160}, spans=((30, 100),)))
        text = self.frozen({70 * 50: 160}, spans=((30, 100),))
        self.assertIn("1 more than 100 ms", text)
        self.assertNotIn("beside the fight", text)
        # Far away it does not count, but nobody has to guess that it was there.
        text = self.frozen({120 * 50: 160}, spans=((30, 100),))
        self.assertIn("No freeze in this range.", text)
        self.assertIn("Far from the fight, 1 more came over 50 ms after the one before, the longest 180 ms", text)

    def test_seconds_without_frames_do_not_cut_the_fight(self):
        late = {60 * 50: 5500}
        self.path.write_bytes(launch(spans=((30, 90),), late=late))
        self.assertEqual(verdict.find(fight.longest(self.path))[2], [(30, 96)])
        self.assertIn("1 more than 100 ms", self.frozen(late, spans=((30, 90),)))
        # Calmer play of the same length does.
        self.path.write_bytes(launch(spans=((30, 60), (66, 90))))
        self.assertEqual(verdict.find(fight.longest(self.path))[2], [(30, 60), (66, 90)])

    def test_the_command_refuses_other_files(self):
        self.path.write_bytes(b"nothing")
        p = subprocess.run([sys.executable, "-IB", HERE / "verdict.py", self.path], capture_output=True, text=True)
        self.assertEqual((p.returncode, p.stdout), (1, ""))
        self.assertIn("verdict.py: ", p.stderr)


if __name__ == "__main__":
    unittest.main()
