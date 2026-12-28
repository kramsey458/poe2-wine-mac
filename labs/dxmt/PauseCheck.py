#!/usr/bin/env python3
"""Check the reader of patch 65 against invented looks. No GPU, game or Wine."""
import io
import json
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import freezes
import pauses
from StallCheck import MAIN, MS, Session

RUN, WAIT, STUCK = pauses.RUNNING, pauses.WAITING, pauses.UNINTERRUPTIBLE
OTHER, PAGE, MIB = 700, 4096, 1 << 20


class Looks(Session):
    """A late present at ticket 30, 200 ms after the one before, with a look every millisecond from 18 ms on."""

    def __init__(self, length=200):
        super().__init__(late={30: length - 10})
        self.begin, self.stop = self.at[29], self.at[30]
        self.total = dict.fromkeys(pauses.Tick._fields[1:], 0)
        self.total.update(footprint=8 << 30, mapped=7 << 30, files=1 << 30, metal=2 << 30, compressed=2 << 30, user=4_294_000_000, faults=4_294_967_000)
        self.when = self.begin + 18 * MS
        self.tick()

    def tick(self):
        t = self.total
        u32 = lambda k: int(t[k]) & 0xffffffff
        self.note(freezes.TASK, 0, 0, 30, self.when, self.when, int(t["read"]), int(t["page_wait"] * 3 / 125), u32("user"), u32("system"), u32("faults"), u32("pageins"),
                  int(t["footprint"]))
        kib = lambda k: int(t[k]) >> 10
        self.note(freezes.TASK, 1, 0, 30, self.when, self.when, kib("mapped") << 32 | kib("files"), kib("metal") << 32 | kib("compressed"),
                  u32("unpacked"), u32("swapins"), u32("cow"), u32("switches"), u32("unix") << 32 | u32("mach"))

    def look(self, ms, threads, **counters):
        """Milliseconds in which each thread did the same: {thread: (user, kernel, state)} as shares of the time. Counters are per millisecond."""
        for _ in range(ms):
            then, self.when = self.when, self.when + MS
            for t, (user, system, state) in threads.items():
                self.note(freezes.SLICE, state, t, 30, then, self.when, int(user * MS), int(system * MS), state)
                self.total["user"] += user * 1000
                self.total["system"] += system * 1000
            for k, v in counters.items():
                self.total[k] += v
            self.tick()

    def walk(self, at, tables, regions=2000, mode=0):
        self.note(freezes.TASK, 2, 0, 30, at, at + 3 * MS, 128 * MIB, 128 * MIB + (tables << 10), regions // 4, regions, extra=mode)


class PauseCheck(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "Stalls-1.bin"

    def pause(self, s, thread=MAIN):
        self.recording = freezes.Recording(s.write(self.path))
        self.looks = pauses.Looks(self.recording)
        (c, found), = pauses.pauses(self.recording, self.looks, threads=(thread,))
        self.assertEqual(c.ticket, 30)
        self.assertAlmostEqual(sum(found[0].ns.values()), found[0].end - found[0].begin, delta=1000)
        self.assertGreaterEqual(min(found[0].ns.values()), 0)
        return found[0]

    def near(self, p, part, ms, within=2):
        self.assertAlmostEqual(p.ns[part] / MS, ms, delta=within, msg={k: v / MS for k, v in p.ns.items()})

    def test_layout_matches_the_recorder(self):
        patch = (HERE / "patches/65-pause-owner.patch").read_text()
        types = re.search(r"^   WMT_STALL_END,.*?^ };", patch, re.M | re.S)[0]
        self.assertEqual(re.findall(r"^\+  WMT_STALL_(\w+)", types, re.M), ["SLICE", "TASK"])
        self.assertEqual((freezes.SLICE, freezes.TASK), (freezes.END + 1, freezes.END + 2))
        self.assertIn('getenv("DXMT_LAB_PAUSES")', patch)
        self.assertNotRegex(patch, r"^\+.*(thread_get_state|thread_suspend|task_suspend|vm_read|memcpy\(.*at)")

    def test_computing(self):
        s = Looks()
        s.look(182, {MAIN: (.98, .01, RUN)})
        p = self.pause(s)
        self.assertEqual((p.top, pauses.OWNERS[p.top][0]), ("compute", "the game"))
        self.near(p, "unseen", 18)
        self.near(p, "compute", 178)

    def test_the_first_18_ms_are_never_blamed_on_anyone(self):
        s = Looks(40)
        s.look(22, {MAIN: (1, 0, RUN)})
        self.near(self.pause(s), "unseen", 18, .1)

    def test_first_use_of_the_games_own_memory(self):
        s = Looks()
        # One page is a fault in the kernel, and some of the user time.
        s.look(182, {MAIN: (.38, .6, RUN)}, faults=1000, mapped=1000 * PAGE, footprint=1000 * PAGE)
        p = self.pause(s)
        self.assertEqual(p.top, "touch_own")
        self.near(p, "touch_own", 182 * .93, 4)
        self.near(p, "touch_metal", 0, .1)

    def test_first_use_of_metal_memory_before_and_after_dxmt_registered_it(self):
        s = Looks()
        s.look(90, {MAIN: (.38, .6, RUN)}, faults=1000, mapped=1000 * PAGE, footprint=1000 * PAGE, metal=1000 * PAGE)
        s.look(92, {MAIN: (.38, .6, RUN)}, faults=1000, mapped=1000 * PAGE)  # counted as Metal's when it was registered
        p = self.pause(s)
        self.near(p, "touch_metal", 182 * .93, 4)
        self.near(p, "touch_own", 0, .1)

    def test_freed_memory_does_not_hide_new_memory(self):
        s = Looks()
        for _ in range(26):
            s.look(6, {MAIN: (.38, .6, RUN)}, faults=1000, mapped=1000 * PAGE, footprint=1000 * PAGE)
            s.look(1, {MAIN: (.38, .6, RUN)}, mapped=-6000 * PAGE, footprint=-6000 * PAGE)
        p = self.pause(s)
        self.assertEqual(p.top, "touch_own")

    def test_compressed_memory(self):
        s = Looks()
        s.look(182, {MAIN: (.1, .8, RUN)}, faults=400, unpacked=400, mapped=400 * PAGE, compressed=-400 * PAGE)
        p = self.pause(s)
        self.assertEqual((p.top, pauses.OWNERS[p.top][0]), ("unpack", "macOS, short of memory"))
        self.near(p, "unpack", 182 * .8, 4)

    def test_waiting_for_pages_of_a_file(self):
        s = Looks()
        s.look(182, {MAIN: (0, .13, WAIT), OTHER: (0, 0, WAIT)}, faults=10, pageins=10, files=10 * PAGE, read=160 << 10, page_wait=.85 * MS)
        p = self.pause(s)
        self.assertEqual(p.top, "file")
        self.near(p, "file", 182 * .95, 6)

    def test_a_thread_that_sleeps_is_not_waiting_for_the_pages_of_another(self):
        s = Looks()
        s.look(182, {MAIN: (0, 0, WAIT), OTHER: (0, .13, WAIT)}, faults=10, pageins=10, files=10 * PAGE, read=160 << 10, page_wait=.85 * MS)
        p = self.pause(s)
        self.assertEqual((p.top, p.beside[0][1], p.beside[0][2].most_common(1)[0][0]), ("wait", OTHER, "file"))
        self.assertGreater(p.beside[0][0], .9)
        self.assertEqual(self.pause(s, OTHER).top, "file")

    def test_asleep_in_the_kernel_with_and_without_a_disk_read(self):
        for read, part in ((1 << 20, "read"), (0, "stuck")):
            s = Looks()
            s.look(182, {MAIN: (0, .1, STUCK)}, read=read)
            p = self.pause(s)
            self.assertEqual(p.top, part)
            self.near(p, part, 182 * .9)

    def test_code_that_runs_for_the_first_time(self):
        s = Looks()
        s.look(182, {MAIN: (.9, .1, RUN), OTHER: (0, 0, WAIT)})
        s.walk(s.begin + 18 * MS, 10000)
        s.walk(s.stop + MS, 10000 + 3000)
        p = self.pause(s)
        self.near(p, "translate", 135, 1)
        self.near(p, "compute", 182 * .9 - 135, 2)
        self.assertEqual(p.tables, 3000)

    def test_translation_is_shared_by_the_threads_that_ran_code(self):
        s = Looks()
        s.look(182, {MAIN: (.5, 0, RUN), OTHER: (.5, 0, RUN)})
        s.walk(s.begin + 18 * MS, 10000)
        s.walk(s.stop + MS, 10000 + 1000)
        self.near(self.pause(s), "translate", 22.5, 1)

    def test_the_files_that_gained_pages(self):
        s = Looks()
        s.look(182, {MAIN: (0, .13, WAIT)}, faults=10, pageins=10, files=10 * PAGE, read=160 << 10, page_wait=.85 * MS)
        for name, pages in (("Content.ggpk", 640), ("a name longer than the note has room for.dll", 64)):
            words = struct.unpack("<3Q", name.encode()[:24].ljust(24, b"\0"))
            s.note(freezes.TASK, 3, 0, 30, s.stop + MS, s.stop + MS, words[0], words[1], 6400, 6336, pages, 1280, words[2])
            if name[0] == "C":
                s.note(freezes.TASK, 5, 1, 30, s.stop + MS, s.stop + MS, 0, 0, 1000, 0, 8000, 100 << 10, 0)
        s.note(freezes.TASK, 3, 0, 30, s.stop + MS, s.stop + MS, 0, 0, 6400, 6400, -64 & 0xffffffff, 1280, 0)
        p = self.pause(s)
        self.assertEqual(p.files, [("Content.ggpk", 10, 20, 100, 99, 1000, 125, 100), ("a name longer than the n", 1, 20, 100, 99, 0, 0, 0),
                                   ("a file without a name", -1, 20, 100, 100, 0, 0, 0)])
        self.assertTrue(any("Content.ggpk +10.0 MiB in memory and 1000 new views of 125.0 MiB, 100.0 MiB of that in memory" in f for f in p.facts()))

    def test_kinds_of_cores(self):
        s = Looks()
        s.look(182, {MAIN: (0, 0, WAIT), OTHER: (.9, 0, RUN)})
        for t, ended, fast, slow in ((MAIN, 0, 900, 100), (OTHER, 1, 40, 120)):  # 4 GHz and 8 instructions per ns, and half of both
            pair = lambda a, b: int(fast * a * 1e6) >> 10 << 32 | int(slow * b * 1e6) >> 10
            s.note(freezes.TASK, 4, t, 30, s.begin, s.stop, pair(4, 2), pair(8, 4), fast * 1000, slow * 1000, 31 | 32 << 8 | 63 << 16 | 1 << 24, 1, ended)
        s.walk(s.stop + MS, 0, mode=2)
        p = self.pause(s)
        self.assertIsNone(p.cores)
        self.assertEqual((round(p.before.fast.ms), round(p.before.slow.ms)), (900, 100))
        c = p.beside[0][4]
        self.assertEqual((c.priority, c.base, c.qos), (31, 32, "none"))
        for x, ms, ghz, speed in ((c.fast, 40, 4, 8), (c.slow, 120, 2, 4)):
            self.assertAlmostEqual(x.ms, ms, 3)
            self.assertAlmostEqual(x.ghz, ghz, 2)
            self.assertAlmostEqual(x.speed, speed, 2)
        self.assertAlmostEqual(c.saved, 60, 1)  # half as many instructions per ns
        self.assertEqual(c._replace(slow=c.slow._replace(ms=.5)).saved, 0)
        self.assertIsNone(c._replace(fast=c.fast._replace(ms=2)).saved)
        self.assertIn("40 ms on the fastest cores at 4.0 GHz", " ".join(p.lines()))
        self.assertIn("the fastest cores alone would have saved 60 ms", " ".join(p.lines()))
        self.assertIn("Game Mode on", " ".join(p.facts()))

    def test_who_ended_a_wait(self):
        for after, stopped in ((.95, "it went on after the wait, so it did not end it"), (0, "it stopped as the wait ended")):
            s = Looks()
            s.look(120, {MAIN: (0, 0, WAIT), OTHER: (.95, 0, RUN)})
            s.look(62, {MAIN: (.95, 0, RUN), OTHER: (after, 0, RUN if after else WAIT)})
            self.assertEqual(self.pause(s).beside[0][3], stopped)
        s = Looks()
        s.look(182, {MAIN: (0, 0, WAIT), OTHER: (.95, 0, RUN)})
        self.assertEqual(self.pause(s).beside[0][3], "at the end of the pause it was still busy")

    def test_no_processor(self):
        s = Looks()
        s.look(182, {MAIN: (.2, 0, RUN), **{OTHER + i: (.9, 0, RUN) for i in range(15)}})
        p = self.pause(s)
        self.assertEqual(p.top, "ready")
        self.near(p, "ready", 182 * .8, 3)

    def test_time_that_macos_adds_up_late(self):
        """A running thread can look idle in one slice and use more than the whole time in the next."""
        s = Looks()
        for _ in range(18):
            s.look(5, {MAIN: (0, 0, RUN)})
            s.look(5, {MAIN: (2, 0, RUN)})
        s.look(2, {MAIN: (1, 0, RUN)})
        self.near(self.pause(s), "compute", 182, 2)

    def test_kernel_work_of_another_kind(self):
        s = Looks()
        s.look(182, {MAIN: (.1, .9, RUN)}, unix=2000)
        p = self.pause(s)
        self.near(p, "kernel", 182 * .9)
        self.assertTrue(any("system calls" in f for f in p.facts()))

    def test_a_sleep_without_anybody(self):
        s = Looks()
        s.look(182, {OTHER: (.01, 0, WAIT)})
        p = self.pause(s)
        self.assertEqual((p.top, p.beside), ("wait", []))

    def test_reports(self):
        s = Looks()
        s.look(182, {MAIN: (.38, .6, RUN)}, faults=1000, mapped=1000 * PAGE, footprint=1000 * PAGE)
        self.pause(s)
        text = io.StringIO()
        freezes.report(self.recording, freezes.analyse(self.recording), out=text)
        self.assertIn("looks at thread 1, over the 200.0 ms", text.getvalue())
        self.assertIn("first use of memory: the game's", text.getvalue())
        for tool, key in (("freezes.py", "gaps"), ("pauses.py", None)):
            out = subprocess.run([sys.executable, "-IB", HERE / tool, self.path], capture_output=True, text=True)
            self.assertEqual((out.returncode, out.stderr), (0, ""))
            out = json.loads(subprocess.check_output([sys.executable, "-IB", HERE / tool, self.path, "--json"]))
            first = out[key][0]["looks"][0] if key else out[0]["threads"][0]
            self.assertEqual((first["top"], first["owner"]), ("touch_own", "the game's heap, through Wine"))

    def test_a_recording_without_looks(self):
        s = Session(late={30: 100})
        s.pause(s.at[29] + MS, 100, 90)
        path = s.write(self.path)
        text = io.StringIO()
        recording = freezes.Recording(path)
        freezes.report(recording, freezes.analyse(recording), out=text)
        self.assertNotIn("looks at thread", text.getvalue())
        out = subprocess.run([sys.executable, "-IB", HERE / "pauses.py", path], capture_output=True, text=True)
        self.assertEqual(out.returncode, 1)
        self.assertIn("no looks", out.stderr)

    def test_a_note_that_went_missing(self):
        s = Looks()
        s.look(182, {MAIN: (.98, 0, RUN)})
        del s.notes[len(s.notes) // 2:len(s.notes) // 2 + 7]
        self.near(self.pause(s), "compute", 178, 8)


if __name__ == "__main__":
    unittest.main()
