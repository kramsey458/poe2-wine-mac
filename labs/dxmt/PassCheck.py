"""Synthetic checks for passes.py. Every scene and time below is invented."""
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import hitches
import passes
import shaders
from HitchCheck import line

MS = 1000000
START = 1000 * MS * 1000
WALL = 1700000000


def row(width, height, ms, draws=1, shader=1, color=70, depth=0, load=2, blended=0, buffer=0, queue=0, kind=0, overlap=0, placed=0):
    """A pass that takes ms, starting overlap ms before the previous one ends."""
    return dict(width=width, height=height, ms=ms, draws=draws, shader=shader, color=color, depth=depth, load=load,
                blended=blended, buffer=buffer, queue=queue, kind=kind, overlap=overlap, placed=placed)


def matches(capture, path):
    return passes.cross_check(capture, passes.own_lines(capture, path)[2])


def pack(ticket, rows, request, shown, flags=passes.KEPT, busy=None, lost=0, encode=2 * MS, copies=(), waits=0, early=0, missed=(0, 0, 0), covered=None):
    at = first = request + MS
    body, psos = b"", b""
    for i, r in enumerate(rows):
        begin = at - int(r["overlap"] * MS)
        end = at = begin + int(r["ms"] * MS)
        formats = (r["color"],) + (0,) * 7 + (r["depth"], 0)
        ids = passes.mix(r["shader"] + 1) & 0xffffffff
        body += passes.ROW.pack(r["kind"], r["queue"], r["buffer"], 1, r["width"], r["height"], 1, 0,
                                (passes.DEPTH_PLACED if r["depth"] else 0) | (passes.SMALL_TILES if r.get("small") else 0), r["placed"], r["load"], 1, *formats,
                                r["draws"], 0, 1, r["blended"], 0, r["draws"], 3 * r["draws"], ids, 1, 0, 0, begin, end)
        psos += passes.PSO.pack(i, 1 if r["blended"] else 0, r["shader"], r["shader"], r["draws"], r["draws"], 3 * r["draws"])
    main = [r for r in rows if not r["queue"]]
    if not flags & passes.KEPT:
        body = psos = b""
    buffers = passes.BUFFER.pack(request - MS, request, first, at, 0, 4) if flags & passes.KEPT else b""
    n = len(rows) if flags & passes.KEPT else 0
    copies = copies if n else ()
    psos += b"".join(passes.COPY.pack(*c) for c in copies)
    if n and covered:
        flags |= passes.COUNTED
        psos += b"".join(c.to_bytes(8, "little") for c in covered)
    size = passes.HEAD.size + len(buffers) + len(body) + len(psos)
    head = passes.HEAD.pack(
        passes.FRAME, size, ticket, request - MS, request, shown, first, at, at - first if busy is None else int(busy * MS), 0,
        encode, request, sum(3 * r["draws"] for r in main), lost, sum(not r["kind"] for r in rows), sum(r["kind"] == 1 for r in rows),
        sum(r["kind"] == 2 for r in rows), sum(r["draws"] for r in rows if not r["kind"]), 0, 0, 0, 1 if n else 0, n, n, *missed, flags,
        len(copies), 0, waits, early)
    return head + buffers + body + psos


def capture(frames, every=1, slow=20000, block=0):
    return passes.FILE.pack(passes.MAGIC, 1, passes.HEAD.size, passes.BUFFER.size, passes.ROW.size, passes.PSO.size,
                            passes.COPY.size, every, slow, block, 0, 1 << 30, START, WALL) + b"".join(frames)


def series(scene, count, first=1, gap=10, at=START, **options):
    return [pack(first + i, scene(i) if callable(scene) else scene, at + i * gap * MS, at + (i * gap + 15) * MS, **options)
            for i in range(count)]


QUIET = [row(1000, 1000, .5, 10, color=0, depth=252)] * 3 + [
    row(2000, 1000, 2, 100, depth=252, load=0), row(2000, 1000, 1, 1, shader=7), row(500, 500, .25, 1, shader=8)]
# One new pass in front moves every ordinal. Shadows double in number, scene
# draws double, one screen pass costs twice as much for the same work.
FIGHT = [row(800, 800, 1.5, 40, color=115, blended=40, shader=9)] + [row(1000, 1000, .5, 10, color=0, depth=252)] * 6 + [
    row(2000, 1000, 4, 200, depth=252, load=0), row(2000, 1000, 2, 1, shader=7), row(500, 500, .25, 1, shader=8)]


class PassCheck(unittest.TestCase):
    def test_layout_matches_the_recorder(self):
        patch = (HERE / "patches/58-pass-capture.patch").read_text()
        sizes = dict(re.findall(r"sizeof\(struct p_(\w+)\) == (\d+)", patch))
        self.assertEqual(sizes, {k: str(v.size) for k, v in (("file", passes.FILE), ("head", passes.HEAD), ("buffer", passes.BUFFER),
                                                             ("row", passes.ROW), ("pso", passes.PSO), ("copy", passes.COPY))})
        flags = re.search(r"enum \{ (P_KEPT = 1.*?) \};", patch.replace("\n+", "\n"), re.S).group(1)
        for name, value in re.findall(r"P_(\w+) = (\d+)", flags):
            self.assertEqual(getattr(passes, name), int(value), name)
        flags = dict(re.findall(r"P_COPY_(\w+) = (\d+)", patch))
        self.assertEqual([int(flags[k]) for k in ("WHOLE", "SOURCE", "TARGET", "SOURCE_PLACED", "TARGET_PLACED")],
                         [passes.WHOLE, passes.COPY_SOURCE, passes.COPY_TARGET, passes.SOURCE_PLACED, passes.TARGET_PLACED])
        limits = dict(re.findall(r"P_(ROWS|PSOS|BUFFERS|COPIES) = (\d+)", patch))
        self.assertEqual(limits, dict(ROWS="1024", PSOS="4096", BUFFERS="128", COPIES="256"))

    def growth(self, before, after):
        c = passes.read_binary(capture(series(before, 40) + series(after, 40, 41, at=START + 400 * MS)))
        r = passes.analyse(c, "0:0.4", "0.4:9")
        self.assertAlmostEqual(r["growth_ms"], r["combat"]["gpu_ms"] - r["quiet"]["gpu_ms"], 6)
        for g in r["growth"]:
            self.assertAlmostEqual(sum(g[k] for k in ("more_passes_ms", "more_pixels_ms", "more_draws_ms", "cost_per_draw_ms")),
                                   g["growth_ms"], 9)
        return r

    def test_each_cause_is_found_by_signature(self):
        r = self.growth(QUIET, FIGHT)
        found = {g["name"]: g for g in r["growth"]}
        cause = ("more_passes_ms", "more_pixels_ms", "more_draws_ms", "cost_per_draw_ms")
        for name, want in (("800x800 RGBA16F c", (1.5, 0, 0, 0)), ("1000x1000 D32F d", (1.5, 0, 0, 0)),
                           ("2000x1000 RGBA8/D32F d", (0, 0, 2, 0)), ("2000x1000 RGBA8 c", (0, 0, 0, 1)), ("500x500 RGBA8 c", (0, 0, 0, 0))):
            g = next(v for k, v in found.items() if k.startswith(name))
            for k, v in zip(cause, want):
                self.assertAlmostEqual(g[k], v, 6, (name, k))
        self.assertEqual(len(found), 5)
        self.assertAlmostEqual(r["growth_ms"], 6)
        new = r["shaders"][0]
        self.assertEqual((new["shader"], new["after"], new["blended"]), ("00000001", 260, False))
        self.assertIn(("00000009", 0, 40), [(s["shader"], s["before"], s["after"]) for s in r["shaders"]])

    def test_changed_resolution_is_the_same_pass(self):
        half = lambda w, h, k: [row(w, h, 4 * k, 50, depth=252), row(w, h, k, 1, shader=5, color=80), row(w // 2, h // 2, k / 4, 1, shader=6),
                                row(w // 4, h // 4, k / 16, 1, shader=6)]
        r = self.growth(half(1600, 900, 1), half(2000, 1125, 1.5625))
        self.assertEqual(len(r["growth"]), 4)
        for g in r["growth"]:
            self.assertAlmostEqual(g["more_pixels_ms"], g["growth_ms"], 2, g)

    def test_shared_time_is_split_and_adds_up(self):
        rows = [passes.Pass(*(0,) * 9, (0,) * 10, *(0,) * 10, t) for t in ((0, 0, 100, 200), (150, 180, 200, 300), (0, 0, 0, 0))]
        self.assertEqual(passes.shares(rows), [85, 115, 0])
        self.assertEqual(passes.union([s for r in rows for s in passes.stages(r)]), 200)

    def test_a_frame_kept_for_being_slow_does_not_bias_the_mean(self):
        frames = []
        for i in range(1, 701):
            slow = i % 50 == 3
            kept = slow or i % 7 == 0
            frames.append(pack(i, FIGHT if slow else QUIET, START + i * 10 * MS, START + (i * 10 + 15) * MS,
                               passes.KEPT * kept | passes.SLOW * slow, busy=None if kept else 5))
        c = passes.read_binary(capture(frames, every=7))
        used = passes.sampled(c, c.frames, 1500)
        self.assertEqual(len(used), 100)
        self.assertEqual(sum(f.head.flags & passes.SLOW != 0 for f in used), 2)
        r = passes.losses(c)
        self.assertEqual((r["sampled_due"], r["sampled_kept"], r["slow"], r["missing"]), (100, 100, 14, 0))
        top = passes.heaviest(c, used, 60)
        self.assertEqual(len(top), 60)
        self.assertEqual({f["ticket"] % 50 for f in top[:14]}, {3})
        self.assertTrue(top[0]["detailed"] and top[0]["above_reference"])
        self.assertTrue(any(not f["detailed"] and not f["above_reference"] for f in top))
        self.assertEqual(sorted((f["gpu_ms"] for f in top), reverse=True), [f["gpu_ms"] for f in top])

    def test_a_full_pipeline_list_does_not_drop_the_heaviest_frames(self):
        over = passes.KEPT | passes.OVERFLOW
        def growth(flags, missed, share=1):
            fight = [pack(41 + i, FIGHT, START + (400 + i * 10) * MS, START + (415 + i * 10) * MS,
                          flags if i % share == 0 else passes.KEPT, missed=missed if i % share == 0 else (0, 0, 0)) for i in range(40)]
            c = passes.read_binary(capture(series(QUIET, 40) + fight))
            return passes.analyse(c, "t1:t41", "t41:t81")
        for share in (1, 2):
            r = growth(over, (0, 300, 0), share)
            self.assertEqual((r["combat"]["sampled"], r["combat"]["short_lists"]), (40, 40 // share))
            self.assertAlmostEqual(r["growth_ms"], 6)
        self.assertEqual((r["losses"]["missed_pipelines"], r["losses"]["unusable"]), (6000, 0))
        text = io.StringIO()
        passes.show(r, 5, text)
        self.assertIn("20 sampled frames overflowed the pipeline list", text.getvalue())
        # A pass without a row, without a time or in an unrecorded command buffer does count against the frame.
        for flags, missed in ((over, (1, 0, 0)), (over, (0, 300, 1)), (over | passes.NO_BUFFER, (0, 0, 0)), (passes.KEPT | passes.GPU_ERROR, (0, 0, 0))):
            r = growth(flags, missed, 2)
            self.assertEqual((r["combat"]["sampled"], r["losses"]["unusable"]), (20, 20))
            with self.assertRaisesRegex(ValueError, "Fewer than five"):
                growth(flags, missed)

    def test_overlapping_frames_are_called_out(self):
        text = lambda r: (out := io.StringIO(), passes.show(r, 5, out))[0].getvalue()
        apart = passes.analyse(passes.read_binary(capture(series(QUIET, 80))), "t1:t41", "t41:t81")
        self.assertEqual((apart["crowding"]["pairs"], apart["crowding"]["overlapping"]), (79, 0))
        self.assertAlmostEqual(apart["crowding"]["ratio"], .475)
        self.assertIn("GPU busy time adds up to 375 ms in 790 ms, 47.5%. 0 of 79 frames", text(apart))
        self.assertNotIn("WARNING", text(apart))
        # FIGHT takes 10.75 ms and starts every 10 ms, so each frame shares .75 ms with the next one.
        r = passes.analyse(passes.read_binary(capture(series(QUIET, 40) + series(FIGHT, 40, 41, at=START + 400 * MS))), "t1:t41", "t41:t81")
        c = r["combat"]["crowding"]
        self.assertEqual((c["pairs"], c["overlapping"], r["quiet"]["crowding"]["overlapping"]), (39, 39, 0))
        self.assertAlmostEqual(c["ratio"], 1.075)
        self.assertAlmostEqual(c["shared_ms"], 39 * .75)
        self.assertIn("  WARNING: frames overlap on the GPU. 39 of 39 began", text(r))

    def test_longest_gaps_and_the_place_for_their_causes(self):
        frames, at = [], 0
        for i in range(1, 101):
            at += {30: 400, 60: 90, 61: 40}.get(i, 10)
            shown = 0 if i == 60 else START + (at + 15) * MS
            frames.append(pack(i, QUIET, START + at * MS, shown, passes.KEPT | (passes.DROPPED if i == 60 else 0), encode=(300 if i == 30 else 2) * MS))
        c = passes.read_binary(capture(frames))
        v = passes.gaps(c)
        self.assertEqual([(g["ticket"], g["interval_ms"], g["request_step_ms"], g["encode_ms"], g["cause"]) for g in v["longest"]],
                         [(30, 400, 400, 300, None), (61, 130, 130, 2, None)])
        self.assertEqual((v["total"], v["explained"], v["longest"][0]["clock"]), (2, 0, c.clock(START + 300 * MS)))
        self.assertEqual([g["interval_ms"] for g in v["longest"]], [passes.intervals(c.frames)["max_ms"], 130])
        self.assertEqual(len(passes.gaps(c, count=1)["longest"]), 1)
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "Game.log"
            path.write_bytes(b"x\nLABGAP n=30 cause=pipeline-compile ms=380.5 count=12\nLABGAP n=61 cause=load\nLABGAP n=62\nLABGAP n=5 cause=other\n")
            r = passes.analyse(c, "t1:t29", "t62:t101", log=path)
        self.assertEqual([g["cause"] for g in r["gaps"]["longest"]], ["pipeline-compile ms=380.5 count=12", "load"])
        text = io.StringIO()
        passes.show(r, 5, text)
        self.assertIn("2 intervals past 25 ms. The driver named a cause for 2.", text.getvalue())
        self.assertRegex(text.getvalue(), r"t30 .* interval   400\.0 \| since the last request   400\.0 encode  300\.0 .*\| pipeline-compile ms=380\.5")
        r = passes.analyse(c, "t1:t29", "t62:t101")
        text = io.StringIO()
        passes.show(r, 5, text)
        self.assertIn("This build logs no cause", text.getvalue())
        self.assertIn("cause not logged", text.getvalue())

    def test_every_process_of_a_launch_is_reported(self):
        # The patcher draws a few frames and then hands over to the game, which gets the name with .1.
        game = series(QUIET, 40, at=START + 9000 * MS) + series(FIGHT, 80, 41, at=START + 9400 * MS)
        rows = lambda data: b"".join(line(n=x.ticket, req=x.request // 1000, show=x.shown // 1000, end=x.last // 1000)
                                     for x in (f.head for f in passes.read_binary(data).frames[1:]))
        patcher, game = capture(series(QUIET, 8)), capture(game)
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            first = folder / "Passes-1.bin"
            first.write_bytes(patcher)
            (folder / "Passes-1.bin.1").write_bytes(game)
            (folder / "Passes-1.bin.2").write_bytes(b"")
            (folder / "Passes-2.bin").write_bytes(game)
            (folder / "Game.log").write_bytes(
                b"LABRUN Passes-1.bin driver=1 X=1\n" + rows(patcher) + b"LABGAP n=5 cause=patcher\n" + rows(game) +
                b"info:  LABHINTS presents=60 discards=60 aliases=0\nLABHITCH ambiguous=1\n\nLABRUN Passes-2.bin driver=1 X=1\n" + rows(game))
            self.assertEqual([p.name for p in passes.family(first)], ["Passes-1.bin", "Passes-1.bin.1", "Passes-1.bin.2"])
            self.assertEqual([p.name for p in passes.family(folder / "Passes-1.bin.1")], ["Passes-1.bin.1"])
            run = lambda *a: subprocess.run([sys.executable, "-IB", str(HERE / "passes.py"), *map(str, a)], capture_output=True, text=True, timeout=30)
            r = run(first, "--quiet", "t1:t41", "--combat", "t41:t200", "--json", folder / "a.json")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("This launch wrote 3 files", r.stdout)
            self.assertIn("Passes-1.bin.2: The capture is empty.", r.stderr)
            long, short = r.stdout.split("\n==== ")[1:]  # the game first
            self.assertTrue(long.startswith("Passes-1.bin.1, 120 frames") and short.startswith("Passes-1.bin, 8 frames"))
            for text in ("Against the interval log: matched 119, different 0, only in the log 0", "Options: driver=1 X=1", "DiscardResource 1.00",
                         "WARNING: a second window or layer presented (LABHITCH ambiguous=1). The recording stops there."):
                self.assertIn(text, long)
            self.assertIn("0 intervals past 25 ms.", short)
            self.assertIn("Quiet and busy parts were not compared. Fewer than five", short)
            data = json.loads((folder / "a.json").read_text())["files"]
            self.assertEqual(list(data), ["Passes-1.bin.1"])
            self.assertTrue(data["Passes-1.bin.1"]["ambiguous"])
            r = run(first, folder / "Passes-2.bin", "--quiet", "t1:t41,t1:t41", "--combat", "t41:t200,t41:t200")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("the same launch also wrote Passes-1.bin with 8 frames", r.stdout)
            self.assertIn("Fight 2 against fight 1: +0.00 ms", r.stdout)
            self.assertEqual(r.stdout.count("(LABHITCH ambiguous=1)"), 1)
            self.assertEqual(r.stdout.count("frames overlap on the GPU"), 2)
            self.assertNotIn("OPTIONS NOT RECORDED", r.stdout)

    def test_intervals_count_only_what_was_seen(self):
        shown = [100, 110, 120, 150, 210, 320, None, 340, 0, 370, 380]  # ms. None was dropped, 0 has no result
        frames = [pack(i + 1, QUIET, START + i * 10 * MS, (s or 0) * MS,
                       passes.KEPT | (passes.DROPPED if s is None else passes.NO_DISPLAY if s == 0 else 0)) for i, s in enumerate(shown)]
        v = passes.intervals(passes.read_binary(capture(frames)).frames)
        # 10 10 30 60 110 20 (across the drop) and 10. The step across the unknown result is not claimed.
        self.assertEqual((v["count"], v["over_25_ms"], v["over_50_ms"], v["over_100_ms"]), (7, 3, 2, 1))
        self.assertAlmostEqual(v["observed_s"], .25)
        self.assertAlmostEqual(v["coverage"], 250 / 280)
        self.assertAlmostEqual(v["excess_over_20_ms_per_minute"], 140 / (.25 / 60))
        del frames[2]
        v = passes.intervals(passes.read_binary(capture(frames)).frames)
        self.assertEqual((v["count"], v["max_ms"]), (5, 110))
        self.assertEqual(passes.losses(passes.read_binary(capture(frames)))["missing"], 1)

    def test_time_from_gpu_end_to_display(self):
        # QUIET takes 4.75 ms of GPU time and starts 1 ms after the request.
        after = [2, 2.5, 3, 4, 4.4, 5, 8, 16, 17, 18]
        frames = [pack(i + 1, QUIET, START + i * 20 * MS, START + int((i * 20 + 5.75 + a) * MS)) for i, a in enumerate(after)]
        frames += [pack(11, QUIET, START + 200 * MS, 0, passes.KEPT | passes.NO_DISPLAY), pack(12, QUIET, START + 220 * MS, 0, passes.KEPT | passes.DROPPED)]
        c = passes.read_binary(capture(frames))
        v = passes.delivery(c.frames)
        self.assertEqual([round(v[k], 6) for k in ("frames", "p10_ms", "p50_ms", "p90_ms", "held_share")], [10, 2, 4.4, 17, .5])
        self.assertIsNone(passes.delivery(c.frames[-2:])["held_share"])
        r = passes.analyse(c, "t1:t6", "t6:t13")
        self.assertEqual([r[k]["delivery"]["held_share"] for k in ("quiet", "combat")], [0, 1])
        self.assertAlmostEqual(next(f for f in r["heaviest"] if f["ticket"] == 8)["after_gpu_ms"], 16)
        text = io.StringIO()
        passes.show(r, 5, text)
        self.assertIn("GPU end to display ms: p10 5.00, p50 16.00, p90 18.00. 100% of 5 frames", text.getvalue())

    def test_torn_and_damaged_files(self):
        data = capture(series(QUIET, 3))
        whole = passes.read_binary(data)
        self.assertEqual((len(whole.frames), whole.torn), (3, 0))
        for cut in (1, 200, len(data) // 3 - 100):
            part = passes.read_binary(data[:-cut])
            self.assertEqual(len(part.frames), 2)
            self.assertGreater(part.torn, 0)
        head = passes.FILE.size
        for bad in (b"", data[:20], b"X" + data[1:], data[:8] + b"\2" + data[9:], data[:head] + b"X" + data[head + 1:],
                    data[:head + 4] + b"\0" + data[head + 5:]):
            with self.assertRaises(ValueError):
                passes.read_binary(bad)

    def test_quiet_and_busy_seconds_are_found(self):
        scenes = [QUIET, FIGHT, QUIET]
        frames = [pack(i + 1, [row(100, 100, .1)] if i < 300 else scenes[(i - 300) // 700 % 3],
                       START + i * 10 * MS, START + (i * 10 + 15) * MS) for i in range(2400)]
        r = passes.analyse(passes.read_binary(capture(frames, every=1)))
        self.assertAlmostEqual(r["quiet"]["gpu_ms"], 4.75)
        self.assertAlmostEqual(r["combat"]["gpu_ms"], 10.75)
        self.assertGreaterEqual(r["quiet"]["from_s"], 3)
        with self.assertRaises(ValueError):
            passes.analyse(passes.read_binary(capture(frames[:200])))

    def test_ranges(self):
        c = passes.read_binary(capture(series(QUIET, 500)))
        first = lambda text: [passes.pick(c, text)[i].head.ticket for i in (0, -1)]
        self.assertEqual(first("1:2"), [101, 200])
        self.assertEqual(first("4:"), [401, 500])
        self.assertEqual(first("t7:t9"), [7, 8])
        day = lambda s: time.strftime("%H:%M:%S", time.localtime(WALL + s))
        self.assertEqual(first(f"{day(1)}-{day(3)}"), [101, 300])
        self.assertEqual(c.clock(START + 2000 * MS), day(2))
        for bad in ("5:1", "x", "9-", "1:2-3:4"):
            with self.assertRaises(ValueError):
                passes.pick(c, bad)

    def test_recorder_measures_itself(self):
        frames = []
        for i in range(400):
            paused = i // 50 % 4 in (1, 2)
            frames.append(pack(i + 1, QUIET, START + i * 10 * MS, START + (i * 10 + 15) * MS, passes.PAUSED if paused else passes.KEPT,
                               busy=5 if paused else 5.5))
        v = passes.self_check(passes.read_binary(capture(frames, block=50)))
        self.assertEqual((v["paused"]["gpu_ms"], v["recording"]["gpu_ms"], v["paused"]["interval_ms"]), (5, 5.5, 10))
        self.assertGreater(v["paused"]["frames"], 190)

    def test_the_interval_log_shares_the_tickets(self):
        c = passes.read_binary(capture(series(QUIET, 5)))
        h = [f.head for f in c.frames]
        log = b"".join(line(n=x.ticket, req=x.request // 1000, show=x.shown // 1000, end=x.last // 1000) for x in h[1:])
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "Game.log"
            path.write_bytes(b"other\n" + log)
            self.assertEqual(matches(c, path), dict(matched=4, different=0, only_in_log=0))
            path.write_bytes(line(n=2, show=5, end=5) + line(n=7) + log)  # an earlier launch
            self.assertEqual(matches(c, path), dict(matched=4, different=0, only_in_log=0))
            path.write_bytes(line(n=2, show=5, end=5) + b"".join(log.splitlines(True)[1:]) + line(n=9))
            self.assertEqual(matches(c, path), dict(matched=4, different=1, only_in_log=1))

    def test_the_log_names_the_launch_of_a_capture(self):
        c = passes.read_binary(capture(series(QUIET, 5)))
        good = b"".join(line(n=x.ticket, req=x.request // 1000, show=x.shown // 1000, end=x.last // 1000)
                        for x in (f.head for f in c.frames))
        other = line(n=1, show=5, end=5) + line(n=2, show=9, end=9)
        hint = b"info:  LABHINTS presents=%d discards=60 aliases=0\n"
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "Game.log"
            path.write_bytes(other + b"\nLABRUN a.bin driver=1 X=1\n" + good + hint % 60 + other + hint % 60 +
                             b"cut off\nLABRUN b.bin driver=1 X=1 Y=2\n" + other + hint % 120)
            self.assertEqual(passes.launches(path), {"a.bin": "driver=1 X=1", "b.bin": "driver=1 X=1 Y=2"})
            self.assertEqual(passes.launches(path.with_name("none")), {})
            c.name = "a.bin"  # The first of three launches after an older one.
            self.assertEqual(matches(c, path), dict(matched=5, different=0, only_in_log=0))
            self.assertEqual(passes.hints(passes.own_lines(c, path)[1]), [(60, 60, 0)])
            c.name = "b.bin"
            self.assertEqual(matches(c, path), dict(matched=2, different=2, only_in_log=0))
            self.assertEqual(passes.hints(passes.own_lines(c, path)[1]), [(120, 60, 0)])
            c.name = "c.bin"
            with self.assertRaisesRegex(ValueError, "does not mention c.bin"):
                matches(c, path)

    def test_recordings_side_by_side(self):
        dear = [dict(r, ms=r["ms"] * (2 if r["shader"] == 7 else 1)) for r in FIGHT]
        scenes = lambda fight: series(QUIET, 1200) + series(fight, 1200, 1201, at=START + 12000 * MS)
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            files = [folder / f"{n}.bin" for n in "abc"]
            for f, fight in zip(files, (FIGHT, dear, FIGHT)):
                f.write_bytes(capture(scenes(fight)))
            (folder / "Game.log").write_bytes(b"LABRUN a.bin driver=1 X=1\n\nLABRUN b.bin driver=1 X=1 Y=2\n")
            run = lambda *a: subprocess.run([sys.executable, "-IB", str(HERE / "passes.py"), *map(str, a)],
                                            capture_output=True, text=True, timeout=60)
            r = run(*files[:2], "--json", folder / "r.json")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("Same options in all: X=1 driver=1", r.stdout)
            self.assertRegex(r.stdout, r"1  a\.bin \S+  only here: nothing  2400 frames")
            self.assertRegex(r.stdout, r"2  b\.bin \S+  only here: Y=2  2400 frames")
            self.assertIn("Fight 2 against fight 1: +2.00 ms a frame. From passes +0.00, pixels +0.00, draws +0.00, cost per draw +2.00.", r.stdout)
            one, two = json.loads((folder / "r.json").read_text())
            self.assertAlmostEqual(one["quiet"]["gpu_ms"], 4.75)
            self.assertAlmostEqual(two["combat"]["gpu_ms"], 12.75)
            self.assertAlmostEqual(two["against_first"]["rows"][0]["cost_per_draw_ms"], 2)
            r = run(*files, "--quiet", "0:9,0:9,0:9", "--combat", "13:20,13:20,0:9")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("Same options in all: none recorded", r.stdout)
            self.assertIn("OPTIONS NOT RECORDED", r.stdout)
            self.assertIn("Fight 3 against fight 1: -6.00 ms a frame.", r.stdout)
            self.assertIn("Options: driver=1 X=1 Y=2", run(files[1]).stdout)  # found beside the capture
            self.assertNotIn("Options:", run(files[2]).stdout)
            for bad in ((*files, "--quiet", "0:9", "--combat", "13:20"), (*files, "--combat", "1:9,1:9,1:9"),
                        (*files[:2], "--log", folder / "Game.log")):
                self.assertNotEqual(run(*bad).returncode, 0)

    def test_copies_targets_and_waits(self):
        packed, both = passes.PACKED, passes.COPY_SOURCE | passes.COPY_TARGET
        scene = [row(2000, 1000, 2, color=packed, placed=1, depth=252), row(2000, 1000, 1, color=packed), row(500, 500, 1, color=70)]
        exact = (1, 2000, 1000, packed, packed, both | passes.WHOLE | passes.SOURCE_PLACED, 0, 1, 2000000)
        other = (1, 500, 500, 70, 0, passes.COPY_SOURCE | passes.WHOLE, 0, 40, 10000000)
        part = (1, 64, 64, 0, packed, passes.COPY_TARGET, 0, 3, 3 * 4096)
        frames = [pack(i + 1, scene, START + i * 10 * MS, START + (i * 10 + 15) * MS, waits=2, early=i == 45,
                       copies=[other, part] + [exact] * (i >= 40)) for i in range(400)]
        log = b"".join(b"info:  LABHINTS presents=%d discards=%d aliases=%d\n" % v for v in
                       [(60, 9, 9), (120, 9, 9), (60, 60, 0), (120, 120, 0), (180, 180, 0), (240, 360, 60), (300, 540, 120)])
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "Game.log"
            path.write_bytes(log)
            r = passes.analyse(passes.read_binary(capture(frames)), "t1:t41", "t181:t301", log=path)
        q, c = r["quiet"], r["combat"]
        self.assertEqual([(x["source"], x["target"], x["other"], x["whole"], x["per_frame"]) for x in c["copies"]],
                         [("RG11B10F placed", "RG11B10F committed", "same format", True, 1), ("buffer", "RG11B10F committed", "buffer", False, 3),
                          ("RGBA8 committed", "buffer", "buffer", True, 40)])
        self.assertEqual([x["packed"] for x in q["copies"]], [True, False])
        self.assertAlmostEqual(c["copies"][0]["megapixels"], 2)
        self.assertEqual([(x["format"], x["uses"], x["placed"]) for x in q["targets"]], [("RG11B10F", 2, 1), ("D32F", 1, 1), ("RGBA8", 1, 0)])
        self.assertEqual((q["waits"], q["early_waits"], c["early_waits"]), (2, 0, 0))
        self.assertEqual(c["hints"], dict(presents=120, discards=3, aliases=1))
        self.assertEqual(q["hints"]["presents"], 60)
        text = io.StringIO()
        passes.show(r, 5, text)
        self.assertIn("copy RG11B10F placed to RG11B10F committed (same format) 2000x1000 whole: 1.00 a frame", text.getvalue())

    def test_older_rows(self):
        c = passes.read_binary(capture(series(QUIET, 6)))
        text = io.StringIO()
        passes.legacy_text(c, text)
        old = passes.read_text(text.getvalue().encode() + b"LABPASS 1 2\nnoise\n")
        self.assertEqual((len(old.frames), old.torn, old.legacy), (6, 1, True))
        for a, b in zip(c.frames, old.frames):
            self.assertEqual(passes.shares(a.rows()), passes.shares(b.rows()))
            self.assertEqual([(r.width, r.formats, r.draws, r.shaders) for r in a.rows()],
                             [(r.width, r.formats, r.draws, r.shaders) for r in b.rows()])
        self.assertAlmostEqual(sum(g["growth_ms"] for g in passes.compare(old.frames[:3], old.frames[3:])), 0)
        r = passes.analyse(old, other=old)
        shown = io.StringIO()
        passes.show(r, 5, shown)
        self.assertNotRegex(shown.getvalue(), "copy|placed|waits")  # never recorded, so never claimed
        with self.assertRaises(ValueError):
            passes.read_text(b"nothing here\n")

    def test_command(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            (folder / "a.bin").write_bytes(capture(series(QUIET, 40) + series(FIGHT, 80, 41, at=START + 400 * MS)))
            run = lambda *a: subprocess.run([sys.executable, "-IB", str(HERE / "passes.py"), str(folder / "a.bin"), *a],
                                            capture_output=True, text=True, timeout=30)
            (folder / "Game.log").write_bytes(line(n=7) + b"info:  LABHINTS presents=60 discards=60 aliases=0\n")
            r = run("--quiet", "0:0.4", "--combat", "t41:t200", "--json", str(folder / "a.json"), "--log", str(folder / "Game.log"))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("Heaviest 60 frames", r.stdout)
            self.assertIn("Against the interval log: matched 1", r.stdout)
            self.assertIn("DiscardResource 1.00", r.stdout)
            data = json.loads((folder / "a.json").read_text())
            self.assertEqual(len(data["heaviest"]), 60)
            self.assertAlmostEqual(data["growth_ms"], 6)
            self.assertIn("They show where time went, not why.", r.stdout)
            r = run("--quiet", "5:1", "--combat", "1:2")
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("Invalid range 5:1", r.stdout)
            self.assertIn("intervals past 25 ms.", run().stdout)  # too short to divide, still worth reading
            (folder / "a.bin").write_bytes(b"")
            self.assertIn("empty", run().stderr)

    def test_shader_counts(self):
        fields = "math half divide special strict mad integer compare convert derivative constant handle device shared store atomic discard".split()
        rest = "branches loops depth loop_math loop_texture loop_load inputs used targets writes_depth early".split()
        def entry(shader, math, **more):
            v = dict(dict.fromkeys(fields + rest, 0), math=math)
            text = " ".join(f"{k}={more.pop(k, n)}" for k, n in v.items())
            return f"{shader:08x} fragment {text}" + "".join(f" {k.replace('__', ':')}={n}" for k, n in more.items()) + "\n"
        scene = [row(2000, 1000, 2, 30, shader=1, depth=252), row(2000, 1000, 1, 1, shader=7), row(500, 500, .25, 1, shader=8)]
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            path = folder / "Passes-a-1.bin.1"
            path.write_bytes(capture(series(scene, 40)))
            self.assertEqual(shaders.beside(path), folder / "Shaders-a-1.txt")
            # Two processes, a repeated shader, one that no pass drew and a torn last line.
            (folder / "Shaders-a-1.txt").write_text(entry(1, 100, loops=2, **{"2d__auto": 9}) + entry(5, 9))
            (folder / "Shaders-a-1.txt.1").write_text(entry(1, 100, loops=2, **{"2d__auto": 9}) + entry(7, 40, mad=3, discard=1) + "00000008 frag")
            known, made, bad = shaders.counts(folder / "Shaders-a-1.txt")
            self.assertEqual((made, sorted(known), bad, known[7][1]["mad"], known[1][1]["2d:auto"]), ({}, [1, 5, 7], 1, 3, 9))
            frames = passes.read(path).frames
            groups = shaders.consist(frames, known)
            self.assertEqual([(round(g["ms"], 3), g["draws"], g["known"], g["by"]) for g in groups],
                             [(2, 30, 1, "draws"), (1, 1, 1, "draws"), (.25, 1, 0, "draws")])
            self.assertEqual([g["mean"].get("math") for g in groups], [100, 40, None])
            r = subprocess.run([sys.executable, "-IB", str(HERE / "shaders.py"), str(path)], capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("3 shaders counted, 1 lines not understood. 1 of them have multiply-adds that DXMT leaves unfused.", r.stdout)
            self.assertRegex(r.stdout, "100% 00000001 +100 .*  2d:auto 9\n")
            self.assertRegex(r.stdout, "100% 00000007 +40 .* discards\n")
            self.assertIn("100% 00000008 no counts", r.stdout)
            (folder / "Shaders-a-1.txt").write_text("\n")
            (folder / "Shaders-a-1.txt.1").unlink()
            r = subprocess.run([sys.executable, "-IB", str(HERE / "shaders.py"), str(path)], capture_output=True, text=True, timeout=30)
            self.assertIn("Shaders-a-1.txt has no shader counts.", r.stderr)

    def test_covered_pixels_weigh_the_shaders(self):
        rows = [r for r in passes.read_binary(capture(series([row(100, 100, 1, 9, shader=1, depth=252)], 1))).frames[0].rows()]
        frame = passes.Frame(None, rows=rows, psos=[(0, 0, 1, 1, 8, 8, 24), (0, 0, 2, 2, 1, 1, 3)])
        frame.covered = lambda: [100, 300]
        known = {1: ("fragment", dict(math=10)), 2: ("fragment", dict(math=50))}
        group, = shaders.consist([frame], known)
        self.assertEqual((group["by"], group["mean"]["math"], [s[:2] for s in group["shaders"]]), ("pixels", 40, [(2, .75), (1, .25)]))
        frame.covered = lambda: None
        self.assertAlmostEqual(shaders.consist([frame], known)[0]["mean"]["math"], (8 * 10 + 50) / 9)
        self.assertEqual(group["states"], [])

    def test_fixed_states(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "Shaders-a-1.txt"
            lines = ["%08x fragment math=1 half=0 discard=%u writes_depth=%u early=0 coverage=0 writes=%u" % v for v in
                     ((1, 1, 0, 0), (2, 0, 0, 0), (3, 1, 1, 0), (4, 1, 0, 1))]
            opaque, alpha, one = "15:0:0:0:0:0:0:0", "15:1:0:4:5:0:1:5", "15:1:0:1:0:0:1:0"
            pipe = lambda i, shader, *targets, samples=1, coverage=0, depth=260, early=0: (
                f"{i:08x} pipeline {shader:08x} samples={samples} coverage={coverage} depth={depth} early={early}"
                + "".join(f" target{k}={t}" for k, t in enumerate(targets)))
            lines += [pipe(0x10, 1, "92:" + opaque, "65:" + opaque), pipe(0x11, 1, "92:" + alpha, "115:" + alpha, "92:7:0:0:0:0:0:0:0"),
                      pipe(0x12, 1, "92:" + one, "115:15:1:0:1:0:0:1:1", early=1), pipe(0x13, 2, "80:15:1:3:1:1:1:2:3"), pipe(0x14, 3, "80:" + opaque),
                      pipe(0x15, 4, "80:" + opaque), pipe(0x16, 1, "80:" + opaque, samples=4), pipe(0x17, 1, "80:" + opaque, coverage=1),
                      pipe(0x18, 0, depth=0), pipe(0x19, 1, "80:0:1:0:4:5:0:1:5")]
            path.write_text("\n".join([*lines, "0000001a pipeline 00000001 samples=1", ""]))
            known, made, bad = shaders.counts(path)
            self.assertEqual((len(known), len(made), bad), (4, 10, 1))
            self.assertEqual([shaders.blending(made[i]) for i in sorted(made)], [
                "2x opaque", "srcA,1-srcA + srcA,1-srcA|1,1-srcA + opaque mask 7", "1,0 + 1,0|1,1", "min 1,1|sub src,1-src", "opaque", "opaque", "opaque",
                "opaque", "no color", "unwritten"])
            self.assertEqual([[shaders.changes(t) for t in made[i].targets] for i in (0x10, 0x11, 0x12, 0x13, 0x19)],
                             [[False] * 2, [True, True, False], [False, True], [True], [False]])
            less, equal, writes, stencil, counted = 1 << 10, 2 << 10, 1 << 13, 1 << 14, 1 << 15
            self.assertEqual([shaders.testing(s, made[0x10]) for s in (less, equal | writes, 7 << 10 | stencil, 0)],
                             ["<", "= writes", "always stencil", "never"])
            self.assertEqual(shaders.testing(equal, made[0x18]), "no depth")
            may = lambda s, i: shaders.may_test_early(s, made[i], known.get(made[i].shader, ("", {}))[1])
            self.assertTrue(may(equal, 0x10) and may(less, 0x11) and may(7 << 10, 0x12))
            self.assertFalse(any(may(equal | s, 0x10) for s in (writes, stencil, counted)))
            self.assertFalse(any(may(equal, i) for i in (0x13, 0x14, 0x15, 0x16, 0x17, 0x18)))
            rows = passes.read_binary(capture(series([row(100, 100, 1, 9, shader=1, depth=252)], 1))).frames[0].rows()
            entries = [(0, equal | 1 << 8, 1, 0x10, 5, 5, 15), (0, equal | writes, 1, 0x10, 1, 1, 3), (0, less, 1, 0x11, 2, 2, 6),
                       (0, equal, 1, 0x12, 1, 1, 3), (0, less, 9, 0x99, 1, 1, 3)]
            frame = passes.Frame(None, rows=rows, psos=entries)
            frame.covered = lambda: [500, 100, 300, 50, 50]
            group, = shaders.consist([frame], known, made)
            self.assertEqual([(round(s[0], 2), s[1], *s[2:5]) for s in group["states"]], [
                (.5, 5, "2x opaque", "=", "discards"), (.3, 2, "srcA,1-srcA + srcA,1-srcA|1,1-srcA + opaque mask 7", "<", "discards"),
                (.1, 1, "2x opaque", "= writes", "discards"), (.05, 1, "1,0 + 1,0|1,1", "=", "discards tested early")])
            out = []
            shaders.fixed(group["states"], 3, out.append)
            self.assertIn("1 more kinds", out[4])
            self.assertEqual(out[5].strip(), "A discard delays the depth test for 80%, and for 50% without blending. Tested early: 5%.")


if __name__ == "__main__":
    unittest.main()
