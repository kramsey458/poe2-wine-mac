"""Independent parser smoke checks constructed from numeric examples only."""
import sys
import tempfile
from pathlib import Path
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parent))
import present
import report
import run


class HeapStats(unittest.TestCase):
    def test_heaps(self):
        def rows(n):
            for i in range(48):
                v, d, c = i & 1, i >> 1 & 1, i >> 2 & 1
                yield f"HEAPROW {n} {i//8} {v} {d} {c} {n if d else 256} {1+i//8} 2 3 4 5"
            yield f"HEAPOK {n} 10000000 48 2 256"

        for n in (65536, 1000000):
            text = "\n".join(rows(n))
            sample = run.evaluate_heaps(text, n)
            self.assertEqual(sample["measuredRounds"], 5)
            self.assertEqual(len(sample["groups"]), 8)
            for stats in sample["groups"].values():
                self.assertEqual(stats["total"], dict(roundZeroUs=1.5, medianUs=1.8, maxUs=2.0))
                self.assertEqual(stats["createAndFirst"]["medianUs"], .6)
            for bad in (text + "\n" + text, text.split("\n", 1)[1], text[:-1],
                        text.replace(" 0 0 0 0 256 ", " 0 0 1 0 256 ", 1),
                        text.replace(" 1 2 3 4 5", " 0 0 0 0 0", 1),
                        text.replace(" 2 3 4 ", f" 2 {1 << 63} 4 ", 1),
                        text.replace(" 10000000 ", " 0 ")):
                with self.assertRaises(ValueError):
                    run.evaluate_heaps(bad, n)


class TypedBuffers(unittest.TestCase):
    @staticmethod
    def data():
        rows = []
        for cohort in range(3):
            for phase in range(3):
                for kind in range(3):
                    rows.append(f"LABTYPED 4 {cohort} {phase} {kind} 64 {1 if phase == 0 else 32} "
                                "10000000 512 8 10 11")
                rows.append(f"LABTYPED check {cohort} {phase} 0 0")
        return "\n".join(rows + ["PASS typed threads=4 clear=1 frames=9 bytes=1179648"])

    def test_service(self):
        # 512 ticks at 10 MHz over 64 batches of 32 calls.
        self.assertEqual(run.evaluate_typed(self.data(), 4, 1), [25.0] * 12)

    def test_readbacks(self):
        text = self.data()
        for old, new in [("1179648", "1179644"), ("64 32", "64 1"), ("check 2 1 0 0", "check 2 1 0 1"),
                         ("512 8 10 11", "512 8 10 9"), ("10000000", "0"), ("10000000", "10000001"),
                         ("frames=9", "frames=8"), ("clear=1", "clear=0"), ("4 0 0 2", "4 0 0 0")]:
            with self.subTest(old=old), self.assertRaises(ValueError):
                run.evaluate_typed(text.replace(old, new, 1), 4, 1)
        with self.assertRaises(ValueError):
            run.evaluate_typed(text, 1, 1)


class TextureViews(unittest.TestCase):
    @staticmethod
    def views(eager):
        lines = ["RTVSET qpc_hz=10000000"]
        cases = [(0, 24, 0)]
        for rep in range(1, 4):
            cases += [(rep, 1, 0)]
            for n in [24, 512, 8192]:
                for dense in ([0, 1] if rep % 2 else [1, 0]):
                    cases.append((rep, n, dense))
        for rep, n, dense in cases:
            lines.append(f"RTVSET rep={rep} views={n} dense={dense} used={5 if n > 1 else 1} "
                         "register_us=3.50 cold_us=4.00 sparse_us=4.50 hot8192_us=99.00 "
                         f"catchup_us={5 * dense}.00 release_us=7.00 bytes={836 if n > 1 else 256}")
        if eager is not None:
            lines += ["info:  LABVIEWS bin=0 textures=3 keys=3 made=3 unused=0",
                      "info:  LABVIEWS bin=1 textures=7 keys=175 " +
                      ("made=175 unused=0" if eager else "made=92 unused=83"),
                      "info:  LABVIEWS bin=3 textures=12 keys=52236 " +
                      ("made=52236 unused=0" if eager else "made=26142 unused=26094")]
        return "\n".join([*lines, "PASS views 22 submissions"])

    def test_counts_and_separate_measurement(self):
        for setting in (None, True, False):
            text = self.views(setting)
            values = run.evaluate_views(text, traced=setting is not None, eager=setting)
            self.assertEqual(len(values), 7)
            self.assertEqual(values[8192, 0], [(8, 99, 7)] * 3)
            self.assertEqual(values[512, 1], [(13, 99, 7)] * 3)
        with self.assertRaises(ValueError):
            run.evaluate_views(self.views(True), traced=True)
        with self.assertRaises(ValueError):
            run.evaluate_views(self.views(False))

    def test_drop_or_corruption(self):
        text = self.views(False)
        for old, new in [("unused=83", "unused=82"), ("used=5", "used=2"), ("4.50", "3.00"),
                         ("bytes=836", "bytes=837"), ("catchup_us=0.00", "catchup_us=1.00"),
                         ("rep=3", "rep=2"), ("99.00", "nan"), ("RTVSET qpc", "qpc"),
                         ("submissions", "submissions\nFAIL"), ("bin=3", "bin=1")]:
            with self.subTest(old=old), self.assertRaises(ValueError):
                run.evaluate_views(text.replace(old, new, 1), traced=True)

    def test_thread_counts(self):
        text = "THREADVIEWS qpc_hz=10000000 batch=128 blocks=96\n"
        for rep, n, same in [(0, 24, 1), (1, 24, 1), (1, 24, 0), (1, 512, 1), (1, 512, 0),
                             (2, 24, 0), (2, 24, 1), (2, 512, 0), (2, 512, 1)]:
            size = {(24, 1): 2056, (24, 0): 2380, (512, 1): 43536, (512, 0): 43860}[n, same]
            text += (f"THREADVIEWS rep={rep} workers=4 views={n} same={same} cold_overlap=0 "
                     "cold_max_us=5.00 publish_us=3.00 duplicate_max_us=1.20 clean_p95_us=3.00 "
                     f"mixed_p95_us=5.00 mixed_max_us=6.00 inside=1 inside_p95_us=4.00 bytes={size}\n")
        text += "PASS viewthreads workers=4 cases=9 lists=36"
        self.assertEqual(run.evaluate_viewthreads(text, 4), 0)
        for old, new in [("inside=1", "inside=289"), ("inside=1", "inside=0"), ("2056", "2044"),
                         ("lists=36", "lists=9"), ("mixed_max_us=6.00", "mixed_max_us=4.50")]:
            with self.subTest(old=old), self.assertRaises(ValueError):
                run.evaluate_viewthreads(text.replace(old, new, 1), 4)


class Synthetic(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "generated.txt"

    def test_pair(self):
        rows = []
        for i, bit in enumerate([0,1,1,0]):
            base = i*240
            rows.extend(f"LABTEXTUREWINDOW {base+k} {bit} 4" for k in (120,180,240))
            rows.extend(f"LABPRESENT ticket={base+k} displayed={base+k} time={1+(base+k)/100:.3f}"
                        for k in (60,240))
        markers, policies = present.parse(rows)
        complete, all_rows = present.compare(markers, policies, 0, 1)
        self.assertEqual(complete, all_rows)
        self.assertEqual(sum(n for _,n,_ in complete), 720)
        with self.assertRaises(ValueError): present.parse(rows + [rows[-1]])
        del policies[120]
        with self.assertRaises(ValueError): present.compare(markers, policies, 0, 1)

    def test_binding_pairs(self):
        # Synthetic mode 6. Include a large constant first-position penalty.
        # The two arms receive exactly the same four rounds of warmup.
        rows = ["LABMESH eager", "LABMESH lazy"]
        for r in range(20):
            for p in range(2):
                arm = p ^ ((r ^ (r // 4)) & 1)
                seq = 4*r + p*2 + 1
                start = seq * 1000000
                end = start + (100 - arm*5 + (1-p)*20)*1000
                rows.append(f"LABGPU {seq} execute 1 0 1 0 {start} {end} 0")
                rows.append(f"LABGPU {seq+1} signal 0 0 0 0 {end} {end} 0")
        rows.append("LABEND 80 80")
        for r in range(4, 20):
            for arm in range(2):
                p = arm ^ ((r ^ (r // 4)) & 1)
                rows.append(f"LABBIND 6 {r-4} {arm} 1 {50 - arm*3 + (1-p)*30} 20 {11 + arm}")
        rows.append("PASS bindings arm=2 frames=40 draws=1036 bytes=1310720")
        raw = "\n".join(rows)
        self.path.write_text(raw)
        result = run.evaluate_bindings("bindings-gs", self.path, report)
        self.assertEqual(result["geometry"][2], (3, 2, 5))
        with self.assertRaises(ValueError):
            run.evaluate_bindings("offsets-gs", self.path, report)
        self.path.write_text(raw.replace("LABMESH eager", "LABOFFSETS full")
                            .replace("LABMESH lazy", "LABOFFSETS offset"))
        self.assertEqual(run.evaluate_bindings("offsets-gs", self.path, report), result)
        with self.assertRaises(ValueError):
            run.evaluate_bindings("bindings-gs", self.path, report)
        for before, after in (("LABMESH lazy", "LABMESH eager"), ("LABEND 80 80", ""),
                              ("LABBIND 6 1 0", "LABBIND 6 1 1"), ("bytes=1310720", "bytes=1"),
                              ("LABGPU 3 execute 1", "LABGPU 3 execute 2")):
            self.assertIn(before, raw)
            self.path.write_text(raw.replace(before, after))
            with self.assertRaises(ValueError):
                run.evaluate_bindings("bindings-gs", self.path, report)

    def test_concurrent_readers(self):
        raw = ("READERS BEGIN workers=4 waves=64 hz=10000000\n"
               "READERS SAMPLE overlap=61 span_us=45.12 mean_skew_us=0.15 call50_us=0.40 "
               "call95_us=0.80 wave50_us=0.60 wave95_us=1.10\n"
               "READERS PASS warm=256 parallel=256 pixels=16384\n")
        log = ("info:  LABSTAGES reuse 512 252 252 504 0 8 0 0 998 0\n"
               "info:  LABSTAGES reuse 1024 508 508 1016 0 8 0 0 998 0\n") + raw
        self.assertIn("overlap=61", run.evaluate_readers(raw, "off"))
        self.assertIn("pixels=16384", run.evaluate_readers(log, "reuse"))
        for bad in (raw, log + raw, log.replace("overlap=61", "overlap=0"),
                    log.replace("16384", "16383"), log.replace("1016", "1015"),
                    log.replace("512 ", "511 "), log.replace("998 0", "998 1")):
            with self.assertRaises(ValueError):
                run.evaluate_readers(bad, "reuse")
        with self.assertRaises(ValueError):
            run.evaluate_readers(log, "off")

    def test_cold_pipelines(self):
        def probe(workers, invalid):
            key = f"workers={workers} invalid={invalid}"
            lines = [f"COLD BEGIN {key} cache=off calls=64 hz=1000000"]
            for i in range(64 + invalid*workers):
                wave, lane = divmod(i, workers)
                error = wave < invalid
                index = 64 + lane if error else i - workers*invalid
                # Every good call lasts 10 us. Deliberate failures take longer.
                lines.append(f"COLD CALL wave={wave} lane={lane} i={index} begin=1 "
                             f"end={111 if error else 11} hr={'80070057' if error else '00000000'}")
            waves = 56 // workers
            lines.append(f"COLD SAMPLE workers={workers} n=56 waves={waves} overlap={waves} "
                         f"first8_us={80//workers}.00 span_us={waves*10}.00 outer_us={waves*11}.00 "
                         "mean_skew_us=0.00 p50_us=10.00 p95_us=10.00 max_us=10.00")
            lines.append(f"RESULT: PASS: cold {key} psos=64 pixels=4096")
            return "\n".join(lines) + "\n"

        for workers, invalid in ((1, 0), (4, 0), (8, 0), (8, 1)):
            raw = probe(workers, invalid)
            self.assertIn("p95_us=10.00", run.evaluate_cold(raw, "off", workers, invalid))
            for bad in (raw.replace("p95_us=10.00", "p95_us=9.99"), raw.replace("4096", "4095"),
                        raw.replace("hz=1000000", "hz=10000000"),
                        raw.replace("i=0 ", "i=1 "), raw.replace("00000000", "80070057", 1)):
                with self.assertRaises(ValueError):
                    run.evaluate_cold(bad, "off", workers, invalid)
        serial = probe(1, 0)
        marks = "".join(f"LABPAIR parallel {n}\n" for n in (1, 32, 64))
        self.assertIn("n=56", run.evaluate_cold(marks + serial, "off", 1, 0, True))
        with self.assertRaises(ValueError):
            run.evaluate_cold(serial, "off", 1, 0, True)
        with self.assertRaises(ValueError):
            run.evaluate_cold(probe(8, 1).replace("80070057", "00000000", 1), "off", 8, 1)

    def test_shader_counters(self):
        parts = []
        for order in ("create", "evict", "resident"):
            parts.append(f"PIPELINES BEGIN model=dxil order={order} hz=10000000 calls=256")
            groups = (dict(first=1, fresh=3, cross=12, state=112, repeat=128) if order == "create" else
                      dict(first=1, fresh=127, older=64, recent=64))
            for group, n in groups.items():
                parts.append(f"PIPELINES GROUP order={order} group={group} n={n} total_us=820.46 "
                             "p50_us=6.52 p95_us=8.50 max_us=9.92")
        result = "RESULT: PASS: pipelines model=dxil order=all psos=768 pixels=49152"
        text = "\n".join(parts + [result]) + "\n"
        self.assertEqual(run.evaluate_pipelines(text, "off"), result)
        raw = text + "info:  LABSTAGES reuse 1536 316 316 632 0 904 776 0 562012 0\n"
        self.assertIn("hits=632", run.evaluate_pipelines(raw, "reuse"))
        verify = raw.replace("reuse", "verify").replace("632 0 904", "0 632 904")
        self.assertIn("hits=632", run.evaluate_pipelines(verify, "verify"))
        def markers(count):
            return "".join(f"LABPAIR parallel {i}\n" for i in (1, *range(32, count+1, 32)))
        parallel = markers(768)
        self.assertEqual(run.evaluate_pipelines(parallel + text, "off", True), result)
        self.assertIn("hits=632", run.evaluate_pipelines(parallel + verify, "verify", True))
        self.assertIn("hits=632", run.evaluate_pipelines(markers(452) + raw, "reuse", True))
        for prefix in ("", parallel, markers(420), markers(452) * 2,
                       markers(452).replace("parallel 32\n", "serial 32\n")):
            with self.assertRaises(ValueError):
                run.evaluate_pipelines(prefix + raw, "reuse", True)
        with self.assertRaises(ValueError):
            run.evaluate_pipelines(parallel + text, "off")
        with self.assertRaises(ValueError):
            run.evaluate_pipelines(raw, "off")
        for bad in (text, verify, raw + result + "\n", raw.replace("group=recent", "group=older"),
                    raw.replace("316 316 632", "0 0 0"), raw.replace("1536", "1535"),
                    raw.replace("562012", "8388609"), raw.replace(" 776 ", " 0 "),
                    raw.replace("562012 0", "562012 1"), raw.replace("49152", "49151"),
                    raw + raw[raw.rfind("info:"):], raw.replace("632 0 904", "0 632 904")):
            with self.assertRaises(ValueError):
                run.evaluate_pipelines(bad, "reuse")

    def test_reports(self):
        path = self.path
        copied = "PASS color-copy formats=9 pixels=589824"
        expected = copied + " casts=3 cast_pixels=196608"
        first = "\nLABGPU 1 execute 1 0 0 0 10 20 0\nLABGPU 2 signal 0 0 0 0 19 22 0\n"
        raw = (expected + first + "LABGPU 3 execute 1 0 0 0 26 40 0\n"
               "LABGPU 4 signal 0 0 0 0 39 42 0\nLABEND 4 4\n")
        path.write_text(raw)
        self.assertEqual(run.evaluate("color-copy", path, report),expected)
        for bad in ("FAIL\n"+raw, raw.replace("2 signal","3 signal"),
                    raw.replace("4 4\n","4 5\n"), raw.replace("19 22","23 22"),
                    expected+first+"LABEND 2 2\n", raw.replace(expected,copied),
                    raw.replace("196608","196607")):
            path.write_text(bad)
            with self.assertRaises(ValueError): run.evaluate("color-copy", path, report)

    def test_group_coverage(self):
        path = self.path
        expected = "PASS groups draws=48 pixels=1925616 lanes=7702464 guards=475392"
        raw = expected + "\nLABREAD 7 1 5\nLABGPU 1 execute 0 1 0 0 10 20 0\nLABGPU 2 signal 0 0 0 0 21 22 0\nLABEND 2 2\n"
        path.write_text(raw)
        self.assertEqual(run.evaluate("groups",path,report),expected)
        path.write_text(raw.replace("7 1 5","7 0 5"))
        with self.assertRaises(ValueError): run.evaluate("groups",path,report)

    def test_record_coverage(self):
        path = self.path
        expected = "PASS records draws=48 pixels=1925616 lanes=7702464 guards=475392"
        raw = (expected + "\nLABREAD 0 2 3\nLABRECORD 27\n"
               "LABGPU 1 execute 0 1 0 0 10 20 0\nLABGPU 2 signal 0 0 0 0 21 22 0\nLABEND 2 2\n")
        path.write_text(raw)
        self.assertEqual(run.evaluate("records",path,report),expected)
        for bad in (raw.replace("LABRECORD 27\n",""), raw.replace("PASS records","PASS groups")):
            path.write_text(bad)
            with self.assertRaises(ValueError): run.evaluate("records",path,report)

    def test_near_coverage(self):
        path = self.path
        expected = "PASS near draws=96 pixels=3851232 lanes=15404928 guards=950784"
        raw = expected + "\nLABNEAR 27 2\n"
        for case in run.NEAR_CASES:
            path.write_text(raw)
            self.assertEqual(run.evaluate(case,path,report),expected)
            for bad in (raw.replace("LABNEAR 27 2\n",""), raw.replace("27 2","27 0"), raw + "LABNEAR 27 2\n",
                        raw + "LABRECORD 27\n", raw.replace("guards=950784","guards=950783")):
                path.write_text(bad)
                with self.assertRaises(ValueError): run.evaluate(case,path,report)

    def test_stray_coverage(self):
        path = self.path
        expected = "PASS stray stages=11 writers=234 readers=22 overruns=2 besides=72 counts=8"
        refusal = "err:   D3D12Buffer: no 32-bit reach across 17179869184 bytes\n"
        counts = "LABCONVERT shaders ps 5.0=4 6.0=1 6.2=4 vs 5.0=6 6.2=7 gs 5.0=4 6.2=4 cs 5.0=1 6.2=2 raw loads=25\n"
        raw = "LABNEAR 5 1\n" + refusal + expected + "\n" + counts
        path.write_text(raw)
        self.assertEqual(run.evaluate("stray",path,report),expected)
        for bad in (raw.replace("LABNEAR 5 1\n",""), raw.replace(counts,""), raw.replace("loads=25","loads=0"),
                    raw.replace("gs 5.0=4 6.2=4","gs 5.0=4"), raw.replace(refusal,""), raw.replace("writers=234","writers=233"),
                    raw + expected + "\n"):
            path.write_text(bad)
            with self.assertRaises(ValueError): run.evaluate("stray",path,report)


if __name__ == "__main__":
    unittest.main()
