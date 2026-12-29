#!/usr/bin/env python3
"""Check the counts of what becomes of pixels against scenes in which every pixel's fate is known.

Runs offscreen on a Mac. It needs no Wine and no game. The converter that adds
the counters to real shaders is tested by check83_wine.py.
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

PIXELS = {"DXMT_LAB_PASSES_PIXELS": "1"}
ON = {**PIXELS, "DXMT_LAB_DEPTH_COUNT": "1"}
EVERY = 101


def words(run, kind):
    return [list(map(int if kind != "IMAGE" else str, line.split()[1:])) for line in run.out.splitlines() if line.startswith(kind + " ")]


def fate(exe, folder):
    runs = []
    for i, settings in enumerate(({}, PIXELS, ON, {"DXMT_LAB_DEPTH_COUNT": "1"})):
        Run.settings = settings
        r = Run(exe, folder, "fate", rule="7,1000000,64,0")
        (folder / r.path.name).rename(folder / f"{i}.bin")
        runs.append(r)
    none, pixels, on, alone = runs
    assert b"depth-count=1" in on.err and not any(b"depth-count" in r.err for r in (none, pixels, alone))
    for r in runs:
        assert words(r, "IMAGE") == words(none, "IMAGE"), "Counting changed an image"
        assert words(r, "QUERY") == words(none, "QUERY"), "Counting changed the game's own query"
    assert all(f.fates() is None for r in (none, pixels, alone) for f in r.frames)
    tested = [f.head.ticket for f in on.frames if f.head.flags & passes.TESTED]
    assert tested == [1, EVERY + 1, 2 * EVERY + 1], tested
    # A tested frame is always kept, although the rule picks only every seventh.
    assert [f.head.ticket for f in on.frames if f.kept] == sorted({*tested, *(f.head.ticket for f in pixels.frames if f.kept)})
    want = defaultdict(list)
    for frame, row, entry, *v in words(on, "FATE"):
        want[frame].append((row, *v))
    checked = 0
    for f in on.frames:
        have = f.fates()
        if f.head.ticket not in (tested[0], tested[2]):  # The one in between changes pipelines too often.
            assert have is None, f.head.ticket
            continue
        psos, covered = f.psos(), f.covered()
        assert len(have) == len(psos) == len(covered) == len(want[f.head.ticket]) and all(f.head.renders == 3 for _ in have)
        for p, c, x, (row, entered, scene, alpha, other, landed, flags) in zip(psos, covered, have, want[f.head.ticket]):
            assert p[0] == row and (x is not None) == bool(flags & 1), (f.head.ticket, row, x)
            if x:
                real = passes.Fate(entered, scene, alpha, other, 0 if flags & 2 else entered - scene - alpha - other - landed, landed, bool(flags & 2))
                assert x == real, (f.head.ticket, row, x, real)
                assert not row or not x.landed
                checked += entered
    # Apart from the times and the kept frames, a recording with fates is the one without them.
    bare = lambda f: ([x._replace(times=()) for x in f.rows()], f.psos(), f.covered() if f.head.ticket not in tested else None)
    other = {f.head.ticket: f for f in pixels.frames if f.kept}
    assert all(bare(f) == bare(other[f.head.ticket]) for f in on.frames if f.head.ticket in other)
    print(f"PASS {checked} pixels of {len(tested) - 1} frames got the right fate. All {len(words(on, 'IMAGE'))} images are the same")


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("source", type=Path, help="src folder of a driver tree with patch 83")
    p.add_argument("--arch", choices=("x86_64", "arm64"), default="x86_64")
    p.add_argument("--sanitize", choices=tuple(check58.SANITIZERS))
    a = p.parse_args()
    with tempfile.TemporaryDirectory(prefix="dxmt-check83-") as t:
        folder = Path(t).resolve()
        fate(check58.build(a.source, folder, a.arch, a.sanitize, "check83.m"), folder)


if __name__ == "__main__":
    main()
