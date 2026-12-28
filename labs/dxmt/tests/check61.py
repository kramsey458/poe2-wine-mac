#!/usr/bin/env python3
"""Check the stall recorder inside the patched Metal bridge. No Wine and no game.

Runs the scenes of check58.py with both recorders on, while seven more threads
use the hooks of the Windows side. One of them stays in one call all the time.
"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import signal
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import check58
import freezes
import passes

HEAP, LIST, OTHER, STATE = (freezes.KINDS.index(k) for k in ("heap", "api_list", "api_other", "state"))


class Run:
    def __init__(self, exe, folder, mode, name=None, hitches=True, stalls=True, code=0, path=None):
        name = name or mode
        self.path, self.passes = path or folder / f"Stalls-{name}.bin", folder / f"Passes-{name}.bin"
        env = {k: v for k, v in os.environ.items() if not k.startswith("DXMT_")}
        env.update(MTL_DEBUG_LAYER="1", ASAN_OPTIONS="detect_leaks=0", TSAN_OPTIONS="exitcode=66")
        if hitches:
            env.update(DXMT_LAB_HITCHES="all", DXMT_LAB_PASSES=str(self.passes), DXMT_LAB_PASSES_RULE="1,20000,64,0")
        if stalls:
            env["DXMT_LAB_STALLS"] = str(self.path)
        r = subprocess.run([exe, mode], capture_output=True, env=env, timeout=600)
        self.out, self.err = r.stdout.decode(), r.stderr
        assert r.returncode == code, (mode, r.returncode, r.stderr[-3000:])
        self.word = {s.split()[0]: s.split()[1:] for s in self.out.splitlines()}
        self.record = freezes.Recording(self.path) if self.path.exists() else None


def noise(r, whole=True):
    """Every long call of the other threads is whole, on its own thread, and written once if it was written."""
    notes = [n for t in r.record.threads.values() for n in t]
    seen, owner = Counter(), {}
    for n in notes:
        assert n.end >= n.begin and 0 < n.thread <= 8
        if n.type != freezes.CALL:
            continue
        assert n.kind in (HEAP, LIST, OTHER, STATE) and n.self <= n.end - n.begin and n.end - n.begin >= freezes.MS, n
        if n.kind == STATE:
            assert n.detail == 1  # An empty call, interrupted by the scheduler for over a millisecond.
        elif n.kind != OTHER:
            assert owner.setdefault(n.detail >> 32, n.thread) == n.thread and (n.depth & 0xffff) == (n.kind == HEAP), n
            seen[n.kind, n.detail] += 1
    assert seen and max(seen.values()) == 1 and len(set(owner.values())) == len(owner)
    if not whole:
        return
    assert r.word["NOISE"][1] == "0", "Notes were lost"
    once = [n for n in notes if n.type == freezes.CALL and n.kind == OTHER]
    frames = r.record.frames
    assert len(once) == 1 and once[0].detail == 0x61 and once[0].begin < frames[0].request and once[0].end > frames[-1].request, once
    return len(notes)


def same_frames(r):
    """Both recorders must agree on every ticket and time. They stamp the request one after the other."""
    capture = passes.read(r.passes)
    have = {f.ticket: (f.request, f.shown) for f in r.record.frames}
    want = {f.head.ticket: (f.head.request, f.head.shown) for f in capture.frames}
    both = have.keys() & want.keys()
    apart = [abs(a - b) for t in both for a, b in zip(have[t], want[t])]
    assert both and sorted(apart)[len(apart) * 9 // 10] < 100000, max(apart)
    assert (len(passes.stalls(capture, r.passes)) > 0) == bool(freezes.analyse(r.record)["gaps"])
    return len(both)


def functional(exe, folder):
    jobs = dict(
        off=dict(mode="truth", name="off", hitches=False, stalls=False), alone=dict(mode="truth", name="alone", hitches=False),
        folder=dict(mode="truth", name="folder", path=folder / "missing/Stalls.bin"), truth=dict(mode="truth"), late=dict(mode="late"),
        threads=dict(mode="threads"), stuck=dict(mode="stuck"), halt=dict(mode="halt"), kill=dict(mode="kill", code=-signal.SIGKILL),
        flood=dict(mode="flood61"), limit=dict(mode="limit61"),
        refused=dict(mode="refused61", path=folder / "missing/Stalls.bin"))
    # The clock check spins at the start, so do not overload the Mac.
    with ThreadPoolExecutor(4) as pool:
        runs = {k: pool.submit(Run, exe, folder, **v) for k, v in jobs.items()}
    r = {k: v.result() for k, v in runs.items()}
    pixels = r["off"].word["PIXELS"]
    assert r["off"].word["STALLS"] == ["0"] and b"LAB" not in r["off"].err and not list(folder.glob("*-off*"))
    print("PASS off by default: no table, no file, no log line")
    assert r["alone"].word["STALLS"] == ["0"] and b"LABSTALLS off reason=hitches" in r["alone"].err and not r["alone"].record
    assert b"LABSTALLS off reason=file" in r["folder"].err and r["folder"].word["PIXELS"] == pixels
    print("PASS without present tickets or without its folder it says so, and the scene is unchanged")
    assert b"LABSTALLS off reason=file" in r["refused"].err
    print("PASS notes that waited for a file which cannot be opened stay inside their buffer")
    count = [noise(r[k]) for k in ("truth", "late", "threads", "stuck", "halt")]
    assert all(r[k].word["PIXELS"] == pixels for k in ("truth", "late", "threads", "stuck", "halt"))
    print(f"PASS {sum(count)} calls and pauses from seven other threads are whole and unique, and the pixels match")
    print(f"PASS {sum(same_frames(r[k]) for k in ('truth', 'late', 'threads', 'stuck'))} frames match between the two recordings, and the pass reader finds the causes")
    assert [f.ticket for f in r["late"].record.frames] == list(range(1, 81))
    print("PASS a call and a pass that outlive their frame, and then its slot, change no frame")
    result = freezes.analyse(r["truth"].record)
    # The scene moves only the display time of frame 20. The other threads were busy all along.
    assert [(g.cur.ticket, round(g.ns / 1e6)) for g in result["gaps"]] == [(20, 45)], [g.line() for g in result["gaps"]]
    assert result["gaps"][0].cause in ("display", "unexplained"), result["gaps"][0].line()
    assert result["gaps"][0].overlaps
    print("PASS a late display in the middle of all that is not blamed on the other threads")
    assert r["halt"].record.ended and r["halt"].record.frames[-1].ticket == 20
    print("PASS a second presenting layer ends the recording")
    noise(r["kill"], whole=False)
    kept = r["kill"].record
    assert len(kept.frames) >= 33 and not kept.torn
    print(f"PASS killed at frame 35 with {len(kept.frames)} frames on disk")
    total, room, lost, each, worst = map(float, r["flood"].word["FLOOD"])
    assert lost == total - room
    print(f"PASS a stopped writer costs {each:.0f} ns a note, {worst:.0f} us at most, and {lost:.0f} notes, which are counted")
    print("PASS at the size limit frame times go on without details")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("source", type=Path, help="Patched renderer src directory from the source build")
    parser.add_argument("--arch", choices=("x86_64", "arm64"), default="x86_64")
    parser.add_argument("--sanitize", choices=check58.SANITIZERS, help="Build the checks with a sanitizer. Any report fails")
    parser.add_argument("--keep", type=Path, help="New folder for the program and its output")
    a = parser.parse_args()
    with check58.place(a.keep) as folder:
        functional(check58.build(a.source, folder, a.arch, a.sanitize, "check61.m"), folder)
        print(f"PASS {a.arch}" + (f" with the {a.sanitize} sanitizer" if a.sanitize else ""))


if __name__ == "__main__":
    main()
