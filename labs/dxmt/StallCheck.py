#!/usr/bin/env python3
"""Check the freeze reader against invented recordings. No GPU, game or Wine."""
import io
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import freezes
import passes
from PassCheck import capture, pack, QUIET

MS, START, WALL = freezes.MS, 10 ** 12, 1_700_000_000
K = {name: i for i, name in enumerate(freezes.KINDS)}
MAIN, WORKER = 1, 2


class Session:
    """Frames every 10 ms, shown 15 ms after their request, with 5 ms of GPU work."""

    def __init__(self, count=60, late=None):
        self.notes, self.at, self.shown = [], {}, {}
        at = START
        for t in range(1, count + 1):
            at += (10 + (late or {}).get(t, 0)) * MS
            self.at[t], self.shown[t] = at, at + 15 * MS
        self.end, self.busy, self.faults, self.read = {t: a + 6 * MS for t, a in self.at.items()}, {}, {}, {}
        self.skip, self.thread = set(), {}

    def note(self, type_, kind=0, thread=MAIN, frame=0, begin=0, end=0, self_=None, detail=0, cpu=0, wall=0, faults=0, depth=0, extra=0):
        self.notes.append((end or begin, freezes.NOTE.pack(type_, kind, thread, frame, begin, end, end - begin if self_ is None else self_,
                                                           detail, cpu, wall, faults, depth, extra)))

    def call(self, kind, begin, length, thread=MAIN, detail=0, depth=0, self_=None):
        self.note(freezes.CALL, K[kind], thread, 0, begin, begin + int(length * MS), self_ if self_ is None else int(self_ * MS), detail, depth=depth)

    def pause(self, begin, length, cpu=0, thread=MAIN):
        self.note(freezes.OUTSIDE, 0, thread, 0, begin, begin + int(length * MS), cpu=int(cpu * 1000), wall=int(length * 1000))

    def write(self, path, torn=b"", opened=START):
        faults = read = 0
        body = b""
        for t in self.at:
            faults, read = faults + self.faults.get(t, 0), read + self.read.get(t, 0)
            if t in self.skip:
                continue
            body += freezes.NOTE.pack(freezes.FRAME, 0, self.thread.get(t, MAIN), t, self.at[t], self.shown[t], self.end[t],
                                      self.busy.get(t, 5000), 0, 0, faults, 0, read)
            body += freezes.NOTE.pack(freezes.FRAME_GPU, 0, 0, t, self.at[t] - MS, 0, self.end[t] - 5 * MS, 0, 0, 1000, 0, 0, self.end[t] - 5 * MS)
        body += b"".join(n for _, n in sorted(self.notes, key=lambda n: n[0]))
        path.write_bytes(freezes.FILE.pack(freezes.MAGIC, 1, freezes.NOTE.size, 1, 4096, 20 * MS, MS, 1 << 28, opened, WALL) + body + torn)
        return path


class StallCheck(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "Stalls-1.bin"

    def one(self, s, **options):
        r = freezes.Recording(s.write(self.path, **options))
        result = freezes.analyse(r)
        self.assertEqual(len(result["gaps"]), 1)
        return result["gaps"][0], result, r

    def test_layout_matches_the_recorder(self):
        patch = (HERE / "patches/61-stall-causes.patch").read_text()
        self.assertEqual((freezes.FILE.size, freezes.NOTE.size), (64, 64))
        kinds = re.search(r"^\+  WMT_STALL_BRIDGE.*?WMT_STALL_API_OTHER", patch, re.M | re.S)[0]
        self.assertEqual(tuple(k.lower() for k in re.findall(r"WMT_STALL_(\w+)", kinds)), tuple(freezes.KINDS))
        types = re.search(r"^\+  WMT_STALL_CALL = 1.*?WMT_STALL_END", patch, re.M | re.S)[0]
        names = re.findall(r"^\+  WMT_STALL_(\w+)", types, re.M)
        self.assertEqual([getattr(freezes, n) for n in names], list(range(1, 11)))

    def test_a_call_on_the_presenting_thread(self):
        s = Session(late={30: 100})
        s.call("api_pipeline", s.at[29] + 2 * MS, 100, detail=0xabc00000001, self_=20)
        s.call("render_pso", s.at[29] + 10 * MS, 80, depth=1)
        g, _, _ = self.one(s)
        self.assertEqual((g.cur.ticket, g.proof, g.cause), (30, "same_thread", "pipeline"))
        self.assertAlmostEqual(g.pieces[0].ns / MS, 100, 1)
        self.assertAlmostEqual(g.left, 0)

    def test_no_note_means_no_cause(self):
        g, result, _ = self.one(Session(late={30: 100}))
        self.assertEqual((g.proof, g.cause), ("none", "unexplained"))
        self.assertIn("cause=unexplained", g.line())
        self.assertGreater(g.left, 99 * MS)
        self.assertEqual(result["totals"][0][0], ("none", "unexplained"))

    def test_a_small_known_part_does_not_name_a_large_gap(self):
        s = Session(late={30: 100})
        s.call("api_resource", s.at[29] + 2 * MS, 30)
        g, result, _ = self.one(s)
        self.assertEqual(g.cause, "unexplained")
        self.assertAlmostEqual(g.left / MS, 70, 1)
        self.assertRegex(g.line(), r"cause=unexplained .*also_resource_ms=30\.0 unexplained_ms=70\.0")
        self.assertEqual({k: round(ms) for k, ms, _ in result["totals"]}, {("none", "unexplained"): 70, ("same_thread", "resource"): 30})

    def test_short_calls_explain_only_what_their_number_allows(self):
        for calls, cause, between in ((4000, "between_calls", 105), (30, "unexplained", 30)):
            s = Session(late={30: 100})
            s.note(freezes.SUM, 255, frame=30, begin=s.at[29], end=s.at[30], self_=5 * MS, detail=calls)
            s.note(freezes.SUM, K["api_record"], frame=30, begin=s.at[29], end=s.at[30], self_=5 * MS, detail=calls, extra=5 * MS)
            g, _, _ = self.one(s)
            self.assertEqual(g.cause, cause)
            self.assertEqual([round(p.ns / MS) for p in g.pieces if p.cause == "between_calls"], [between])
        # The same time inside the short calls is DXMT's, and named after them.
        s = Session(late={30: 100})
        s.note(freezes.SUM, 255, frame=30, self_=100 * MS, detail=4000)
        s.note(freezes.SUM, K["api_allocator"], frame=30, self_=100 * MS, detail=4000, extra=100 * MS)
        g, _, _ = self.one(s)
        self.assertEqual((g.proof, g.cause), ("same_thread", "allocator"))

    def test_a_busy_worker_is_only_an_overlap(self):
        s = Session(late={30: 100})
        s.call("api_pipeline", s.at[29], 105, thread=WORKER)
        g, _, _ = self.one(s)
        self.assertEqual(g.cause, "unexplained")
        self.assertEqual([(c, t) for _, c, t in g.overlaps], [("pipeline", WORKER)])

    def test_a_game_that_waits_for_its_own_worker_gets_a_hint(self):
        for end, hint in ((101.8, "pipeline"), (90, None), (130, None)):
            s = Session(late={30: 100})
            s.pause(s.at[29] + 2 * MS, 100)
            s.call("api_pipeline", s.at[29] + 3 * MS, end - 3, thread=WORKER)
            g, result, r = self.one(s)
            self.assertEqual((g.proof, g.cause, g.pieces[0].detail.get("ended_with")), ("outside", "game_waiting", hint))
            self.assertEqual("ended_with=pipeline by_thread=2" in g.line(), hint is not None)
            self.assertTrue(g.overlaps)  # Never promoted to a cause.
            text = io.StringIO()
            freezes.report(r, result, out=text)
            self.assertEqual("The game may have waited for it" in text.getvalue(), hint is not None)

    def test_a_worker_whose_list_this_frame_needed(self):
        s = Session(late={30: 100})
        s.pause(s.at[29] + 2 * MS, 100)
        s.call("api_pipeline", s.at[29] + 3 * MS, 98, thread=WORKER)
        s.note(freezes.LIST, thread=MAIN, frame=30, begin=s.at[30] - MS, end=s.at[29] + 102 * MS, self_=0, detail=WORKER)
        g, _, _ = self.one(s)
        self.assertEqual((g.proof, g.cause), ("via_list", "pipeline"))

    def test_the_game_itself(self):
        for cpu, word in ((0, "game_waiting"), (100, "game_working"), (45, "game_mixed")):
            s = Session(late={30: 100})
            s.pause(s.at[29] + 2 * MS, 100, cpu)
            g, _, _ = self.one(s)
            self.assertEqual((g.proof, g.cause), ("outside", word))
            self.assertEqual(freezes.side(g.proof), "outside DXMT")

    def test_display_and_gpu_after_the_present(self):
        s = Session()
        for t in range(30, 61):
            s.shown[t] += 40 * MS
        g, _, _ = self.one(s)
        self.assertEqual((g.cur.ticket, g.proof, g.cause), (30, "display", "display"))
        for busy, word in ((45000, "gpu_work"), (5000, "gpu_late")):
            s = Session()
            s.end[30], s.shown[30], s.busy[30] = s.end[30] + 40 * MS, s.shown[30] + 40 * MS, busy
            for t in range(31, 61):
                s.end[t], s.shown[t] = s.end[t] + 40 * MS, s.shown[t] + 40 * MS
            g, _, _ = self.one(s)
            self.assertEqual((g.proof, g.cause), ("gpu", word))

    def test_two_causes_share_one_gap(self):
        s = Session(late={30: 100})
        s.call("api_pipeline", s.at[29] + 2 * MS, 60)
        s.pause(s.at[29] + 62 * MS, 40)
        g, result, _ = self.one(s)
        self.assertEqual([(p.proof, p.cause, round(p.ns / MS)) for p in g.pieces], [("same_thread", "pipeline", 60), ("outside", "game_waiting", 40)])
        self.assertAlmostEqual(sum(ms for _, ms, _ in result["totals"]), 100, 1)

    def test_nothing_is_measured_across_a_lost_ticket(self):
        s = Session(late={30: 100})
        s.skip.add(29)
        r = freezes.Recording(s.write(self.path))
        result = freezes.analyse(r)
        self.assertEqual((result["gaps"], result["missing"]), ([], 1))

    def test_a_frame_that_was_never_shown_lengthens_the_gap(self):
        s = Session()
        s.shown[30] = s.shown[31] = 0
        g, result, _ = self.one(s)
        self.assertEqual((g.prev.ticket, g.cur.ticket, result["hidden"], round(g.ns / MS)), (29, 32, 2, 30))

    def test_an_abrupt_end(self):
        s = Session(late={30: 100})
        s.call("api_heap", s.at[29] + 2 * MS, 100)
        g, _, r = self.one(s, torn=b"x" * 40)
        self.assertEqual((g.cause, r.torn), ("resource", 40))
        self.path.write_bytes(b"LABSTALL")
        with self.assertRaises(ValueError):
            freezes.Recording(self.path)

    def test_fights_and_scene_changes_stay_apart(self):
        s = Session(300, {130: 60, 230: 200})
        s.pause(s.at[129] + 2 * MS, 60)
        s.pause(s.at[229] + 2 * MS, 200)
        r = freezes.Recording(s.write(self.path))
        result = freezes.analyse(r, freezes.ranges("1-2"), freezes.ranges("2-4"))
        self.assertEqual([(g.place, round(g.ns / MS)) for g in result["gaps"]], [("fight", 70), ("scene", 210)])
        self.assertEqual((round(result["rates"]["fight"]["longest_ms"]), round(result["rates"]["scene"]["longest_ms"])), (70, 210))
        text = io.StringIO()
        freezes.report(r, result, out=text)
        self.assertIn("outside:game_waiting", text.getvalue())
        self.assertNotIn("guessed", text.getvalue())

    def test_the_pass_reader_shows_the_cause(self):
        s = Session(late={30: 100})
        s.call("api_pipeline", s.at[29] + 2 * MS, 100)
        s.write(self.path)
        frames = [pack(t, QUIET, s.at[t] + 3375, s.shown[t] - 250) for t in s.at]  # as the two recorders do
        first = self.path.with_name("Passes-1.bin")
        first.write_bytes(capture(frames[:8]))
        # The game is the second process and also wrote the second stall record.
        self.path.rename(self.path.with_name("Stalls-1.bin.1"))
        other = Session(20)
        other.at = {t: a + 2 * MS for t, a in other.at.items()}
        other.write(self.path)
        first.with_name("Passes-1.bin.1").write_bytes(capture(frames))
        good, _ = passes.usable(first)
        self.assertEqual((len(good[0].frames), list(good[0].known)), (60, [30]))
        self.assertTrue(good[0].known[30].startswith("pipeline proof=same_thread"))
        out = subprocess.run([sys.executable, "-IB", str(HERE / "passes.py"), str(first), "--quiet", "t1:t28", "--combat", "t31:t60"],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("The driver named a cause for 1.", out.stdout)
        self.assertRegex(out.stdout, r"t30 .*\| pipeline proof=same_thread")


if __name__ == "__main__":
    unittest.main()
