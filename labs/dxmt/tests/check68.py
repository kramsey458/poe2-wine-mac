#!/usr/bin/env python3
"""Check the pixel counts of the pass recorder against scenes with known areas.

Runs offscreen on a Mac. It needs no Wine and no game.
"""
import argparse
from collections import defaultdict
from pathlib import Path
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check58
from check58 import Run, passes

ON = {"DXMT_LAB_PASSES_PIXELS": "1"}


def cover(exe, folder):
    Run.settings = {}
    without = Run(exe, folder, "cover")
    assert all(f.covered() is None for f in without.frames) and b"pixels=1" not in without.err
    (folder / without.path.name).rename(folder / "without.bin")
    Run.settings = ON
    r = Run(exe, folder, "cover")
    assert b"pixels=1" in r.err and r.pixels == without.pixels, "Counting changed the image"
    assert all(f.kept for x in (without, r) for f in x.frames), "A frame lost its details"
    want, queries = defaultdict(list), {}
    for line in r.out.splitlines():
        kind, *v = line.split()
        if kind == "COVER":
            want[int(v[0]), int(v[1])].append(int(v[3]))
        if kind == "QUERY":
            queries[int(v[0])] = int(v[1])
    assert set(queries.values()) == {1200 + 25}, queries  # The game's own counter
    checked, uncounted = 0, []
    for f in r.frames:
        n, counts = f.head.ticket, f.covered()
        if counts is None:
            uncounted.append(n)
            continue
        have = defaultdict(list)
        for p, c in zip(f.psos(), counts):
            have[p[0]].append(c)
        assert len(counts) == len(f.psos()) and len(have) == f.head.rows
        for row, values in have.items():
            assert values == want[n, row], (n, row, values, want[n, row])
            checked += len(values)
        # Passes and draws read the same with and without counts.
        other = next(x for x in without.frames if x.head.ticket == n)
        bare = lambda f: [(x._replace(times=(), flags=0), x.flags) for x in f.rows()]
        assert bare(other) == bare(f) and other.psos() == f.psos()
    assert sorted(r.heads) == list(range(1, 25)) and uncounted == [12], uncounted
    print(f"PASS {checked} counts of {len(r.frames) - 1} frames are exact. A frame with too many changes has none")


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("source", type=Path, help="src folder of a driver tree with patches 58 and 68")
    p.add_argument("--arch", choices=("x86_64", "arm64"), default="x86_64")
    p.add_argument("--sanitize", choices=tuple(check58.SANITIZERS))
    a = p.parse_args()
    with tempfile.TemporaryDirectory(prefix="dxmt-check68-") as t:
        folder = Path(t).resolve()
        exe = check58.build(a.source, folder, a.arch, a.sanitize, "check68.m")
        cover(exe, folder)
        for path in folder.glob("*.bin"):
            path.unlink()
        # Every case of the recorder again, now with counts.
        Run.settings = ON
        check58.functional(exe, folder)


if __name__ == "__main__":
    main()
