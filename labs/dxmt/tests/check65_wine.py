#!/usr/bin/env python3
"""Cause known kinds of pauses in a real DX12 window under Wine and check what pauses.py says they were.

setup  as check61_wine.py: a new private Wine prefix with a clean engine and the fixtures.
check  every cause twice in each launch, in a shuffled order, then a table of caused and named.
bench  ordinary frames of the scene of patch 58: no recording, stalls, stalls with looks.
Only four pixels of the window are on the screen.
"""
import argparse
from collections import Counter, defaultdict
import fcntl
import os
from pathlib import Path
import random
import statistics
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import check61_wine as base
import freezes
import pauses

# file reads what macOS still has in memory, so the kernel only copies it.
# The part that must lead on the presenting thread. For a wait, the part that must lead on the thread that ran meanwhile.
WANT = dict(spin="compute", oldcode="compute", newcode="translate", fresh="touch_own", upload="touch_metal", mapped="file", file="kernel", sleep="wait nobody",
            filler="wait touch_own", loader="wait file", coder="wait translate")
BOTH = dict(mixed=("touch_own", "file"))  # each at least a sixth of what was seen
MAPPED = ("mapped", "loader", "mixed")  # these must also name the file
MAP_MIB = 384


def unread(path):
    """A file that macOS has not cached, for the fixture to map."""
    path.unlink(missing_ok=True)
    f = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        fcntl.fcntl(f, fcntl.F_NOCACHE, 1)
        for _ in range(MAP_MIB):
            os.write(f, os.urandom(1 << 20))
        os.fsync(f)
    finally:
        os.close(f)


def named(p):
    """The leading part of what was seen, and for a wait that of the thread that was busy for most of it."""
    seen = Counter({k: v for k, v in p.ns.items() if k != "unseen"})
    top = seen.most_common(1)[0][0]
    if top != "wait":
        return top
    busy = [x for x in p.beside if x[0] >= .5]
    return "wait " + (busy[0][2].most_common(1)[0][0] if busy else "nobody")


def right(cause, p):
    if cause in BOTH:
        whole = sum(v for k, v in p.ns.items() if k != "unseen")
        return all(p.ns[k] >= whole / 6 for k in BOTH[cause])
    return named(p) == WANT[cause]


def mirrored(names, seed):
    part = list(names)
    random.Random(seed).shuffle(part)
    return part + part[::-1]


def check(work, name, causes, launches, seed, length):
    table, seen, walks, good, frames, lost = defaultdict(Counter), defaultdict(list), [], 0, 0, 0
    for i in range(launches):
        data = work / "Prefix/drive_c/stall12.map"
        unread(data)
        try:
            lines, path = base.launch(work, f"{name}-{i}", [r"C:\stall12.exe", "corner", f"pause={length}", *mirrored(causes, seed + i)], "stalls", dict(DXMT_LAB_PAUSES="1"))
        finally:
            data.unlink(missing_ok=True)
        base.probe.require(any(s.startswith("STALL12 end ") for s in lines), "Incomplete run.")
        base.probe.require(any("LABPAUSES on" in s for s in lines), "The looks were off.")
        recording = freezes.Recording(path)
        looks = pauses.Looks(recording)
        frames, lost = frames + len(recording.frames), lost + max(f.notes_lost for f in recording.frames)
        walks += [w for v in looks.walks.values() for w in v]
        for s in lines:
            word = s.split()
            if len(word) != 4 or word[0] != "STALL12":
                continue
            cause, near = word[2], [(p, c) for p, c in pauses.steps(recording, 20) if int(word[1]) <= c.ticket <= int(word[1]) + 1]
            if not near:
                table[cause]["no pause"] += 1
                continue
            p, c = max(near, key=lambda x: x[1].request - x[0].request)
            found = pauses.Pause(looks, c.thread, p.request, c.request, c.ticket)
            ok = right(cause, found) and (cause not in MAPPED or any(f.name == "stall12.map" for f in found.files))
            good += ok
            table[cause][named(found)] += 1
            seen[cause].append(1 - found.ns["unseen"] / (found.end - found.begin))
            print(f"{'PASS' if ok else 'FAIL'} {cause:8} caused {float(word[3]):6.1f} ms | " + " ".join(f"{k} {v / 1e6:.1f}" for k, v in found.ns.most_common() if v >= 1e6)
                  + "".join(f" | {f.name} +{f.gained:.1f} MiB" for f in found.files[:2]) + "".join(f" | thread {t} for {share:.0%}: " + " ".join(f"{k} {v / 1e6:.1f}" for k, v in x.most_common(3) if v >= 1e6) for share, t, x, *_ in found.beside[:1]))
    total = sum(sum(v.values()) for v in table.values())
    print(f"\n{'caused':9} {'wanted':16} {'named':40} looked at")
    for cause, v in table.items():
        print(f"{cause:9} {WANT.get(cause) or ' + '.join(BOTH[cause]):16} {', '.join(f'{k} {n}' for k, n in v.most_common()):40} {statistics.fmean(seen[cause] or [0]):.0%} of the time")
    print(f"fixture: {good} of {total} pauses named right in {launches} launches, {frames} frames, {lost} notes lost, "
          f"region walks {statistics.median((w.end - w.begin) / 1e6 for w in walks):.1f} ms for {statistics.median(w.regions for w in walks):.0f} regions")
    return good == total


ARMS = {"off": ("off", {}), "stalls": ("stalls", {}), "pauses": ("stalls", dict(DXMT_LAB_PAUSES="1"))}


def bench(work, name, rounds, frames, cycles):
    order, result = ("off", "stalls", "pauses", "pauses", "stalls", "off"), defaultdict(list)
    for c in range(cycles):
        for k, arm in enumerate(order):
            lines, path = base.launch(work, f"{name}-{c}{k}", [r"C:\capture12.exe", str(frames), str(rounds), "0", "corner"], *ARMS[arm])
            rows = [list(map(float, s.split()[1:])) for s in lines if s.startswith("FRAME12 ")]
            base.probe.require(f"CAPTURE12 end {frames}" in lines and len(rows) == frames, "Incomplete run.")
            rows = rows[60:]
            steps = sorted(b[0] - a[0] for a, b in zip(rows, rows[1:]))
            item = dict(period_us=(rows[-1][0] - rows[0][0]) / (len(rows) - 1), record_us=statistics.fmean(r[2] for r in rows),
                        submit_us=statistics.fmean(r[3] for r in rows), present_us=statistics.fmean(r[4] for r in rows))
            result[arm].append(item)
            line = f"{arm:7} " + " ".join(f"{k} {v:8.1f}" for k, v in item.items()) + f" p99 {steps[int(.99 * len(steps))] / 1000:.2f} ms"
            if arm != "off":
                r = freezes.Recording(path)
                line += f" | {max(f.notes_lost for f in r.frames)} notes lost, {path.stat().st_size >> 10} KiB, {len(r.looks)} looks"
            print(line, flush=True)
    for key in ("period_us", "record_us", "submit_us", "present_us"):
        value = {arm: [x[key] for x in v] for arm, v in result.items()}
        gain = [b - a for a, b in zip(value["stalls"], value["pauses"])]
        print(f"fixture {key:10} " + " | ".join(f"{arm} {statistics.fmean(v):8.1f}" for arm, v in value.items()) +
              f" | pauses-stalls {statistics.fmean(gain):+.1f} [{min(gain):+.1f}, {max(gain):+.1f}], {len(gain)} pairs")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("setup", "check", "bench"))
    parser.add_argument("work", type=Path)
    parser.add_argument("--engine", type=Path, help="setup: clean grid Wine engine")
    parser.add_argument("--build", type=Path, help="setup: output folder of iterate.py build or build.py")
    parser.add_argument("--name", default="run")
    parser.add_argument("--causes", default=",".join([*WANT, *BOTH]))
    parser.add_argument("--launches", type=int, default=2, help="check: each with every cause twice")
    parser.add_argument("--seed", type=int, default=65)
    parser.add_argument("--pause", type=float, default=70, metavar="MS")
    parser.add_argument("--rounds", type=int, default=24)
    parser.add_argument("--frames", type=int, default=460)
    parser.add_argument("--cycles", type=int, default=1)
    a = parser.parse_args()
    os.umask(0o077)
    work = Path(os.path.abspath(a.work))
    if a.action == "setup":
        base.setup(work, a.engine.resolve(strict=True), a.build.resolve(strict=True))
    elif a.action == "check":
        raise SystemExit(not check(work, a.name, a.causes.split(","), a.launches, a.seed, a.pause))
    else:
        bench(work, a.name, a.rounds, a.frames, a.cycles)


if __name__ == "__main__":
    main()
