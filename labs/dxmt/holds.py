#!/usr/bin/env python3
"""Show who holds the memory of a DX12 session, and who gained it during each long pause.

Reads the file that DXMT_LAB_MEMORY writes. Patch 66 records it. Ten times a second it has macOS's own count of the
process: graphics is all memory that Metal holds for DXMT, bridge is what the macOS side of DXMT and Metal took from
malloc, and the rest belongs to the game, Wine and Rosetta. Once a second it has the sizes of the objects DXMT keeps for the
game, by kind. Give the stall recording of the same launch as well to see which of the three grew in each long pause.
"""
import argparse
import bisect
from collections import namedtuple
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import freezes

NAMES = dict(
    heap="heaps for the GPU only", heap_upload="upload heaps", heap_readback="readback heaps", buffer="buffers for the GPU only",
    buffer_upload="upload buffers", buffer_readback="readback buffers", texture="textures", target="render targets",
    in_heap_buffer="buffers", in_heap_texture="textures", in_heap_target="render targets", descriptors="descriptor tables for shaders",
    descriptors_hidden="other descriptor storage", list_commands="recorded commands", list_arguments="arguments of command lists", queries="queries")
HEAPS, INSIDE = ("heap", "heap_upload", "heap_readback"), ("in_heap_buffer", "in_heap_texture", "in_heap_target")
MALLOC = ("list_commands", "descriptors_hidden")  # The Windows side's own memory, not Metal's.
Sample = namedtuple("Sample", "time footprint graphics graphics_compressed internal compressed metal bridge faults pageins decompressions wired free budgets")
Kind = namedtuple("Kind", "count size least filled released")
LINE = re.compile(r"S (\d+\.\d+) (.+)")
GROUP = re.compile(r"L (\w+) count=(\d+) each=([\d.]+) asked=([\d.]+) size=(\d+)x(\d+) layers=(\d+) mips=(\d+) format=(\d+) oldest=(\d+) released=(\d+)")


class Holds:
    def __init__(self, path):
        self.samples, self.kinds, self.groups, self.evicted = [], [], [], 0
        for line in Path(path).read_text("ascii", "replace").splitlines():
            if m := LINE.fullmatch(line):
                v = dict(re.findall(r"(\w+)=([\d./]+)", m[2]))
                v["bridge"] = v.get("bridge", "0").partition("/")[0]
                try:
                    self.samples.append(Sample(float(m[1]), **{k: float(v[k]) for k in Sample._fields[1:]}))
                except KeyError:
                    continue  # An abrupt exit cut the last line.
            elif line.startswith("K ") and self.samples:
                row = {}
                for item in line.split()[1:]:
                    k, _, v = item.partition("=")
                    if k.endswith("_released"):
                        k = k[:-9]
                        row[k] = row[k]._replace(released=float(v))
                    elif k == "evictions":
                        self.evicted = int(v)
                    elif k in NAMES:
                        n, size, least, *filled = map(float, v.split("/"))
                        row[k] = Kind(int(n), size, least, filled[0] if filled else None, 0)
                self.kinds.append((self.samples[-1].time, row))
            elif (m := GROUP.fullmatch(line)) and self.kinds:
                if not self.groups or self.groups[-1][0] != self.kinds[-1][0]:
                    self.groups.append((self.kinds[-1][0], []))
                self.groups[-1][1].append(m.groups())
        if not self.samples:
            raise ValueError("This is not a memory account.")
        self.times = [s.time for s in self.samples]

    def across(self, begin, end):
        """The last sample before a range and the first one after it."""
        a, b = bisect.bisect_right(self.times, begin) - 1, bisect.bisect_left(self.times, end)
        return None if a < 0 or b >= len(self.samples) else (self.samples[a], self.samples[b])


def rest(s):
    return s.footprint - s.graphics - s.graphics_compressed - s.bridge


def report(h, out=sys.stdout):
    say = lambda *x: print(*x, file=out)
    peak = max(h.samples, key=lambda s: s.footprint)
    say(f"Highest footprint {peak.footprint:.0f} MiB, {peak.time - h.times[0]:.0f} s after the start.")
    # The objects are listed once a second, so compare them with a reading taken together with a list.
    listed = {t for t, _ in h.kinds}
    top = max((s for s in h.samples if s.time in listed or not listed), key=lambda s: s.footprint)
    say(f"With a list of objects, {top.time - h.times[0]:.0f} s after the start: {top.footprint:.0f} MiB. macOS had compressed {top.compressed:.0f} MiB of it.")
    say(f"  {top.graphics + top.graphics_compressed:7.0f} MiB  Metal, for DXMT ({top.graphics_compressed:.0f} compressed). Metal itself says it allocated {top.metal:.0f}.")
    say(f"  {top.bridge:7.0f} MiB  the macOS side of DXMT, Wine and Metal, from malloc")
    say(f"  {rest(top):7.0f} MiB  the game, Wine and Rosetta")
    if not h.kinds:
        return
    at, row = min(h.kinds, key=lambda k: abs(k[0] - top.time))
    say("What DXMT held for the game at that moment:")
    for k, v in sorted(row.items(), key=lambda kv: -kv[1].size):
        if k in INSIDE:
            continue
        note = f", {v.released:.0f} no longer wanted by the game" if v.released >= 1 else ""
        if v.filled is not None:
            note = f", {v.size - v.filled:.0f} without a resource in it" + note
        elif k.startswith("list_"):
            note = f", the most used of {v.least:.0f} reserved"
        elif k in ("texture", "target"):
            note = f", {v.size - v.least:.0f} of it padding" + note
        say(f"  {v.size:7.0f} MiB  {v.count:6} {NAMES[k]}{note}")
        if k == "heap":
            for i in INSIDE:
                if i in row:
                    say(f"           {row[i].size:7.0f} MiB  {row[i].count:6} {NAMES[i]} inside heaps, {row[i].size - row[i].least:.0f} of it padding")
    known = sum(v.size for k, v in row.items() if k not in INSIDE + MALLOC)
    say(f"  {top.metal - known:7.0f} MiB  allocated by Metal beyond these: pictures for the display, copies, pipelines")
    say(f"The game asked {h.samples[-1].budgets:.0f} times for its video memory budget, and offered {h.evicted} objects for eviction, which DXMT refuses.")
    if h.groups:
        _, groups = min(h.groups, key=lambda g: abs(g[0] - top.time))
        say("Largest groups near that time:")
        for name, n, each, least, w, high, layers, mips, form, oldest, released in groups[:16]:
            shape = f" {w}x{high} layers {layers} mips {mips} format {form}" if int(w) else ""
            say(f"  {int(n) * float(each):7.0f} MiB  {n} x {float(each):.2f} {NAMES[name]}{' inside heaps' if name in INSIDE else ''}{shape}, oldest {oldest} s")


def pauses(h, recording, over, out=sys.stdout):
    print(f"\nWho gained memory in each pause of {over:g} ms or more (MiB)", file=out)
    for p, c in freezes.pairs(recording.frames):
        if c.shown - p.shown < over * freezes.MS or not (found := h.across(p.request / 1e9, c.request / 1e9)):
            continue
        a, b = found
        graphics = b.graphics + b.graphics_compressed - a.graphics - a.graphics_compressed
        print(f"  {(c.shown - p.shown) / freezes.MS:6.0f} ms at {recording.clock(p.request)}: all {b.footprint - a.footprint:+6.0f}, Metal {graphics:+6.0f}, "
              f"bridge {b.bridge - a.bridge:+5.0f}, game, Wine and Rosetta {rest(b) - rest(a):+6.0f} | new pages {(b.faults - a.faults) / 256:6.0f}, "
              f"brought back from compression {(b.decompressions - a.decompressions) / 64:5.0f} | measured over {1000 * (b.time - a.time):.0f} ms", file=out)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("account", type=Path)
    parser.add_argument("stalls", type=Path, nargs="?", help="the stall recording of the same launch")
    parser.add_argument("--over", type=float, default=100, metavar="MS", help="shortest pause to list (100)")
    a = parser.parse_args()
    try:
        h = Holds(a.account)
        report(h)
        if a.stalls:
            pauses(h, freezes.Recording(a.stalls), a.over)
    except (OSError, ValueError) as error:
        raise SystemExit(str(error))


if __name__ == "__main__":
    main()
