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
US, POOL = 1000, range(21, 27)


class Session:
    """Frames every 10 ms, shown 15 ms after their request, with 5 ms of GPU work.

    Between two presents the thread makes 9000 short calls worth 1 ms. The rest is the game's work between them.
    """

    def __init__(self, count=60, late=None, step=10, plain=True):
        self.notes, self.at, self.shown, self.step, self.plain = [], {}, {}, step, plain
        at = START
        for t in range(1, count + 1):
            at += (step + (late or {}).get(t, 0)) * MS
            self.at[t], self.shown[t] = at, at + 15 * MS
        self.end, self.busy = {t: a + 6 * MS for t, a in self.at.items()}, {t: 5000 for t in self.at}
        self.skip, self.thread, self.faults, self.read, self.lost, self.asked = set(), {}, {}, {}, {}, {}
        self.version, self.limit, self.inside, self.pages = 2, 1 << 28, {}, {}

    def frame(self, begin):
        return next((t for t, a in self.at.items() if a > begin), len(self.at))

    def note(self, type_, kind=0, thread=MAIN, frame=0, begin=0, end=0, self_=None, detail=0, cpu=0, wall=0, faults=0, depth=0, extra=0, written=0):
        self.notes.append((written or end or begin, freezes.NOTE.pack(type_, kind, thread, frame, begin, end, max(0, end - begin) if self_ is None else self_,
                                                                      detail, cpu, wall, faults, depth, extra)))

    def call(self, kind, begin, length, thread=MAIN, detail=0, depth=0, self_=None):
        t = self.frame(begin)
        if not depth:
            self.inside[thread, t] = self.inside.get((thread, t), 0) + int(length * MS)
        self.note(freezes.CALL, K[kind], thread, t, begin, begin + int(length * MS), self_ if self_ is None else int(self_ * MS), detail, depth=depth)

    def pause(self, begin, length, cpu=0, thread=MAIN, wall=0):
        self.note(freezes.OUTSIDE, 0, thread, self.frame(begin), begin, begin + int(length * MS), cpu=int(cpu * 1000), wall=int((wall or length) * 1000))

    def short(self, begin, length, calls, inside, kind="api_record", thread=MAIN):
        """The totals of a thread for one frame: its number of calls and the time in them."""
        t, end = self.frame(begin), begin + int(length * MS)
        for k, extra in ((255, 0), (K[kind], int(inside * MS))):
            self.note(freezes.SUM, k, thread, t, begin, end, int(inside * MS) + (self.inside.get((thread, t), 0) if k == 255 else 0), calls, extra=extra)

    def list(self, frame, closed, thread=WORKER, pipeline=0, maker=0, by=MAIN, opened=None):
        self.note(freezes.LIST, 0, by, frame, opened or closed - MS, closed, pipeline, thread, extra=maker)

    def crew(self, frame, wake, before=9, but=()):
        """A pool sleeps until a moment. Then six threads and the main thread each record a list, and one of the six presents."""
        for i, t in enumerate(t for t in POOL if t not in but):
            self.pause(self.at[frame - 1] - before * MS, (wake - self.at[frame - 1]) / MS + before, 2, thread=t)
            self.list(frame, wake + (300 + 30 * i) * US, t, by=self.thread[frame], opened=wake + 20 * US)
        self.list(frame, wake + 280 * US, MAIN, by=self.thread[frame], opened=wake + 5 * US)

    def fence(self, frame, fired):
        self.note(freezes.ARM, 0, MAIN, frame, self.at[frame - 1] + MS, detail=0x77 + frame, extra=frame)
        self.note(freezes.FIRE, 0, WORKER, 0, fired, detail=0x77 + frame, extra=frame)

    def later(self, frame, gpu=0, display=0):
        """From this frame on everything is shown later, because of more GPU work in this frame or a slower display."""
        self.busy[frame] += int(gpu * 1000)
        for t in range(frame, len(self.at) + 1):
            self.end[t], self.shown[t] = self.end[t] + int(gpu * MS), self.shown[t] + int((gpu + display) * MS)

    def write(self, path, torn=b"", opened=START):
        faults = read = lost = pages = 0
        asked, order = 2, list(self.notes)
        for t in self.at:
            if self.plain and t > 1:
                inside = MS + self.inside.get((MAIN, t), 0)
                for kind, self_, extra in ((255, inside, 0), (K["api_record"], MS, MS)):
                    order.append((self.at[t], freezes.NOTE.pack(freezes.SUM, kind, self.thread.get(t, MAIN), t, self.at[t - 1], self.at[t], self_, 9000,
                                                                0, 0, 0, 0, extra)))
        for t in self.at:
            faults, read, lost = faults + self.faults.get(t, 0), read + self.read.get(t, 0), lost + self.lost.get(t, 0)
            asked, pages = max(asked, self.asked.get(t, 0)), pages + self.pages.get(t, 0)
            if t in self.skip:
                continue
            when, begin = self.shown[t] or self.at[t] + 15 * MS, self.end[t] - self.busy[t] * 1000
            order.append((when, freezes.NOTE.pack(freezes.FRAME, 0, self.thread.get(t, MAIN), t, self.at[t], self.shown[t], self.end[t],
                                                  self.busy[t], 0, 0, faults, pages, read)))
            order.append((when, freezes.NOTE.pack(freezes.FRAME_GPU, 0, asked if self.version > 1 else self.thread.get(t, MAIN), t,
                                                  self.at[t] - MS, 0, begin, 0, 0, 1000, 0, lost, min(begin, self.at[t] - MS))))
        path.write_bytes(freezes.FILE.pack(freezes.MAGIC, self.version, freezes.NOTE.size, 1, 4096, 20 * MS, MS, self.limit, opened, WALL) +
                         b"".join(n for _, n in sorted(order, key=lambda n: n[0])) + torn)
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

    def said(self, s, where, proof, cause, **detail):
        """The one gap has this name, on this side."""
        g, result, r = self.one(s)
        self.assertEqual((g.side, g.proof, g.cause), (where, proof, cause), g.line())
        top = g.pieces[0].detail if g.pieces else {}
        self.assertEqual({k: top.get(k) for k in detail}, detail, g.line())
        text = io.StringIO()
        freezes.report(r, result, out=text)
        return g, text.getvalue()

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
        g, text = self.said(s, "inside DXMT", "same_thread", "pipeline", slowest="00000abc+00000001")
        self.assertEqual((g.cur.ticket, round(g.pieces[0].ns / MS), round(g.left / MS)), (30, 100, 0))
        self.assertIn("Every thread, note and present was recorded.", text)

    def test_no_note_means_no_cause(self):
        g, result, _ = self.one(Session(late={30: 100}, plain=False))
        self.assertEqual((g.proof, g.cause, g.side), ("none", "unexplained", "unknown"))
        self.assertIn("cause=unexplained", g.line())
        self.assertGreater(g.left, 99 * MS)
        self.assertEqual(result["totals"][0][0], ("unknown", "none", "unexplained"))

    def test_a_small_known_part_does_not_name_a_large_gap(self):
        s = Session(late={30: 100}, plain=False)
        s.call("api_resource", s.at[29] + 2 * MS, 30)
        g, result, _ = self.one(s)
        self.assertEqual(g.cause, "unexplained")
        # No usual frame has details, so 10 of the 30 ms may be there in every frame.
        self.assertRegex(g.line(), r"cause=unexplained .*also_resource_ms=20\.0 unexplained_ms=80\.0")
        self.assertEqual({k[2]: round(ms) for k, ms, _ in result["totals"]}, {"unexplained": 80, "resource": 20})

    def test_short_calls_explain_only_what_their_number_allows(self):
        for calls, cause, between in ((4000, "between_calls", 105), (30, "unexplained", 30)):
            s = Session(late={30: 100}, plain=False)
            s.short(s.at[29], 110, calls, 5)
            g, _, _ = self.one(s)
            self.assertEqual((g.cause, [round(p.ns / MS) for p in g.pieces if p.cause == "between_calls"]), (cause, [between - 10]))
        # The same time inside the short calls is DXMT's, and named after them.
        s = Session(late={30: 100}, plain=False)
        s.short(s.at[29], 110, 4000, 100, "api_allocator")
        self.said(s, "inside DXMT", "same_thread", "allocator")

    # Work that is there in every frame.

    def test_steady_work_is_not_the_cause_of_more_gpu_work(self):
        for late, where, proof, cause in ((dict(gpu=12), "GPU", "gpu", "gpu_work"), (dict(display=14), "after the frame", "display", "display")):
            s = Session(step=16)
            for t in range(2, 61):
                s.pause(s.at[t - 1] + MS, 14, 14)
            s.later(30, **late)
            g, _ = self.said(s, where, proof, cause)
            self.assertEqual([round(ns / MS) for _, ns in g.share], [sum(late.values())])

    def test_a_fight_with_more_gpu_work_names_the_gpu(self):
        # Only every 64th usual frame has details, as the recorder keeps them.
        s = Session(2000, {t: 6 for t in range(1200, 2001)})
        slow = list(range(1210, 1990, 16))
        for t in s.at:
            if t > 1 and (t % 64 == 0 or t in slow):
                s.pause(s.at[t - 1] + MS, 8 + 6 * (t >= 1200), 8 + 6 * (t >= 1200))
        for i, t in enumerate(slow):
            s.busy[t] += 10000 + 70 * i
            s.end[t], s.shown[t] = s.end[t] + s.busy[t] * 1000 - 5 * MS, s.shown[t] + s.busy[t] * 1000 - 5 * MS
        result = freezes.analyse(freezes.Recording(s.write(self.path)))
        self.assertEqual({(g.side, g.cause) for g in result["gaps"]}, {("GPU", "gpu_work")})
        self.assertEqual(len(result["gaps"]), len(slow))
        self.assertEqual({k[0] for k, ms, _ in result["totals"] if ms > 1}, {"GPU"})

    def test_a_pipeline_in_every_frame_is_not_the_cause_of_a_pause(self):
        s = Session(late={30: 20}, step=20)
        for t in range(2, 61):
            s.call("api_pipeline", s.at[t - 1] + MS, 16)
        s.pause(s.at[29] + 18 * MS, 20, 20)
        g, _ = self.said(s, "outside DXMT", "outside", "game_working")
        self.assertEqual([(p.cause, round(ns / MS)) for p, ns in g.share], [("game_working", 20)])

    def test_presents_that_are_always_skipped_are_usual(self):
        s = Session(120, {60: 100})
        for t in range(1, 121, 2):
            s.shown[t] = 0
        s.pause(s.at[59] + 2 * MS, 100, 100)
        g, _ = self.said(s, "outside DXMT", "outside", "game_working")
        self.assertEqual((round(g.usual.interval / MS), [p.cause for p in g.pieces]), (20, ["game_working"]))

    # What another thread did.

    def test_a_busy_worker_is_only_an_overlap(self):
        s = Session(late={30: 100}, plain=False)
        s.call("api_pipeline", s.at[29], 105, thread=WORKER)
        g, _ = self.said(s, "unknown", "none", "unexplained")
        self.assertEqual([(c, t) for _, c, t in g.overlaps], [("pipeline", WORKER)])

    def waiting(self, end=101.8, kind="api_pipeline", begin=3):
        """The presenting thread waits for 100 ms. A worker is in one call until the given time."""
        s = Session(late={30: 100})
        s.pause(s.at[29] + 2 * MS, 100)
        s.call(kind, s.at[29] + begin * MS, end - begin, thread=WORKER)
        return s

    def test_a_list_or_pipeline_that_ended_the_pause_is_the_cause(self):
        s = self.waiting()
        s.list(30, s.at[29] + int(101.9 * MS))
        self.said(s, "inside DXMT", "via_list", "pipeline", thread=WORKER)
        s = self.waiting()
        s.list(30, s.at[30] - MS, MAIN, s.at[29] + int(101.8 * MS), WORKER)
        self.said(s, "inside DXMT", "via_pipeline", "pipeline", thread=WORKER)

    def test_background_work_that_ended_long_before_is_an_overlap(self):
        for link in ("list", "pipeline"):
            # After its call the worker slept, so nothing it did can have ended the pause.
            s = self.waiting(end=68)
            s.pause(s.at[29] + 68 * MS, 200, thread=WORKER)
            closed = s.at[29] + 68 * MS
            s.list(30, *(closed,) if link == "list" else (s.at[30] - MS, MAIN, closed, WORKER))
            g, _ = self.said(s, "outside DXMT", "outside", "game_waiting")
            self.assertEqual([(c, round(ns / MS)) for ns, c, _ in g.overlaps], [("pipeline", 65)])
            # Without a record of the time after it, nobody knows.
            s = self.waiting(end=68)
            s.list(30, *(closed,) if link == "list" else (s.at[30] - MS, MAIN, closed, WORKER))
            self.said(s, "undecided", "undecided", "game_waiting", busy_in="pipeline")

    def test_a_link_covers_only_the_time_that_the_worker_took(self):
        s = self.waiting(begin=72)
        s.pause(s.at[28], 72 + 10, thread=WORKER)
        s.list(30, s.at[29] + 102 * MS)
        g, _ = self.said(s, "outside DXMT", "via_list", "game_waiting")
        self.assertEqual([(p.cause, round(p.ns / MS)) for p in g.pieces], [("game_waiting", 70), ("pipeline", 30)])

    def test_game_code_on_a_worker_is_not_dxmt(self):
        s = Session(late={30: 100})
        s.pause(s.at[29] + 2 * MS, 100)
        s.pause(s.at[29] + 2 * MS, 99, 99, thread=WORKER)
        s.list(30, s.at[29] + 102 * MS)
        self.said(s, "outside DXMT", "via_list", "game_working", thread=WORKER)
        # Or between thousands of tiny calls.
        s = Session(late={30: 100})
        s.pause(s.at[29] + 2 * MS, 100)
        s.short(s.at[29] + 2 * MS, 100, 4000, 2, thread=WORKER)
        s.list(30, s.at[29] + 102 * MS)
        self.said(s, "outside DXMT", "via_list", "between_calls", thread=WORKER)

    def test_a_worker_without_notes_explains_nothing(self):
        s = Session(late={30: 100})
        s.pause(s.at[29] + 2 * MS, 100)
        s.list(30, s.at[29] + 102 * MS)
        g, _ = self.said(s, "unknown", "none", "unexplained")
        self.assertEqual(g.pieces, [])
        # The list came from a thread without a slot.
        s = Session(late={30: 100})
        s.pause(s.at[29] + 2 * MS, 100)
        s.list(30, s.at[29] + 102 * MS, 0)
        self.said(s, "undecided", "undecided", "game_waiting", not_recorded="threads")

    def test_a_wait_without_a_link_is_undecided_when_a_worker_was_in_dxmt(self):
        g, text = self.said(self.waiting(), "undecided", "undecided", "game_waiting", ended_with="pipeline", by_thread=WORKER)
        self.assertTrue(g.overlaps)
        self.assertIn("The game may have waited for it", text)
        # Also when the game computes for 2 ms after it woke up.
        s = Session(late={30: 100})
        s.pause(s.at[29] + 2 * MS, 100, 2)
        s.call("api_resource", s.at[29] + 3 * MS, 97, thread=WORKER)
        self.said(s, "undecided", "undecided", "game_waiting", ended_with="resource")
        # Also when the worker is in many short calls.
        s = Session(late={30: 100})
        s.pause(s.at[29] + 2 * MS, 100)
        s.short(s.at[29] + 2 * MS, 100, 200000, 95, "api_descriptors", WORKER)
        self.said(s, "undecided", "undecided", "game_waiting", ended_with="descriptors")
        # A call that goes on, or one that covered little of the pause, can not have ended it.
        s = self.waiting(end=130)
        self.said(s, "undecided", "undecided", "game_waiting", ended_with=None)
        s = self.waiting(begin=80)
        self.said(s, "outside DXMT", "outside", "game_waiting")

    # The GPU and its fences.

    def test_a_fence_is_gpu_time_only_while_the_gpu_worked(self):
        s = Session(late={30: 100})
        s.pause(s.at[29] + 2 * MS, 100)
        s.fence(30, s.at[29] + int(101.9 * MS))
        s.end[29], s.busy[29], s.shown[29] = s.at[29] + 101 * MS, 100000, s.at[29] + 15 * MS
        self.assertEqual(self.one(s)[0].pieces[0].cause, "fence_event")
        # The GPU did nothing. A worker was late to signal it.
        s = self.waiting()
        s.fence(30, s.at[29] + int(101.9 * MS))
        g, _ = self.said(s, "undecided", "undecided", "idle_gpu_wait", ended_with="pipeline")
        self.assertNotIn("GPU", [freezes.side(p) for p in g.pieces if p.ns > 6 * MS])

    def test_a_fence_wait_ends_where_the_fence_fired(self):
        s = Session(late={30: 100})
        s.pause(s.at[29] + 2 * MS, 100, 70)
        s.fence(30, s.at[29] + 32 * MS)
        g, _ = self.said(s, "outside DXMT", "outside", "game_working")
        self.assertEqual(round(g.pieces[0].ns / MS), 70)

    def test_the_frame_latency_object(self):
        # It is released in every frame, so the time after it has to match the CPU time. The GPU was busy, so nobody knows about the other wait.
        for cpu, where, cause in ((8, "GPU", "frame_pacing"), (0, "undecided", "game_waiting")):
            s = Session(late={30: 100})
            s.pause(s.at[29] + 2 * MS, 100, cpu)
            s.note(freezes.PACE, begin=s.at[29] + 94 * MS)
            s.end[29], s.busy[29] = s.at[29] + 94 * MS, 98000
            s.shown[29] = s.at[29] + 15 * MS
            g, _, _ = self.one(s)
            self.assertEqual((freezes.side(g.pieces[0]), g.pieces[0].cause), (where, cause))

    def test_display_and_gpu_after_the_present(self):
        s = Session()
        s.later(30, display=40)
        self.assertEqual(self.said(s, "after the frame", "display", "display")[0].cur.ticket, 30)
        s = Session()
        s.later(30, gpu=40)
        self.said(s, "GPU", "gpu", "gpu_work")
        # The GPU started late and nothing says why.
        s = Session()
        s.later(30, gpu=40)
        s.busy[30] = 5000
        self.said(s, "undecided", "undecided", "gpu_late")

    def test_a_present_that_blocks_after_its_time_was_taken(self):
        s = Session()
        s.later(30, gpu=60)
        s.busy[30] = 5000
        for t in range(31, 61):
            s.at[t] += 60 * MS
        s.end.update({t: s.at[t] + 6 * MS for t in range(31, 61)})
        s.shown.update({t: s.at[t] + 15 * MS for t in range(31, 61)})
        s.call("api_present", s.at[30] - MS // 10, 60)
        s.call("commit", s.at[30], 59, depth=1)
        r = freezes.Recording(s.write(self.path))
        g = freezes.analyse(r)["gaps"][0]
        self.assertEqual((g.cur.ticket, g.side, g.proof, g.cause), (30, "inside DXMT", "same_thread", "present"), g.line())

    def queue(self, count=12, extra=25, step=10):
        """Frames that each add GPU work. The queue never runs dry, and two frames later the game has to wait for it."""
        s = Session(80)
        for t in range(30, 30 + count):
            s.busy[t] += extra * 1000
        for t in range(2, 81):  # The GPU takes one frame after the other. The game stays two frames ahead.
            s.at[t] = max(s.at[t - 1] + step * MS, s.end[t - 2] + 2 * MS if t > 2 else 0)
            s.end[t] = max(s.end[t - 1], s.at[t] - 4 * MS) + s.busy[t] * 1000
            s.shown[t] = s.end[t] + 3 * MS
        return s

    def test_a_gpu_queue_that_never_runs_dry_is_busy(self):
        for how in ("fence", "drawable", "poll", "sleep"):
            s = self.queue()
            for t in range(3, 81):
                wait = (s.end[t - 2] - s.at[t - 1]) / MS
                if wait < 1:
                    continue
                if how == "fence":
                    s.fence(t, s.end[t - 2])
                    s.pause(s.at[t - 1] + MS // 10, wait, .05)
                elif how == "drawable":
                    s.call("drawable", s.at[t - 1], wait)
                elif how == "sleep":  # It asks for the fence value between naps.
                    for i in range(int(wait / 1.5)):
                        s.pause(s.at[t - 1] + int((.1 + 1.5 * i) * MS), 1.4, .02)
            r = freezes.Recording(s.write(self.path))
            # In the middle of the burst the GPU never stopped.
            self.assertGreater(r.gpu(s.at[33], s.at[38]) / (s.at[38] - s.at[33]), .97)
            gaps = freezes.analyse(r)["gaps"]
            self.assertGreater(len(gaps), 5)
            for g in gaps:
                self.assertIn(g.side, ("GPU", "undecided") if how in ("poll", "sleep") else ("GPU",), (how, g.line()))

    def test_an_idle_gpu_is_not_busy(self):
        r = freezes.Recording(Session(late={30: 100}).write(self.path))
        a, b = r.by_ticket[29].gpu_end, r.by_ticket[30].gpu_end
        self.assertEqual(round(r.gpu(a, b) / MS), 5)

    def test_a_fence_and_then_work_in_one_pause(self):
        # It waited 60 ms for the GPU and computed for 40 ms before its next call.
        s = Session(late={30: 100})
        s.pause(s.at[29] + 2 * MS, 100, 40)
        s.fence(30, s.at[29] + 62 * MS)
        s.end[29], s.busy[29] = s.at[29] + 62 * MS, 66000
        parts = lambda: [(p.cause, round(p.ns / MS)) for p in self.one(s)[0].pieces if p.ns > 5 * MS and p.proof != "display"]
        self.assertEqual(parts(), [("fence_event", 60), ("game_working", 40)])
        s = Session(late={30: 100})
        s.pause(s.at[29] + 2 * MS, 100, 70)
        s.fence(30, s.at[29] + 32 * MS)
        s.end[29], s.busy[29] = s.at[29] + 32 * MS, 36000
        self.assertEqual(parts(), [("game_working", 70), ("fence_event", 30)])

    def test_a_thread_that_spins_until_a_worker_is_done(self):
        s = Session(late={30: 100})
        s.pause(s.at[29] + 2 * MS, 100, 100)
        s.call("api_pipeline", s.at[29] + 3 * MS, 98, thread=WORKER)
        s.list(30, s.at[29] + int(101.5 * MS))
        self.said(s, "undecided", "undecided", "game_working", ended_with="pipeline", by_thread=WORKER)

    def test_several_workers_in_turn(self):
        s = Session(late={30: 100})
        s.pause(s.at[29] + 2 * MS, 100)
        for i in range(4):
            s.call("api_pipeline", s.at[29] + (3 + 24 * i) * MS, 24, thread=6 + i)
        self.said(s, "undecided", "undecided", "game_waiting", busy_in="pipeline", by_threads=4)

    def test_a_call_that_goes_on_cannot_have_ended_the_wait(self):
        _, text = self.said(self.waiting(end=130), "undecided", "undecided", "game_waiting", still_in="pipeline", busy_in=None)
        self.assertIn("The game cannot have waited for its result", text)

    def test_two_waits_keep_their_hints_apart(self):
        s = Session(late={30: 100})
        s.pause(s.at[29] + 2 * MS, 60)
        s.pause(s.at[29] + 62 * MS, 40)
        s.call("api_pipeline", s.at[29] + 2 * MS, 59.8, thread=WORKER)
        s.call("api_resource", s.at[29] + 62 * MS, 70, thread=WORKER + 1)
        _, text = self.said(s, "undecided", "undecided", "game_waiting", ended_with="pipeline", by_thread=WORKER, still_in=None, hint_share=.6)
        self.assertRegex(text, r"Up to [56]\d\.\d ms of the undecided time .* and ended as that did")
        self.assertNotIn("stayed there afterwards", text)

    # The display.

    def test_rounding_to_whole_refreshes_is_left_out_and_said(self):
        # A steady 18 ms on a 120 Hz display: 16.7 ms, and 25.0 ms now and then.
        s, refresh = Session(200, step=18), 1e9 / 119.99
        s.end = {t: a + 6 * MS for t, a in s.at.items()}
        s.shown = {t: START + int((int((e - START) / refresh) + 1) * refresh) for t, e in s.end.items()}
        r = freezes.Recording(s.write(self.path))
        result = freezes.analyse(r)
        self.assertGreater(len(result["small"]), 20)
        self.assertEqual((result["gaps"], result["totals"]), ([], []))
        text = io.StringIO()
        freezes.report(r, result, out=text)
        self.assertIn(f"LEFT OUT: {len(result['small'])} more intervals over 25 ms", text.getvalue())
        self.assertIn("rounding=1", result["small"][0].line())
        text = passes.causes([result["small"][0].line().encode()])
        self.assertEqual((len(text), passes.named([dict(cause=c) for c in text.values()])), (1, 0))  # The pass report does not count it.

    def test_a_late_frame_is_never_left_out_as_rounding(self):
        # The same 10 ms, but of GPU work.
        s = Session(step=16)
        s.later(30, gpu=10)
        self.said(s, "GPU", "gpu", "gpu_work")

    def test_pictures_that_the_display_held_back(self):
        # The GPU keeps its pace. One picture comes 20 ms late and the next ones follow at the refresh rate.
        s = Session()
        s.shown[30] += 20 * MS
        for t in range(31, 61):
            s.shown[t] = max(s.shown[t], s.shown[t - 1] + 8 * MS)
        g, text = self.said(s, "after the frame", "display", "display")
        self.assertEqual(g.cur.ticket, 30)
        self.assertRegex(text, r"Late pictures: in 1 gaps .* the display was late, not the frame.*29\.0 ms after that \(usually 9\.0\)")

    def test_an_early_present_is_not_a_late_gpu(self):
        # The present came 6 ms early. The GPU ended on time, and the picture came 20 ms late.
        s = Session()
        s.at[30] -= 6 * MS
        s.shown[30] += 20 * MS
        for t in range(31, 61):
            s.shown[t] = max(s.shown[t], s.shown[t - 1] + 8 * MS)
        g, _ = self.said(s, "after the frame", "display", "display")
        self.assertEqual([(p.cause, round(p.ns / MS)) for p in g.pieces], [("display", 20)])

    # Pipelines in the background.

    def test_background_pipelines(self):
        s = Session(400, {t: 15 for t in range(50, 130, 10)})
        for k in range(2):
            at = s.at[20] + k * 7 * MS
            for i in range(20):
                n = 64 if i < 19 else 200
                s.call("api_pipeline", at, n, thread=6 + k, detail=0xabc00000000 | (i % 19 if k else i + 100))
                s.call("shader", at, 10, thread=6 + k, depth=1)
                s.call("render_pso", at + 10 * MS, n - 11, thread=6 + k, depth=1)
                at += (n + 1) * MS
        s.pause(s.at[49], 24, 1)  # One late frame waits, but not for a pipeline.
        r = freezes.Recording(s.write(self.path))
        c = freezes.analyse(r)["compiling"]
        self.assertEqual((c["all"]["count"], c["distinct"], c["repeated"], round(c["repeated_s"], 2)), (40, 39, 1, .2))
        self.assertEqual({t: (v["count"], v["median_ms"], v["p95_ms"], v["longest_ms"], round(v["total_s"], 3)) for t, v in c["threads"].items()},
                         {t: (20, 64, 64, 200, 1.416) for t in (6, 7)})
        self.assertEqual({k: round(v, 2) for k, v in c["split_s"].items()},
                         {"shader conversion": .4, "Metal render pipeline": 2.39, "DXMT itself": 2.83, "short calls, not split": 0})
        self.assertEqual(sum(v["frames"] for v in c["beside"].values()), 399)
        self.assertGreater(c["beside"][2]["late_per_minute"], 0)
        self.assertEqual((c["beside"][0]["late_per_minute"], c["late"]["drew_with_one_that_ended_inside"]), (0, 0))
        self.assertGreater(c["late"]["frames"], 5)
        text = io.StringIO()
        freezes.report(r, freezes.analyse(r), out=text)
        self.assertIn("39 different shader combinations. 1 pipelines used one again", text.getvalue())
        self.assertRegex(text.getvalue(), r"\n +1 +\d+ .*too few +too few\n")
        # The thread that presents is not the background, and a short build says nothing.
        s = Session(late={30: 100})
        s.call("api_pipeline", s.at[29] + 2 * MS, 100)
        self.assertIsNone(self.one(s)[1]["compiling"])

    # The game itself.

    def test_the_game_itself(self):
        for cpu, word in ((0, "game_waiting"), (100, "game_working")):
            s = Session(late={30: 100})
            s.pause(s.at[29] + 2 * MS, 100, cpu)
            self.said(s, "outside DXMT", "outside", word)
        s = Session(late={30: 100})
        s.pause(s.at[29] + 2 * MS, 100, 45)
        g, _ = self.said(s, "outside DXMT", "outside", "game_waiting")
        self.assertEqual([(p.cause, round(p.ns / MS)) for p in g.pieces], [("game_waiting", 55), ("game_working", 45)])

    def test_new_memory_belongs_to_the_thread_that_made_the_buffer(self):
        # The count is for the whole process. A loader on another thread can have touched it.
        s = Session(late={30: 100})
        s.pause(s.at[29] + 2 * MS, 100, 100)
        s.faults[30] = 512 << 8
        _, text = self.said(s, "outside DXMT", "outside", "game_working")
        self.assertIn("512 MiB of memory touched for the first time by some thread", text)
        s.note(freezes.CALL, K["api_resource"], MAIN, 30, s.at[29] + MS, s.at[29] + 2 * MS, detail=1 << 63 | 512 << 20)
        self.said(s, "outside DXMT", "outside", "first_writes", created_mib=512)

    def test_two_causes_share_one_gap(self):
        s = Session(late={30: 100})
        s.call("api_pipeline", s.at[29] + 2 * MS, 60)
        s.pause(s.at[29] + 62 * MS, 40)
        g, result, _ = self.one(s)
        self.assertEqual([(p.proof, p.cause, round(p.ns / MS)) for p in g.pieces], [("same_thread", "pipeline", 60), ("outside", "game_waiting", 40)])
        self.assertAlmostEqual(sum(ms for _, ms, _ in result["totals"]), 100, 1)

    def test_no_single_cause(self):
        s = Session(late={30: 100})
        for i, kind in enumerate(("api_pipeline", "api_resource", "api_execute")):
            s.call(kind, s.at[29] + (2 + 33 * i) * MS, 33)
        g, text = self.said(s, "inside DXMT", "none", "several")  # No single call, but all of it in the renderer.
        self.assertIn("cause=several", g.line())
        self.assertIn("no single cause covers half", text)

    # Waits for the memory lock.

    def locked(self, waits, calls=(), pauses=()):
        s = Session(late={30: 40})
        for thread, begin, ms, holder in waits:
            s.call("api_record", s.at[29] + int(begin * MS), ms, thread=thread)
            s.call("memory_lock", s.at[29] + int(begin * MS), ms, thread=thread, detail=holder, depth=1)
        for thread, begin, ms in calls:
            s.call("api_resource", s.at[29] + int(begin * MS), ms, thread=thread)
            s.call("residency", s.at[29] + int(begin * MS), ms, thread=thread, depth=1)
        for thread, begin, ms in pauses:
            s.pause(s.at[29] + int(begin * MS), ms, thread=thread)
        r = freezes.Recording(s.write(self.path))
        result, text = freezes.analyse(r), io.StringIO()
        freezes.report(r, result, out=text)
        return result, text.getvalue(), [(w["thread"], w["for_frames"], w["holder"], w["holder_call"], round(w["ms"]), round(w["unheld_ms"])) for w in result["locks"]]

    def test_the_memory_lock_and_who_held_it(self):
        result, text, found = self.locked([(MAIN, 5, 30, 4)], [(4, 3, 32)])
        self.assertEqual(found, [(MAIN, True, 4, "residency", 30, 0)])
        self.assertEqual((result["locks"][0]["call"], result["locks"][0]["gap"], round(result["locks"][0]["holder_ms"])), ("api_record", 30, 30))
        self.assertIn("Waits of 1 ms or more for the memory lock: 1, 30 ms together. 1 were in threads that record or present frames, 30 ms.", text)
        self.assertIn("In 1 of these (30 ms) another thread registered new memory with macOS meanwhile.", text)
        self.assertRegex(text, r"30\.0 .* 30 +1  api_record +4  residency +30\.0 +0\.0  30\n")
        self.assertNotIn("woke up late", text)
        # The named holder waits itself, for the one that really has it. A loading thread's wait comes after those of the frame.
        _, _, found = self.locked([(5, 4, 31, 4), (MAIN, 5, 30, 5)], [(4, 3, 32)])
        self.assertEqual(found, [(MAIN, True, 4, "residency", 30, 0), (5, False, 4, "residency", 31, 0)])
        # The named holder had already left. Whoever registers memory has the lock.
        _, _, found = self.locked([(MAIN, 5, 30, 6)], [(4, 4, 31)], [(6, 4, 34)])
        self.assertEqual(found, [(MAIN, True, 4, "residency", 30, 0)])

    def test_a_late_wake_up_from_the_memory_lock(self):
        # The only other thread left DXMT 6 ms into the wait. One that compiles cannot have the lock.
        s = [(MAIN, 5, 30, 6)]
        _, text, found = self.locked(s, pauses=[(6, 11, 29), (6, -20, 20)])
        self.assertEqual(found, [(MAIN, True, 0, "", 30, 24)])
        self.assertIn("For 24 ms no recorded thread can have held the lock, so the waiting thread woke up late.", text)

    # What the recorder missed.

    # A game that presents from a pool of threads.

    def pool(self, late=None, step=10):
        """Another thread presents each frame. The first has nothing to do with the frame but the present."""
        s = Session(late=late, step=step)
        s.thread.update({t: 3 + t % 4 for t in s.at})
        return s

    def test_the_frame_is_followed_on_the_thread_that_presents_it(self):
        s = self.pool({30: 100})
        s.call("api_execute", s.at[29] + 2 * MS, 100, thread=s.thread[30])
        g, text = self.said(s, "inside DXMT", "same_thread", "submit")
        self.assertTrue(g.moved)
        self.assertIn("NOT RECORDED: Another thread than before presented in 1 gaps.", text)
        self.assertIn("presented by thread 5 after thread 4, which can have run another job before", text)
        # The usual frames were presented by other threads, and still count as usual.
        s = self.pool({30: 20}, 20)
        for t in range(2, 61):
            s.call("api_execute", s.at[t - 1] + MS, 16, thread=s.thread[t])
        s.pause(s.at[29] + 18 * MS, 20, thread=s.thread[30])
        g, _ = self.said(s, "outside DXMT", "outside", "game_waiting")
        self.assertEqual([(p.cause, round(ns / MS)) for p, ns in g.share], [("game_waiting", 20)])

    def test_what_the_new_thread_did_before_can_have_been_another_job(self):
        # It computed, while a third thread was in DXMT until the frame went on.
        s = self.pool({30: 100})
        s.pause(s.at[29] + 2 * MS, 100, 100, thread=s.thread[30])
        s.call("api_pipeline", s.at[29] + 3 * MS, 98.8, thread=WORKER)
        self.said(s, "undecided", "undecided", "game_working", ended_with="pipeline", by_thread=WORKER)
        # The thread that also presented the frame before is known to have worked for it.
        s = Session(late={30: 100})
        s.pause(s.at[29] + 2 * MS, 100, 100)
        s.call("api_pipeline", s.at[29] + 3 * MS, 98.8, thread=WORKER)
        self.said(s, "outside DXMT", "outside", "game_working")

    def crew(self, late=None):
        """The main thread prepares each frame. Then a pool of six records it, and any of them presents."""
        s = Session(late=late)
        s.thread.update({t: POOL[t * 5 % 6] for t in s.at})
        return s, s.at[29] + 102 * MS

    def test_a_pool_that_slept_together_says_nothing_about_the_wait(self):
        # The lists of the pool close just after it woke. Only the main thread was awake before.
        for spend, name in ((lambda s, a: s.pause(a, 100, 100), ("outside DXMT", "via_pool", "game_working")),
                            (lambda s, a: s.call("api_pipeline", a, 100), ("inside DXMT", "via_pool", "pipeline")),
                            (lambda s, a: s.call("api_resource", a, 100), ("inside DXMT", "via_pool", "resource"))):
            s, wake = self.crew({30: 100})
            spend(s, s.at[29] + 2 * MS)
            s.crew(30, wake)
            self.said(s, *name, thread=MAIN)
        # The main thread waited as well, but it woke first. A pool thread that got a small job in between did not.
        s, wake = self.crew({30: 100})
        s.pause(s.at[29] + 2 * MS, 96, 1)
        s.pause(s.at[29] + 98 * MS, 4, 3)
        s.crew(30, wake, but=(22,))
        s.pause(s.at[29] - 9 * MS, 110.5, 2, thread=22)
        s.list(30, wake - 100 * US, 22, by=22, opened=wake - 110 * US)
        g, _ = self.said(s, "outside DXMT", "via_pool", "game_waiting", thread=MAIN)
        self.assertIn(("game_working", 4), [(p.cause, round(p.ns / MS)) for p in g.pieces])

    def test_a_list_that_closed_after_the_wait_did_not_end_it(self):
        s = Session(late={30: 100})
        s.pause(s.at[29] + 2 * MS, 100)
        s.call("api_pipeline", s.at[29] + 3 * MS, 99.2, thread=WORKER)
        s.list(30, s.at[29] + int(102.3 * MS))
        g, _, _ = self.one(s)
        self.assertNotIn("via_list", {p.proof for p in g.pieces})
        # A little earlier, and it can have.
        s.list(30, s.at[29] + int(101.9 * MS), 3)
        s.call("api_resource", s.at[29] + 3 * MS, 98.8, thread=3)
        self.said(s, "inside DXMT", "via_list", "resource", thread=3)

    def test_the_main_thread_of_a_pool_without_a_list_in_this_frame(self):
        # Its last call ends just before the pool wakes. So does a call of a thread that never records lists.
        s, wake = self.crew({30: 100})
        for t in range(2, 61):
            if t != 30:
                s.list(t, s.at[t] - MS, MAIN)
        s.pause(s.at[29] + 2 * MS, 99, 99)
        s.call("api_descriptors", s.at[29] + 101 * MS, .7)
        s.call("api_pipeline", s.at[29] + MS, 100.9, thread=WORKER)
        for t in POOL:
            s.pause(s.at[29] - 9 * MS, 111, 2, thread=t)
            s.list(30, wake + 300 * US, t, by=s.thread[30], opened=wake + 20 * US)
        self.said(s, "outside DXMT", "via_pool", "game_working", thread=MAIN)

    def test_a_pool_thread_that_did_another_job_first(self):
        # It woke at 60 ms for something else and slept again. The frame was still being prepared.
        s, wake = self.crew({30: 100})
        s.pause(s.at[29] + 2 * MS, 100, 100)
        s.crew(30, wake, but=(s.thread[30],))
        s.pause(s.at[29] - 9 * MS, 69, 2, thread=s.thread[30])
        s.pause(s.at[29] + int(60.5 * MS), 41.5, 1, thread=s.thread[30])
        g, _ = self.said(s, "outside DXMT", "via_pool", "game_working", thread=MAIN)
        self.assertGreater(g.pieces[0].ns, 95 * MS)

    def test_page_ins_are_a_hint_and_never_a_cause(self):
        def waited(pages, usual=0, cpu=0):
            s, wake = self.crew({30: 100})
            s.pages = {**{t: usual for t in s.at}, 30: pages}
            s.pause(s.at[29] + 2 * MS, 96, cpu)
            s.pause(s.at[29] + 98 * MS, 4, 4)
            s.crew(30, wake)
            g, _, r = self.one(s)
            text = io.StringIO()
            freezes.report(r, freezes.analyse(r), out=text)
            return g, text.getvalue()
        g, text = waited(900, 20)
        self.assertEqual((g.side, g.proof, g.cause, g.paging), ("outside DXMT", "via_pool", "game_waiting", True))
        self.assertIn("900 page-ins (usually 20)", text)
        self.assertIn("hint, not a cause: 0.11 ms of waiting for each extra page-in", text)
        self.assertIn(" pageins=900 usual_pageins=20 hint_page_ms=0.11", g.line())
        # Too few, too many, as many as usual, or a main thread that computed.
        for case in (dict(pages=300), dict(pages=5000), dict(pages=900, usual=400), dict(pages=900, cpu=96), dict(pages=60)):
            g, text = waited(**case)
            self.assertFalse(g.paging, case)
            self.assertNotIn("hint, not a cause", text)
            self.assertNotIn("hint_page_ms", g.line())

    def test_cpu_time_of_a_pause_that_began_before_the_frame(self):
        # 30 ms of CPU time in a pause of 130 ms. All of it can lie before the frame, so none of it is certain.
        s = self.pool({30: 100})
        s.pause(s.at[29] - 28 * MS, 130, 30, thread=s.thread[30])
        g, _, _ = self.one(s)
        self.assertEqual({p.cause for p in g.pieces if p.ns > 25 * MS}, {"game_waiting", "game_mixed"})

    def test_dropped_notes_are_said_and_not_filled(self):
        s = Session(late={30: 100})
        s.lost[30] = 3
        g, text = self.said(s, "unknown", "none", "unexplained")
        self.assertIn("incomplete=1", g.line())
        self.assertIn("NOT RECORDED: 3 notes were dropped", text)
        s.pause(s.at[29] + 2 * MS, 100)
        self.said(s, "undecided", "undecided", "game_waiting", not_recorded="notes")
        # Notes that were dropped elsewhere do not matter here.
        s.lost = {50: 3}
        self.said(s, "outside DXMT", "outside", "game_waiting")

    def test_threads_without_a_slot_are_said(self):
        s = Session(late={30: 100})
        s.pause(s.at[29] + 2 * MS, 100)
        s.asked[20] = 600
        _, text = self.said(s, "undecided", "undecided", "game_waiting", not_recorded="threads")
        self.assertIn("NOT RECORDED: 88 threads found all 512 slots taken.", text)
        # The first version of the recorder did not count them.
        s = Session(late={30: 100})
        s.pause(s.at[29] + 2 * MS, 100)
        s.version = 1
        _, text = self.said(s, "outside DXMT", "outside", "game_waiting")
        self.assertIn("NOT RECORDED: This driver did not say whether more than 512 threads called it.", text)
        s.pause(s.at[10], 1, thread=512)
        _, text = self.said(s, "undecided", "undecided", "game_waiting", not_recorded="threads")
        self.assertIn("NOT RECORDED: All 512 thread slots were used.", text)

    def test_the_size_limit_is_said(self):
        s = Session(late={30: 100})
        s.pause(s.at[29] + 2 * MS, 100)
        s.limit = 1 << 10
        g, text = self.said(s, "undecided", "undecided", "game_waiting", not_recorded="notes")
        self.assertIn("the size limit was reached, so there are no details", text)
        self.assertRegex(text, "NOT RECORDED: The size limit was reached at frame [0-9]+")

    def test_a_mac_that_slept(self):
        # The clock of the notes runs on during the sleep, so a pause across it ends in the future.
        s = Session(late={50: 100})
        s.note(freezes.OUTSIDE, 0, MAIN, 21, s.at[20], s.at[20] + 600000 * MS, written=s.at[21])
        s.call("api_pipeline", s.at[49] + 2 * MS, 100)
        g, text = self.said(s, "inside DXMT", "same_thread", "pipeline")
        self.assertEqual(round(g.pieces[0].ns / MS), 100)
        self.assertIn("NOT RECORDED: 1 notes ended in the future", text)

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
        late = [dict(cause=c) for c in ("pipeline proof=same_thread", "unexplained proof=none", "several proof=none", None)]
        self.assertEqual(passes.named(late), 1)


if __name__ == "__main__":
    unittest.main()
