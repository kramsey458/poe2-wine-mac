"""Independent parser smoke checks constructed from numeric examples only."""
import sys
import tempfile
from pathlib import Path
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parent))
import present
import report
import run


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

    def test_reports(self):
        path = self.path
        expected = "PASS color-copy formats=9 pixels=589824"
        raw = expected + "\nLABGPU 1 execute 1 0 0 0 10 20 0\nLABGPU 2 signal 0 0 0 0 19 22 0\nLABEND 2 2\n"
        path.write_text(raw)
        self.assertEqual(run.evaluate("color-copy", path, report),expected)
        for bad in ("FAIL\n"+raw,raw.replace("2 signal","3 signal"),
                    raw.replace("2 2\n","2 3\n"),raw.replace("19 22","23 22")):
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


if __name__ == "__main__":
    unittest.main()
