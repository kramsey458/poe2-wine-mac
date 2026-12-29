#!/usr/bin/env python3
"""Checks memory.py with invented counters and recordings. Only the first test reads this Mac's own counters."""
import io
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import memory  # noqa: E402
import passes  # noqa: E402
from PassCheck import START, WALL, capture, series, QUIET  # noqa: E402

CALM = dict(free=3000, compressed=2900, swapped=3800, pressure=1, pageins=300, swapins=0, swapouts=0, compressions=0, decompressions=90)


def text(rows, start=WALL - 2.5):
    """A log with one line a second. The first has no counts."""
    out = [memory.HEADER]
    for i, change in enumerate([{}, *rows]):
        x = dict(CALM, **change)
        at = start + i + x.pop("late", 0)
        out.append(f"{at:.3f} {time.strftime('%H:%M:%S', time.localtime(at))} "
                   + " ".join(f"{k}={v if i or k not in memory.COUNTS else '-'}" for k, v in x.items()) + "\n")
    return "".join(out)


class MemoryCheck(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="memory-check-")
        self.addCleanup(folder.cleanup)
        self.top = Path(folder.name)
        self.path = self.top / "Memory-x.txt"

    def test_the_counters_are_those_of_macos(self):
        for attempt in range(5):  # Others use this Mac meanwhile, so the tool's value must lie between two of ours.
            a = memory.sample()
            told = subprocess.run(["/usr/bin/vm_stat"], stdout=subprocess.PIPE, check=True).stdout.decode()
            swap = subprocess.run(["/usr/sbin/sysctl", "-n", "vm.swapusage", "kern.memorystatus_vm_pressure_level"], stdout=subprocess.PIPE, check=True).stdout.decode()
            b = memory.sample()
            page = int(re.search(r"page size of (\d+)", told)[1])
            value = lambda name: int(re.search(rf'^"?{name}"?:\s+(\d+)', told, re.M)[1])
            for field, name in (("pageins", "Pageins"), ("swapins", "Swapins"), ("swapouts", "Swapouts"), ("compressions", "Compressions"),
                                ("decompressions", "Decompressions")):
                self.assertTrue(getattr(a, field) <= value(name) <= getattr(b, field), name)
            near = [abs(value("Pages occupied by compressor") * page / (1 << 20) - a.compressed) < 64,
                    abs(value("Pages free") * page / (1 << 20) - a.free) < 512,
                    abs(float(re.search(r"used = ([\d.]+)M", swap)[1]) - a.swapped) < 64, int(swap.split()[-1]) == a.pressure]
            if all(near):
                return
        self.fail(near)

    def test_one_line_each_time_and_no_process(self):
        looks = []
        def look():
            looks.append(1)
            n = len(looks)
            return memory.Sample(100 + n, 200, 300, 1, 10 * n, 0, n * n, 7, 1000)
        banned = mock.Mock(side_effect=AssertionError("started a process"))
        with (mock.patch.object(subprocess, "Popen", banned), mock.patch.object(os, "posix_spawn", banned), mock.patch.object(os, "fork", banned),
              mock.patch.object(os, "system", banned)):
            begin = time.time()
            with memory.log(self.path, .05, look) as trouble:
                time.sleep(.6)
            ended, count = time.time(), len(looks)
            time.sleep(.15)
        self.assertEqual((trouble, len(looks), banned.call_count), ([], count, 0))
        lines = memory.read(self.path)
        self.assertEqual(len(lines), count)
        self.assertTrue(8 <= count <= 14, count)
        self.assertEqual(lines[0][1:], (101, 200, 300, 1, None, None, None, None, None))
        self.assertEqual(lines[3][1:], (104, 200, 300, 1, 10, 0, 7, 0, 0))
        self.assertTrue(all(begin - .01 <= x.time <= ended + .01 for x in lines))
        self.assertEqual(stat.S_IMODE(os.lstat(self.path).st_mode), 0o600)
        body = [x for x in self.path.read_text().splitlines() if not x.startswith("#")]
        self.assertTrue(all(re.fullmatch(r"\d+\.\d{3} \d\d:\d\d:\d\d( [a-z]+=(\d+|-)){9}", x) for x in body))

    def test_a_slow_second_is_not_made_up_for(self):
        waits = iter([.3])
        def look():
            time.sleep(next(waits, 0))
            return memory.sample()
        with memory.log(self.path, .1, look):
            time.sleep(.65)
        times = [x.time for x in memory.read(self.path)]
        self.assertTrue(all(b - a > .08 for a, b in zip(times, times[1:])), times)

    def test_a_failure_never_stops_the_launch(self):
        victim = self.top / "mine"
        victim.write_text("mine")
        for make in (lambda: self.path.write_text("older"), lambda: self.path.symlink_to(victim)):
            make()
            with memory.log(self.path, .01) as trouble:
                time.sleep(.05)
            self.assertIsInstance(trouble[0], FileExistsError)
            self.path.unlink()
        self.assertEqual(victim.read_text(), "mine")
        with memory.log(self.top / "none/x", .01) as trouble:
            time.sleep(.05)
        self.assertIsInstance(trouble[0], FileNotFoundError)
        good = iter([memory.sample()] * 3)
        with memory.log(self.path, .01, lambda: next(good)) as trouble:
            time.sleep(.1)
        self.assertIsInstance(trouble[0], StopIteration)
        self.assertEqual(len(memory.read(self.path)), 3)
        self.path.unlink()
        with self.assertRaises(KeyboardInterrupt), memory.log(self.path, .01):
            raise KeyboardInterrupt
        self.assertFalse([t for t in memory.threading.enumerate() if t is not memory.threading.main_thread()])

    def test_reading_a_log_that_was_cut_off(self):
        whole = text([{}, {}, dict(pageins=77)])
        for cut in (0, 1, 30, len(whole.splitlines()[-1])):
            self.path.write_text(whole[:len(whole) - cut])
            self.assertEqual([x.pageins for x in memory.read(self.path)], [None, 300, 300] + [77] * (cut == 0))
        for bad in ("", memory.HEADER, text([]), whole.replace("free=3000", "free=x", 1), whole.replace("swapins=0", "swapins=0 name=Safari", 1)):
            self.path.write_text(bad)
            with self.assertRaises(ValueError):
                memory.read(self.path)

    # Recordings below start at WALL and show a frame every 10 ms. A frame can be shown later by moving it and all after it.
    def recording(self, *late, count=900):
        """[(number of the late frame, ms)]"""
        frames, plain = series(QUIET, count), passes.HEAD.size
        moved = [bytearray(f) for f in frames]
        for number, ms in late:
            for f in moved[number - 1:]:
                head = list(passes.HEAD.unpack_from(f))
                names = passes.HEAD_NAMES.split()
                for name in ("begin", "request", "shown", "first", "last"):
                    head[names.index(name)] += int(ms * 1e6)
                passes.HEAD.pack_into(f, 0, *head)
        data = capture([bytes(f) for f in moved])
        return passes.read_binary(data), data

    def told(self, rows, *late, **more):
        self.path.write_text(text(rows, **more))
        out = io.StringIO()
        memory.report(memory.read(self.path), self.recording(*late)[0], out)
        return out.getvalue()

    def rows(self, out):
        return [x for x in out.splitlines() if re.match(r" *[\d.]+ ms  frame", x)]

    def test_each_pause_gets_the_seconds_around_it(self):
        c, _ = self.recording((300, 90), (700, 300), (500, 35))
        found = memory.pauses(c)
        self.assertEqual([round(g["interval_ms"]) for _, _, g in found], [310, 100])  # The one of 45 ms is left out.
        first = c.frames[0].head
        for begin, end, g in found:
            shown = next(f.head.shown for f in c.frames if f.head.ticket == g["ticket"])
            self.assertAlmostEqual(end, WALL + (shown - START) / 1e9, 3)
            self.assertAlmostEqual(end - begin, g["interval_ms"] / 1000, 6)
        # Seconds end at WALL -1.5, -.5, .5, 1.5 and so on. The pause at about 3.1 s can have been up to a second later.
        end = found[1][1] - WALL
        self.assertTrue(2.9 < end < 3.4, end)
        for i in range(12):
            second = (i - 2.5, i - 1.5)
            touched = second[0] < end + 1 and second[1] > end - .1
            out = self.told([{}] * i + [dict(pageins=4321)] + [{}] * (12 - i), (300, 90))
            self.assertEqual("4321" in self.rows(out)[0], touched, i)

    def test_what_counts_as_short(self):
        for change, want in (({}, "no"), (dict(pageins=50000, decompressions=90000, free=10), "no"), (dict(compressions=1023), "no"),
                             (dict(compressions=1024), "SHORT, compressing"), (dict(swapouts=1), "SHORT, to disk"),
                             (dict(pressure=2), "SHORT, pressure"), (dict(pressure=4, swapouts=9, swapins=9), "SHORT, to disk"),
                             (dict(swapins=4), "read back")):
            out = self.told([change] * 14, (300, 90))
            self.assertTrue(self.rows(out)[0].endswith("  " + want), (change, out))
            short = want.startswith("SHORT")
            self.assertEqual("The Mac was SHORT of memory at 1 of 1 pauses" in out, short)
            self.assertEqual("was not short of memory at any logged pause" in out, not short)
            self.assertEqual("read back." in out, want == "read back")
            self.assertIn(f"In the whole log, {14 * short} of 14 seconds were short", out)
        # A shortage elsewhere is counted, but not blamed.
        out = self.told([dict(swapouts=5)] + [{}] * 13, (300, 90))
        self.assertIn("was not short of memory at any logged pause", out)
        self.assertIn("1 of 14 seconds were short", out)

    def test_pauses_outside_the_log_are_named(self):
        out = self.told([{}] * 3, (300, 90), (700, 300))
        self.assertEqual([x.split()[-2:] for x in self.rows(out)], [["not", "logged"]] * 2)
        self.assertIn("does not cover 2 of 2 pauses", out)
        self.assertNotIn("not short", out)
        out = self.told([{}] * 14)
        self.assertIn("No pause over 50 ms", out)
        self.assertNotIn("not short", out)
        self.assertNotIn("a hole", out)
        self.assertIn("a hole of 31 s", self.told([{}, *[dict(late=30)] * 13], (300, 90)))

    def test_the_command_and_the_cause(self):
        for given, want in (("queue_lock proof=via_lock gap_ms=75.0", "via_lock:queue_lock"), ("several proof=none x=1", "several"), (None, ""), ("x", "")):
            self.assertEqual(memory.cause(given), want)
        data = self.top / "Passes-x.bin"
        data.write_bytes(self.recording((300, 90))[1])
        self.path.write_text(text([{}] * 14))
        run = lambda *a: subprocess.run([sys.executable, "-IB", memory.__file__, *map(str, a)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        done = run(self.path, data)
        self.assertEqual((done.returncode, b"100.0 ms  frame 300" in done.stdout), (0, True), done.stdout)
        with mock.patch.object(passes, "stalls", lambda c, p: {300: "queue_lock proof=via_lock gap_ms=100.0"}):
            out = io.StringIO()
            memory.report(memory.read(self.path), passes.usable(data)[0][0], out)
        self.assertIn("\n           via_lock:queue_lock\n", out.getvalue())
        data.write_bytes(b"recording")
        self.assertEqual((run(self.path, data).returncode, run(data, data).returncode, run(self.top / "none", data).returncode), (1, 1, 1))


if __name__ == "__main__":
    unittest.main()
