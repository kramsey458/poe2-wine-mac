#!/usr/bin/env python3
"""Check the pause looks of patch 65 inside the patched Metal bridge, without Wine, game or window.

check65.m makes one kind of pause at a time between invented presents, on the
presenting thread or on another one that it waits for. This compares what
pauses.py names with what was done.

names  every cause twice in each launch, in a shuffled and mirrored order, with a table
clean  off by default, and the address, undefined behaviour and thread sanitizers
cost   ordinary presents, and the work done in a pause, with and without the looks
"""
import argparse
from collections import Counter, defaultdict
import os
from pathlib import Path
import statistics
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import check58
from check65_wine import mirrored, named, unread
import freezes
import pauses

WANT = dict(compute="compute", oldcode="compute", newcode="translate", fresh="touch_own", metal="touch_metal", mapped="file", read="read", system="kernel",
            sleep="wait nobody")
WANT.update({"by-" + k: "wait " + v if k != "sleep" else v for k, v in WANT.items() if k not in ("oldcode", "read")})
WANT["views"] = "file"
CODE = {"oldcode", "newcode", "by-newcode"}  # x86 code that Rosetta translates
MS = 1000000
MORE = {"read": {"read", "kernel"}, "views": {"file", "kernel"}, "system": {"kernel", "compute"}}  # a fast disk copies as long as it reads. A system call is half entry and exit


def run(exe, folder, name, args, stalls=True, looks=True, code=0):
    path = folder / (name + ".bin")
    env = {k: v for k, v in os.environ.items() if not k.startswith("DXMT_")}
    env.update(ASAN_OPTIONS="detect_leaks=0", TSAN_OPTIONS="exitcode=66", DXMT_LAB_HITCHES="all")
    if stalls:
        env["DXMT_LAB_STALLS"] = str(path)
    if looks:
        env["DXMT_LAB_PAUSES"] = looks if isinstance(looks, str) else "1"
    r = subprocess.run([exe, *map(str, args)], capture_output=True, text=True, env=env, timeout=170)
    assert r.returncode == code, (name, r.returncode, r.stderr[-3000:])
    return path, r.stdout.split("\n"), r.stderr


def causes(exe, folder, name, order, ms, looks=True):
    data = folder / (name + ".map")
    unread(data)
    try:
        return run(exe, folder, name, [data, ms, *order], looks=looks)
    finally:
        data.unlink()


def names(exe, folder, arch, launches, seed, ms):
    table, seen, share, good, lost, crowd, off, views, slow = defaultdict(Counter), defaultdict(list), defaultdict(list), 0, 0, [], [], [], []
    for i in range(launches):
        path, out, err = causes(exe, folder, f"names-{arch}-{i}", mirrored([k for k in WANT if arch == "x86_64" or k not in CODE] + ["crowd"] * 2 + ["by-slow"], seed + i), ms)
        assert "LABPAUSES on" in err
        recording = freezes.Recording(path)
        looks, late = pauses.Looks(recording), {c.ticket: (p, c) for p, c in pauses.steps(recording, 20)}
        lost += max(f.notes_lost for f in recording.frames)
        for s in out:
            if not s.startswith("CAUSE "):
                continue
            _, ticket, cause, _, _, away = s.split()
            p, c = late[int(ticket)]
            found = pauses.Pause(looks, c.thread, p.request, c.request, c.ticket)
            if cause == "crowd":
                crowd.append((float(away), found.ns["ready"] / 1e6))
                continue
            if cause == "by-slow":  # macOS gives a background thread little time, and none on the fastest cores.
                slow += [c for (frame, _), c in looks.cores.items() if frame == int(ticket) and c.qos == "background"]
                assert slow and slow[-1].fast.ms < 1 < slow[-1].slow.ms and slow[-1].priority == 4, slow
                continue
            name = named(found)
            table[cause][name] += 1
            good += name == WANT[cause] or name in MORE.get(cause, ())
            whole = sum(found.ns.values()) - found.ns["unseen"]
            if cause == "compute":  # Two ways to ask macOS for the same time.
                off.append((found.cores.fast.ms + found.cores.slow.ms) * MS / found.ns["compute"] - 1)
            if cause == "views":
                f = next(f for f in found.files if f.name.endswith(".map"))
                views.append((f.views, f.fresh, f.present, f.gained))
                assert abs(f.fresh - f.views / 64) < .1 and f.present > .95 * f.fresh, f
            seen[cause].append(whole / (found.end - found.begin))
            want = WANT[cause].split()
            part = found.ns if want[0] != "wait" or want[-1] == "nobody" else found.beside[0][2] if found.beside else Counter()
            share[cause].append((found.ns["wait"] if want[-1] == "nobody" else sum(part[k] for k in MORE.get(cause, {want[-1]}))) / whole)
    total = sum(sum(v.values()) for v in table.values())
    print(f"{arch}: {'caused':12} {'wanted':17} {'named':36} {'seen':>5} {'share of what was seen':>23}")
    for k, v in table.items():
        print(f"{arch}: {k:12} {WANT[k]:17} {', '.join(f'{a} {n}' for a, n in v.most_common()):36} {statistics.fmean(seen[k]):5.0%} "
              f"{statistics.fmean(share[k]):10.0%} [{min(share[k]):.0%}, {max(share[k]):.0%}]")
    print(f"fixture {arch}: {good} of {total} pauses of {ms} ms named right in {launches} launches, {lost} notes lost")
    print(f"fixture {arch}: time by kind of core against the time in code, {len(off)} pauses: " + ", ".join(f"{x:+.1%}" for x in off))
    print(f"fixture {arch}: a background thread on the fastest cores and on others, ms: " + ", ".join(f"{c.fast.ms:.0f}/{c.slow.ms:.0f}" for c in slow))
    print(f"fixture {arch}: new views, their MiB, of that in memory, gained by the file: " + "; ".join(f"{v} {a:.1f} {b:.1f} {c:.1f}" for v, a, b, c in views))
    print(f"fixture {arch}: with 30 busy threads the presenting one was off its processor for {sum(a for a, _ in crowd):.0f} ms by its own clock, "
          f"and for {sum(b for _, b in crowd):.0f} ms by the looks, in {len(crowd)} pauses: " + ", ".join(f"{a:.0f}/{b:.0f}" for a, b in crowd))
    return good == total and abs(sum(a - b for a, b in crowd)) <= .25 * sum(a for a, _ in crowd) + 5 * len(crowd)


def clean(source, folder):
    """The recorder is off without its option, and no sanitizer has anything to say."""
    for kind in (None, "address", "thread"):
        d = folder / f"clean-{kind}"
        d.mkdir()
        exe = check58.build(source, d, "x86_64" if kind != "thread" else "arm64", kind, "check65.m")
        order = ["compute", "fresh", "metal", "mapped", "sleep", "crowd", "by-fresh", "by-mapped", "crowd", "by-compute"]
        if not kind:
            for looks in (False, "0", "2"):
                path, _, err = causes(exe, d, f"off-{looks}", order[:3], 40, looks)
                recording = freezes.Recording(path)
                assert "LABPAUSES" not in err and not recording.looks and len(recording.frames) > 80
            _, out, err = run(exe, d, "alone", ["x", 1], stalls=False)
            assert out[0] == "OFF" and "LABPAUSES" not in err  # It needs the stall recorder.
            print("PASS off by default, with any value but 1, and without DXMT_LAB_STALLS")
        else:
            path, _, err = causes(exe, d, "all", order, 60)
            recording = freezes.Recording(path)
            assert "LABPAUSES on" in err and len(pauses.pauses(recording, pauses.Looks(recording))) >= len(order) - 1
            print(f"PASS {kind} sanitizer, {len(recording.looks)} looks")


def cost(exe, folder, arch, cycles):
    """Pairs of runs in the order without, with, with, without."""
    result, work = defaultdict(list), defaultdict(lambda: defaultdict(list))
    order = [k for k in ("compute", "fresh", "metal", "mapped", "system", "oldcode", "newcode") if arch == "x86_64" or k not in CODE] * 2
    for c in range(cycles):
        for i, looks in enumerate((False, True, True, False)):
            _, out, _ = run(exe, folder, f"cost-{arch}-{c}{i}", ["cost", 1200], looks=looks)
            result[looks].append(tuple(map(float, next(s for s in out if s.startswith("COST ")).split()[1:])))
            _, out, _ = causes(exe, folder, f"work-{arch}-{c}{i}", order, 70, looks)
            for s in out:
                if s.startswith("CAUSE "):
                    work[s.split()[2]][looks].append(float(s.split()[4]))
    for i, what in enumerate(("ns for one present on its thread", "% of one core beside it")):
        a, b = ([x[i] for x in result[k]] for k in (False, True))
        gain = [y - x for x, y in zip(a, b)]
        print(f"fixture {arch}: on-time presents every 4 ms, {what}: without {statistics.fmean(a):.2f}, with looks {statistics.fmean(b):.2f}, "
              f"difference {statistics.fmean(gain):+.2f} [{min(gain):+.2f}, {max(gain):+.2f}], {len(gain)} pairs of 1200 presents")
    for k, v in work.items():
        a, b = statistics.median(v[False]), statistics.median(v[True])
        print(f"fixture {arch}: work done per ms in a pause of 70 ms, {k:8}: with looks {b / a - 1:+.1%}, medians of {len(v[True])} pauses each")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("names", "clean", "cost"))
    parser.add_argument("source", type=Path, help="src folder of a tree with the patches")
    parser.add_argument("folder", type=Path, help="a new folder")
    parser.add_argument("--arch", choices=("x86_64", "arm64"), default="x86_64")
    parser.add_argument("--launches", type=int, default=3, help="names: each with every cause twice")
    parser.add_argument("--seed", type=int, default=65)
    parser.add_argument("--pause", type=float, default=70, metavar="MS")
    parser.add_argument("--cycles", type=int, default=2)
    a = parser.parse_args()
    os.umask(0o077)
    a.folder.mkdir()
    folder = a.folder.resolve()
    if a.action == "clean":
        clean(a.source, folder)
        return
    exe = check58.build(a.source, folder, a.arch, None, "check65.m")
    if a.action == "names":
        raise SystemExit(not names(exe, folder, a.arch, a.launches, a.seed, a.pause))
    cost(exe, folder, a.arch, a.cycles)


if __name__ == "__main__":
    main()
