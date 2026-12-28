#!/usr/bin/env python3
"""Check the readers of patch 66's memory account and of DXMT's share in a pause. No GPU, game or Wine."""
import io
from pathlib import Path
import re
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import freezes
import fresh
import holds
from StallCheck import MAIN, MS, Session, WORKER

MIB = 1 << 20


def sample(at, footprint=6000, graphics=3000, squeezed=0, bridge=200, faults=0, back=0, metal=3500):
    return (f"S {at:.3f} footprint={footprint:.1f} graphics={graphics:.1f} graphics_compressed={squeezed:.1f} internal=5000.0 compressed=900.0 "
            f"metal={metal:.1f} bridge={bridge:.1f}/800.0 faults={faults} pageins=5 decompressions={back} wired=8000 free=110 budgets=7\n")


KINDS = ("K heap=10/1000.0/1000.0/700.0 buffer_upload=5/300.0/300.0 buffer_upload_released=25.0 texture=20/500.0/480.0 "
         "in_heap_texture=90/650.0/600.0 list_commands=39/12.0/156.0 list_arguments=39/8.0/156.0 descriptors_hidden=2/40.0/20.0 evictions=12\n"
         "L in_heap_texture count=60 each=5.500 asked=300.0 size=2048x2048 layers=1 mips=12 format=98 oldest=40 released=0\n")


class HoldCheck(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.top = Path(folder.name)

    def holds(self, text):
        path = self.top / "Holds-1.txt"
        path.write_text(text)
        return holds.Holds(path)

    def told(self, h):
        out = io.StringIO()
        holds.report(h, out)
        return out.getvalue()

    def test_the_names_match_the_patch(self):
        patch = (HERE / "patches/66-memory-account.patch").read_text()
        names = re.search(r"kAccountNames\[\] = \{(.*?)\};", patch, re.S)[1]
        self.assertEqual(re.findall(r'"(\w+)"', names), [*("heap heap_upload heap_readback buffer buffer_upload buffer_readback texture target "
                         "in_heap_buffer in_heap_texture in_heap_target descriptors descriptors_hidden list_commands list_arguments queries").split()])
        self.assertEqual(set(re.findall(r'"(\w+)"', names)), set(holds.NAMES))
        for field in holds.Sample._fields[1:]:
            self.assertIn(field + "=%", patch)

    def test_every_owner_at_the_highest_footprint(self):
        text = self.told(self.holds(sample(1) + "K\n" + sample(2, 8000, 3900, 100, 300) + KINDS + sample(3, 7000)))
        for line in ("Highest footprint 8000 MiB, 1 s after the start.", "With a list of objects, 1 s after the start: 8000 MiB. macOS had compressed 900 MiB", "4000 MiB  Metal, for DXMT (100 compressed)",
                     "300 MiB  the macOS side", "3700 MiB  the game, Wine and Rosetta", "300 without a resource in it",
                     "650 MiB      90 textures inside heaps, 50 of it padding", "5 upload buffers, 25 no longer wanted by the game",
                     "20 textures, 20 of it padding", "39 recorded commands, the most used of 156 reserved",
                     "1692 MiB  allocated by Metal beyond these",  # 3500 less 1000, 300, 500 and 8. The rest is not Metal's.
                     "asked 7 times for its video memory budget, and offered 12 objects for eviction",
                     "330 MiB  60 x 5.50 textures inside heaps 2048x2048 layers 1 mips 12 format 98, oldest 40 s"):
            self.assertIn(line, text)

    def test_a_cut_line_and_a_wrong_file(self):
        self.assertEqual(len(self.holds(sample(1) + sample(2)[:60]).samples), 1)
        self.assertIn("Highest", self.told(self.holds(sample(1))))
        with self.assertRaisesRegex(ValueError, "not a memory account"):
            self.holds("LABSTALL")

    def test_who_grew_in_a_pause(self):
        s = Session(late={30: 600})
        r = freezes.Recording(s.write(self.top / "Stalls-1.bin"))
        a, b = s.at[29] / 1e9, s.at[30] / 1e9
        h = self.holds(sample(a - .05) + sample(a + .3, 6100, 3040, 10, 200, 90000) + sample(b + .02, 6400, 3080, 20, 210, 128000, 6400))
        out = io.StringIO()
        holds.pauses(h, r, 100, out)
        self.assertRegex(out.getvalue(), r"610 ms .*: all   \+400, Metal   \+100, bridge   \+10, game, Wine and Rosetta   \+290 \| new pages    500, "
                                         r"brought back from compression   100 \| measured over 680 ms")
        out = io.StringIO()
        holds.pauses(self.holds(sample(a + .01) + sample(b + 1)), r, 100, out)  # Nothing before it, so nothing to say.
        self.assertEqual(out.getvalue().count("\n"), 2)

    def test_the_share_of_dxmt_in_a_pause(self):
        s = Session(late={30: 600})
        begin = s.at[29] + 10 * MS
        s.call("api_heap", begin, 5, WORKER, detail=64 * MIB)
        s.call("api_resource", begin + 10 * MS, 5, MAIN, detail=32 * MIB | 1 << 63)
        s.call("api_resource", s.at[20] + MS, 2, MAIN, detail=48 * MIB | 1 << 63)  # Made earlier. The CPU may write it only now.
        s.call("api_resource", s.at[40] + MS, 2, MAIN, detail=99 * MIB)
        s.short(begin, 100, 50, 1, "residency", WORKER)
        s.faults[30] = 25600
        r = freezes.Recording(s.write(self.top / "Stalls-1.bin"))
        one, = fresh.shares(r, 100)
        self.assertEqual((one.plain, one.mapped, one.pieces, one.waiting, one.faults, one.calls["residency"]), (64, 32, 2, 48, 25600, 50))
        self.assertEqual(one.threads, [MAIN, WORKER])
        self.assertAlmostEqual(one.limit, (1 + 2 * fresh.UNSEEN) / fresh.CHEAPEST)  # One thread shows its time, both can hide a little.
        self.assertIn("DXMT   96 MiB in 2 known pieces (32 mapped)", fresh.line(r, one))
        self.assertEqual(fresh.shares(r, 700), [])


if __name__ == "__main__":
    unittest.main()
