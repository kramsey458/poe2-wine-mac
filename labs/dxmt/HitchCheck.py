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
    def native_rows(self, source, *, late=False):
        # Exercise the exact recorder from the patch with manual clocks. A
        # drawable, a window server, a game installation and Metal are unnecessary.
        here = Path(__file__).resolve().parent
        patch = (here / "patches/43-frame-intervals.patch").read_text()
        ranges = patch.split("+// Begin exact GPU intervals\n")[1].split("+// End exact GPU intervals")[0]
        body = ranges + patch.split("+// Begin interval accounting\n")[1].split("+// End interval accounting")[0]
        self.assertTrue(all(s.startswith("+") for s in body.splitlines()))
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            (folder / "core.inc").write_text("".join(s[1:] for s in body.splitlines(True)))
            stamps = patch.split("+// Begin submission stamps\n")[1].split("+// End submission stamps")[0]
            self.assertTrue(all(s.startswith("+") for s in stamps.splitlines()))
            (folder / "stamps.inc").write_text("".join(s[1:] for s in stamps.splitlines(True)))
            exe = folder / "intervals"
            subprocess.run(["/usr/bin/clang", "-std=c11", "-D_DARWIN_C_SOURCE", "-Wall", "-Wextra",
                            "-Werror", "-O2", "-I", name, here / "tests" / source,
                            "-o", exe], check=True, timeout=30)
            env = {"TEST_LATE": "1"} if late else {}
            result = subprocess.run([exe], capture_output=True, check=True, timeout=10, env=env)
        return parse(result.stderr)

    @unittest.skipUnless(sys.platform == "darwin", "Requires the native unfair lock")
    def test_submission_clock(self):
        data = self.native_rows("submission.c")
        self.assertEqual(data["rows"], 6)
        rows = {r["n"]: r for r in data["largest"]}
        entry = rows[2]["submission"]
        self.assertEqual((entry["buffers"], entry["outside_commit"], entry["inside"],
                          entry["tail"], entry["after_return"]), (4, 11000, 2200, 7000, 2600))
        self.assertEqual(rows[3]["submission"]["start_minus_return"], -3900)
        self.assertIn("builds", rows[2])
        for n in (4, 5, 7):
            self.assertNotIn("submission", rows[n])

    def test_feed_rows(self):
        # An invisible previous GPU end can precede or follow request.
        f = (b"LABFEED n=2 req=30000 end=37000 prior=17000 buffers=2 empty=0 "
             b"first=18000 enter=31000 leave=32000 start=33000 before=8000 inside=2000 tail=200\n")
        build = b"LABBUILD n=2 req=30000 calls=20000 covered=3000 pso=2500 active0=1 active1=0\n"
        item = parse(f, line(), build)["largest"][0]
        self.assertEqual(item["submission"]["after_return"], 2000)
        self.assertEqual(item["builds"]["covered"], 3000)
        for data in ((f,), (f, b"other\n"), (f, f, line())):
            self.assertEqual(parse(*data)["invalid_feed_records"], 1)
        for broken in (f.replace(b"n=2", b"n=3"), f.replace(b"prior=17000", b"prior=16000"),
                       f.replace(b"empty=0", b"empty=2"), f.replace(b"leave=32000", b"leave=29000"),
                       f.replace(b"first=18000", b"first=9999"), f.replace(b"before=8000", b"before=10001"),
                       f.replace(b"inside=2000", b"inside=9999"), f.replace(b"tail=200", b"tail=9000"),
                       f.replace(b"start=33000", b"start=30000"), f.replace(b"buffers=2", b"buffers=1"),
                       f.replace(b"first=18000", b"first=29000"),
                       f.replace(b"before=8000", b"before=10000").replace(b"inside=2000", b"inside=3000"),
                       f.replace(b"tail=200", b"tail=-1"), f[:-1]+b"z"*1500+b"\n"):
            out = parse(broken, line(), build)
            self.assertEqual(out["invalid_feed_records"], 1)
            self.assertNotIn("submission", out["largest"][0])
            self.assertIn("builds", out["largest"][0])
        for data in ((f, b"other\n", line()), (f, line(flags=1)), (f, line(lost=1)),
                     (f, line(), f.replace(b"tail=200", b"tail=201"), line())):
            self.assertNotIn("submission", parse(*data)["largest"][0])
        single = (b"LABFEED n=2 req=30000 end=37000 prior=17000 buffers=1 empty=0 "
                  b"first=30000 enter=30000 leave=39000 start=31000 before=13000 inside=1000 tail=0\n")
        self.assertEqual(parse(single, line(busy=6000))["largest"][0]["submission"]["start_minus_return"], -8000)
        self.assertNotIn("submission", parse(single, line(busy=5000))["largest"][0])

    @unittest.skipUnless(sys.platform == "darwin", "Requires the native unfair lock")
    def test_late_writer(self):
        data = self.native_rows("frame_intervals.c", late=True)
        self.assertEqual((data["rows"], data["gaps_ge_50ms"], data["reported_lost"]), (65, 2, 0))
        self.assertEqual(data["wakeups"]["command_buffer"]["longest"]["total"], 32200)
        self.assertNotIn("invalid_wait_records", data)

    @unittest.skipUnless(sys.platform == "darwin", "The native recorder uses an unfair lock")
    def test_native_writer(self):
        data = self.native_rows("frame_intervals.c")
        self.assertEqual((data["rows"], data["malformed"], data["reported_drops"]), (2, 0, 1))
        first, second = data["largest"]
        self.assertEqual((first["n"], first["gap"], first["queue"]["busy"]), (2, 40000, 25000))
        self.assertEqual(first["presenting_thread"]["rest"], 13000)
        self.assertEqual(first["all_threads"]["allGfx"], 21000)
        self.assertEqual((second["n"], second["drop"], second["gap"]), (4, 1, 20000))

    @unittest.skipUnless(sys.platform == "darwin", "Requires the native unfair lock")
    def test_build_boundaries(self):
        data = self.native_rows("build_intervals.c")
        self.assertEqual(data["wake_drains"]["reported_lost"], 3)
        self.assertEqual(data["wakeups"]["async_signal"]["max_after_callback"], 4000)
        self.assertEqual(data["wakeups"]["command_buffer"]["samples"], 61)
        self.assertEqual(data["wakeups"]["gpu_observed"]["longest"]["total"], 8000)
        self.assertEqual((data["rows"], data["malformed"]), (5, 0))
        by_req = {r["req"]: r for r in data["largest"]}
        first, second = by_req[425000], by_req[435000]
        self.assertEqual(first["all_threads"]["allGfx"], 0)
        self.assertEqual(second["all_threads"]["allGfx"], 331000)
        self.assertEqual(first["builds"]["covered"], 325000)
        self.assertEqual(first["builds"]["pso"], 325000)
        self.assertEqual(first["builds"]["active1"], 1)
        self.assertEqual(second["builds"]["active0"], 1)
        self.assertEqual(second["builds"]["covered"], 5000)
        self.assertEqual(by_req[470000]["builds"]["covered"], 13000)
        self.assertEqual(by_req[515000]["builds"]["covered"], 0)

    def test_numeric_companions(self):
        info = b"LABBUILD n=2 req=30000 calls=20000 covered=3000 pso=2500 active0=1 active1=0\n"
        alloc = b"info:  LABALLOCLOAD type=3 calls=52 totalNs=400 maxNs=320\n"
        data = parse(line(), info, alloc, alloc, alloc.replace(b"320", b"888"))
        event, = data["largest"]
        self.assertEqual(event["builds"]["before_request_without_build_min"], 7000)
        self.assertEqual(event["display_interval"], dict(before_request=10000, request_to_gpu_end=7000,
                                                        after_gpu_end=3000))
        self.assertEqual(data["allocator_totals"], dict(copy=dict(
            reports=2, calls=104, total_ns=800, max_ns=320)))
        for bad in (info.replace(b"n=2", b"n=3"), info.replace(b"req=30000", b"req=40000"),
                    info.replace(b"pso=2500", b"pso=5000"), info.replace(b"covered=3000", b"covered=30000"),
                    info.replace(b"calls=20000", b"calls=10000"), info[:-1], info[:-1] + b"x"*5000 + b"\n"):
            report = parse(line(), bad)
            self.assertNotIn("builds", report["largest"][0])
            self.assertEqual(report["invalid_build_records"], 1)
        for sample in (line(), line() + b"unrelated\n" + info, info + line(), line(flags=16) + info):
            self.assertNotIn("builds", parse(sample)["largest"][0])

    def test_display_partition(self):
        for row in (line(gap=9000, gpuGap=10000), line(flags=1), line(flags=16),
                    line(gap=1800, gpuGap=8000, rest=160, busy=8000)):
            event, = parse(row)["largest"]
            pieces = event["display_interval"]
            self.assertEqual(sum(pieces.values()), event["gap"])
            self.assertTrue(all(n >= 0 for n in pieces.values()))
            self.assertEqual("after_request_unknown" in pieces, bool(event["flags"] & 1))

    def test_lag_change(self):
        # The previous display for each sparse row is absent from the stream.
        # GPU end can even precede that display. Use unclipped lags.
        data = line() + line(120, 100000, 25000, show=127226, lag=20226, gpuGap=26377)
        data += line(200, 200000, 25000, show=235957, lag=28957, gpuGap=12128)
        out = hitches.summarize(io.BytesIO(data), lag_change=True)
        text = "\n".join(hitches.explain(out))
        self.assertIn("-1.377 ms", text)
        self.assertIn("+12.872 ms", text)
        for event, previous, change in zip(out["largest"], (21603, 16085, 3000), (-1377, 12872, 0)):
            queue = event["queue"]
            self.assertEqual(queue.pop("previous_lag"), previous)
            self.assertEqual(queue.pop("lag_change"), change)
        self.assertEqual(out, parse(data))
        self.assertIn("-0.001 ms", "\n".join(hitches.explain(
            hitches.summarize(io.BytesIO(line(gpuGap=20001)), lag_change=True))))

    def test_lag_change_requires_trusted_endpoints(self):
        for raw in (line(flags=1, end=0, gpuGap=0, lag=0), line(flags=2), line(flags=16),
                    line(4, flags=4, drop=1), line(lost=1), line() + line(flags=8),
                    line() + line(gpuGap=16999), line() + line(lag=3001),
                    line() + b"LABHITCH ambiguous=1\n", line() + line(2, 50000),
                    line() + line(gpuGap=20001), line() + line(3, 50000, gpuGap=20001)):
            with self.subTest(raw=raw):
                out = hitches.summarize(io.BytesIO(raw), lag_change=True)
                self.assertEqual(out, parse(raw))
                self.assertNotIn("previous display", "\n".join(hitches.explain(out)))
        pair = line() + line(3, 50000, gap=20000, end=56000, lag=4000, gpuGap=19000)
        event = hitches.summarize(io.BytesIO(pair), lag_change=True)["largest"][1]
        self.assertEqual(event["queue"]["lag_change"], 1000)

    def test_texture_lifetimes(self):
        v = b"LABVIEWS bin=1 textures=7 keys=175 made=92 unused=83\n"
        sparse = b"LABVIEWS bin=3 textures=12 keys=52236 made=26142 unused=26094\n"
        out = parse(b"info:  " + v, line(), v, sparse)
        self.assertEqual(out["texture_views"]["1"], dict(reports=2, textures=14, keys=350, made=184, unused=166))
        self.assertEqual(out["texture_views"]["3"]["unused"], 26094)
        self.assertIn("513+ keys", "\n".join(hitches.explain(out)))
        self.assertNotIn("texture_views", out["largest"][0])
        for bad in (v.replace(b"bin=1", b"bin=4"), v.replace(b"bin=1", b"bin=0"),
                    v.replace(b"bin=1", b"bin=2"), v.replace(b"unused=83", b"unused=84"),
                    v.replace(b"made=92", b"made=0"), v.replace(b"keys=175", b"keys=18446744073709551616"),
                    v[:-1], v[:-1]+b" "*3000+v):
            out = parse(bad)
            self.assertEqual(out["invalid_view_records"], 1)
            self.assertNotIn("texture_views", out)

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


    def test_observer_handoff(self):
        a = b"LABBUILD n=2 req=30000 calls=20000 covered=19000 pso=0 active0=0 active1=1\n"
        out = parse(line(), a)
        self.assertTrue(out["largest"][0]["builds"]["coverage_upper_bound"])
        text = "\n".join(hitches.explain(out))
        self.assertIn("at most 19.00 ms", text)
        self.assertIn("delayed observer", text)
        closed = parse(line(), a.replace(b"active1=1", b"active1=0"))
        self.assertFalse(closed["largest"][0]["builds"]["coverage_upper_bound"])
        self.assertNotIn("at most", "\n".join(hitches.explain(closed)))

    def test_queue_retention(self):
        a = b"info:  LABQWAITC type=0 admitted=100 written=72 lost=28 allocation_failed=0\n"
        b = b"LABQWAITC type=0 admitted=5 written=0 lost=5 allocation_failed=1\r\n"
        rep = parse(a, b)
        self.assertEqual(rep["queue_retention"]["direct"], dict(
            queues=2, admitted=105, written=72, lost=33, allocation_failed=1, observed=0))
        self.assertIn("Count mismatch", "\n".join(hitches.explain(rep)))
        for bad in (a.replace(b"admitted=100", b"admitted=99"), a.replace(b"type=0", b"type=1"),
                    a.replace(b"72 lost=28", b"73 lost=27"), a.replace(b"failed=0", b"failed=1"),
                    b.replace(b"failed=1", b"failed=2"), a[:-1], a[:-1] + b"x"*5000 + b"\n"):
            data = parse(bad)
            self.assertEqual(data["invalid_wait_records"], 1)
            self.assertNotIn("queue_retention", data)

    def test_queue_waits(self):
        a = (b"info:  LABQWAIT type=0 kind=0 next=1 full=1 entry=100 lock=101 slot=80101 ready=80104 "
             b"present=0 encoded=80112 published=80115 exit=80118 prior=80000 signaled=80000 cleared=80100 "
             b"semaphore=0\n")
        b = a.replace(b"lock=101", b"lock=80101")
        c = (b"LABQWAIT type=0 kind=3 next=120 full=0 entry=1 lock=1 slot=1 ready=2 present=7001 "
             b"encoded=7002 published=7003 exit=7004 prior=0 signaled=0 cleared=0 semaphore=0\r\n")
        footer = b"LABQWAITC type=0 admitted=3 written=3 lost=0 allocation_failed=0\n"
        out = parse(a, b, c, footer)
        self.assertEqual(out["queue_retention"]["direct"]["observed"], 3)
        self.assertNotIn("Count mismatch", "\n".join(hitches.explain(out)))
        self.assertEqual(out["rows"], 0)
        data = out["submissions"]["direct_execute"]
        self.assertEqual((data["samples"], data["full"]), (2, 2))
        self.assertEqual((data["longest"]["slot"], data["longest"]["total"]), (80000, 80018))
        self.assertEqual(data["prior_release"]["clear"], 100)
        self.assertEqual(out["submissions"]["direct_present"]["longest"]["prepare_present"], 6999)
        self.assertNotIn("entry", json.dumps(out))
        self.assertIn("80.00 ms in slot", "\n".join(hitches.explain(out)))
        longer = a.replace(b"entry=100 lock=101", b"entry=1 lock=80101")
        summary = "\n".join(hitches.explain(parse(a, longer)))
        self.assertIn("80.10 ms in lock", summary)
        self.assertIn("80.00 ms in a separate submission", summary)
        bad = [a.replace(b"entry=100", b"entry=0"), a.replace(b"full=1", b"full=3"),
               a.replace(b"cleared=80100", b"cleared=80200"), a.replace(b"next=1", b"next=18446744073709551616"),
               a.replace(b"ready=80104", b"ready=79333"), c.replace(b"kind=3", b"kind=7"),
               c.replace(b"type=0", b"type=1"), c.replace(b"present=7001", b"present=0"),
               b"info: LABQWAIT not numeric\n", a.replace(b"semaphore=0", b"semaphore=0 token=secret")]
        out = parse(*bad)
        self.assertEqual(out["invalid_wait_records"], len(bad))
        self.assertNotIn("submissions", out)
        self.assertNotIn("secret", json.dumps(out))

    def test_wake_waits(self):
        a = b"LABWAKE kind=1 start=100 callback=35001 enqueued=35012 run=40110 end=40117 failed=0\n"
        b = b"LABWAKE kind=2 start=1 callback=0 enqueued=0 run=0 end=90001 failed=1\n"
        c = b"LABWAKEC n=120 arms=4 sent=3 sync=2 waits=5 observed=4 registration=4 lost=1\n"
        d = a.replace(b"callback=35001", b"callback=30000").replace(b"end=40117", b"end=40111")
        out = parse(c, a, b, c, d, b.replace(b"kind=2", b"kind=4").replace(b"failed=1", b"failed=0"))
        self.assertEqual(out["wake_drains"]["last"]["arms"], 4)
        self.assertEqual(out["wake_drains"]["reported_lost"], 2)
        self.assertEqual(out["wakeups"]["shared_event"], dict(samples=1, failed=1))
        self.assertEqual(out["wakeups"]["gpu_observed"]["longest"], dict(total=90000))
        async_sample = out["wakeups"]["async_signal"]
        self.assertEqual(async_sample["max_after_callback"], 10111)
        self.assertEqual(async_sample["longest"], dict(total=40017, until_callback=34901, listener=11,
                                                      dispatch=5098, set_event=7))
        bad = [a.replace(b"run=40110", b"run=2"), b.replace(b"callback=0", b"callback=4"),
               b.replace(b"kind=2", b"kind=0"), c.replace(b"lost=1", b"lost=4294967296"),
               a.replace(b"callback=35001", b"callback=035001"), c.replace(b"sent=3", b"sent=-1"),
               c.replace(b"arms=4", b"arms=9 extra=yes"), b.replace(b"failed=1", b"failed=2")]
        out = parse(*bad, a[:-1])
        self.assertEqual(out["invalid_wait_records"], len(bad))
        self.assertNotIn("wakeups", out)

    def test_conflicting_builds(self):
        a = b"LABBUILD n=2 req=30000 calls=20000 covered=3000 pso=0 active0=0 active1=0\n"
        b = a.replace(b"covered=3000", b"covered=15000")
        for first, second in ((a,b), (b,a), (a,b""), (b"",a)):
            out = parse(line(), first, line(), second)
            self.assertEqual(out["invalid_build_records"], 1)
            self.assertNotIn("builds", out["largest"][0])
        out = parse(line(), a, line(), a)
        self.assertEqual(out["largest"][0]["builds"]["covered"], 3000)

    def test_explain(self):
        build = b"LABBUILD n=2 req=30000 calls=20000 covered=3000 pso=0 active0=0 active1=0\n"
        out = parse(b"ignore raw information!\n", line(), build)
        text = "\n".join(hitches.explain(out))
        self.assertIn("10.00 ms before request", text)
        self.assertIn("7.00 ms of the visible", text)
        self.assertNotIn("raw information", text)
        self.assertEqual(parse(line(), build.replace(b"\n", b"\r\r\n"))["invalid_build_records"], 1)


if __name__ == "__main__":
    unittest.main()
