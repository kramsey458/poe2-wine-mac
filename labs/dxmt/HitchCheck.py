"""Synthetic checks for hitches.py. No log files or other inputs."""
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hitches


def line(n=2, req=30000, gap=20000, flags=0, **changes):
    # Specify the writer's order independently of the parser.
    row = dict(n=n, req=req, show=req+10000, end=req+7000, gap=gap, calls=gap,
               gpuGap=gap, busy=8000, lag=3000, air=1200, lib=100, gfx=50, cs=90,
               acq=200, rest=gap-1640, gfxN=1, csN=1, allAir=gap*3, allLib=200,
               allGfx=500, allCs=100, allGfxN=3, allCsN=1, flags=flags, drop=0, lost=0)
    if flags & 2:
        for k in ("air", "lib", "gfx", "cs", "acq", "rest", "gfxN", "csN"):
            row[k] = 0
    row.update(changes)
    return ("LABHITCH " + " ".join(f"{k}={v}" for k, v in row.items()) + "\n").encode()


def parse(*data, limit=5):
    return hitches.summarize(io.BytesIO(b"".join(data)), limit)


class HitchCheck(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "darwin", "Requires the native unfair lock")
    def test_native_writer(self):
        # Exercise the exact recorder from the patch with manual clocks. A
        # drawable, a window server, a game installation and Metal are unnecessary.
        here = Path(__file__).resolve().parent
        patch = (here / "patches/43-frame-intervals.patch").read_text()
        body = patch.split("+// Begin interval accounting\n")[1].split("+// End interval accounting")[0]
        self.assertTrue(all(s.startswith("+") for s in body.splitlines()))
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            (folder / "core.inc").write_text("".join(s[1:] for s in body.splitlines(True)))
            exe = folder / "intervals"
            subprocess.run(["/usr/bin/clang", "-std=c11", "-D_DARWIN_C_SOURCE", "-Wall", "-Wextra",
                            "-Werror", "-O2", "-I", name, here / "tests/frame_intervals.c",
                            "-o", exe], check=True, timeout=30)
            result = subprocess.run([exe], capture_output=True, check=True, timeout=10)
        data = parse(result.stderr)
        self.assertEqual((data["rows"], data["malformed"], data["reported_drops"]), (2, 0, 1))
        first, second = data["largest"]
        self.assertEqual((first["n"], first["gap"], first["queue"]["busy"]), (2, 40000, 25000))
        self.assertEqual(first["presenting_thread"]["rest"], 13000)
        self.assertEqual(first["all_threads"]["allGfx"], 21000)
        self.assertEqual((second["n"], second["drop"], second["gap"]), (4, 1, 20000))

    def test_sparse_intervals(self):
        out = parse(line(), line(120, 1800000, 100000), line(330, 6000000, 100000), limit=2)
        self.assertEqual((out["rows"], out["sequence_breaks"], out["gaps_ge_50ms"]), (3, 0, 2))
        self.assertEqual([e["n"] for e in out["largest"]], [120, 330])
        item = out["largest"][0]
        self.assertEqual((item["show"], item["gap"], item["age"]), (1810000, 100000, 10000))
        self.assertEqual(item["request_minus_previous_show"], 90000)
        self.assertEqual(item["queue"]["busy"], 8000)
        self.assertEqual(item["presenting_thread"]["air"], 1200)
        self.assertEqual(item["all_threads"]["allAir"], 300000)
        self.assertNotRegex(json.dumps(out).lower(), "fps|percentile|p99|idle|cause")
        # A request can be queued before the previous scanout. GPU end spacing
        # can exceed display spacing without implying a discontinuity.
        queued, = parse(line(gap=9000, gpuGap=10000))["largest"]
        self.assertEqual(queued["request_minus_previous_show"], -1000)

    def test_drop_loss_restart_and_duplicate(self):
        out = parse(line(), line(5, 80000, 50000, 4, drop=2), line(90, 900000, lost=7),
                    line(), line())
        self.assertEqual((out["rows"], out["duplicate"], out["sequence_breaks"]), (4, 1, 2))
        self.assertEqual((out["reported_lost"], out["reported_drops"]), (7, 2))
        self.assertEqual([e["segment"] for e in out["largest"]], [1, 1, 2, 3])
        self.assertEqual(out["largest"][0]["drop"], 2)
        inconsistent = parse(line(), line(allGfx=1000))
        self.assertEqual((inconsistent["malformed"], inconsistent["rows"]), (1, 1))

    def test_omit_unreliable_deltas(self):
        for flags in (1, 2, 3, 16, 17, 18, 19):
            with self.subTest(flags=flags):
                changes = dict(end=0, busy=90000, lag=0, gpuGap=0) if flags & 1 else {}
                out = parse(line(flags=flags, **changes))
                item, = out["largest"]
                self.assertEqual("queue" in item, not flags & 1)
                self.assertEqual("presenting_thread" in item, not flags & 18)
                self.assertEqual("all_threads" in item, not flags & 16)
                self.assertEqual(out["partial_gpu"], bool(flags & 1))
                self.assertEqual(out["invalid_cpu"], bool(flags & 16))
                self.assertEqual(out["changed_caller"], bool(flags & 2))

    def test_stop_at_ambiguous(self):
        out = parse(b"mixed private message " + line(), line().replace(b"\n", b"\r\n"),
                    b"LABHITCH ambiguous=1\n", line(3, 200000, 170000), b"unrelated\xff\n")
        self.assertTrue(out["ambiguous"])
        self.assertEqual((out["rows"], out["ignored_after_ambiguity"]), (1, 1))
        self.assertNotIn("private", json.dumps(out))
        self.assertEqual(parse(b"no markers\n")["largest"], [])

    def test_malformed_records(self):
        cases = [line(flags=8), line(flags=32), line(drop=1), line(flags=4), line(flags=4, drop=3),
                 line(end=0), line(show=1), line(lag=100), line(gpuGap=28000), line(busy=20001),
                 line(req=10**18), line(rest=1), line(allAir=1), line(n=1), line(n=1<<64),
                 line(flags=2, gfxN=1), line(gfxN=0), line(flags=2, allCsN=0), line(extra=0), line(n="-1"), line(n="02"), line()[:-1]]
        for data in cases:
            with self.subTest(data=data):
                out = parse(data)
                self.assertEqual((out["malformed"], out["rows"]), (1, 0))
        for k in (0, 21):
            with self.assertRaises(ValueError):
                parse(line(), limit=k)

    def test_overlong_and_fragmented_lines(self):
        class Limited(io.BytesIO):
            def readline(self, size=-1):
                if not 0 < size <= 1025:
                    raise AssertionError("Unbounded input")
                return super().readline(size)
        stream = Limited(b"x" * 1025 + line() + b"LABHITCH " + b"y" * 50000 + b"\n" + line())
        out = hitches.summarize(stream)
        self.assertEqual((out["rows"], out["malformed"]), (1, 1))


if __name__ == "__main__":
    unittest.main()
