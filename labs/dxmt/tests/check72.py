#!/usr/bin/env python3
"""Show which render passes with small tiles leave a compressed Metal target unready for the next pass, and that others do not.

Metal only, offscreen, without DXMT, Wine or a game. The fault belongs to the GPU or its driver. It was seen on an M5 Pro with
macOS 27. Patches 72 and 73 avoid such passes. A wrong block reads as NaN or magenta, not as its old pixels.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import subprocess
import tempfile

# What a pass does, whether the renderer may use small tiles for it, and the arguments of check72.mm.
KINDS = (
    ("opaque, a part of the target", False, "16 load opaque"),
    ("opaque, the whole target", False, "16 load opaque:whole"),
    ("blended, but the shader returns alpha 1", False, "16 load one one"),
    ("blended, then one opaque draw", False, "16 load over over opaque"),
    ("one opaque draw, then blended", False, "16 load opaque over over"),
    ("opaque, the whole target, 32 x 16 tiles", False, "32x16 load opaque:whole"),
    ("opaque, at multiples of 16 pixels", None, "16 load opaque:block"),
    ("opaque after a clear", None, "16 clear opaque"),
    ("opaque without old pixels", None, "16 dontcare opaque:whole"),
    ("blended", None, "16 load over over over"),
    ("additive", None, "16 load add add add"),
    ("the shader reads the old color", None, "16 load fetch"),
    ("a whole draw that adds nothing, then opaque", None, "16 load zero:whole opaque"),
    ("blended with depth that is tested", None, "16 load depth over over over"),
    ("blended with depth that is written", None, "16 load depth-write over over over"),
    ("opaque, 32 x 32 tiles", True, "32 load opaque"),
    ("opaque, the whole target, 32 x 32 tiles", True, "32 load opaque:whole"),
    ("opaque, Metal chooses the tiles", True, "0 load opaque"),
)


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--rounds", type=int, default=1250, help="eight pairs of passes each")
    p.add_argument("--format", action="append", choices=("rg11", "rgba16f", "bgra8", "rg16f", "r32f"), help="default: rg11 and rg16f")
    a = p.parse_args()
    formats, bad, shown = a.format or ["rg11", "rg16f"], [], 0
    with tempfile.TemporaryDirectory(prefix="tile-check-") as name:
        binary = Path(name) / "check"
        subprocess.run(["/usr/bin/xcrun", "clang++", "-O1", "-std=c++20", "-fobjc-arc", "-Wall", "-Wextra", "-Werror", "-Wno-missing-field-initializers",
                        Path(__file__).with_name("check72.mm"), "-framework", "Metal", "-framework", "Foundation", "-o", binary], check=True, timeout=60)

        def run(job):
            out = subprocess.run([binary, str(a.rounds), *job], check=True, capture_output=True, text=True, timeout=170).stdout
            return re.fullmatch(r"READ (\d+) color (\d+) depth (\d+) most (\d+) ?(.*)\n", out).groups()

        rows = [(what, safe, f, [f, *args.split()]) for what, safe, args in KINDS for f in formats]
        rows += [("opaque, the target has PixelFormatView", True, f, [f + "+", "16", "load", "opaque"]) for f in formats]
        with ThreadPoolExecutor(4) as pool:
            for (what, safe, f, _), (reads, color, depth, most, value) in zip(rows, pool.map(run, [r[3] for r in rows])):
                wrong = int(color) + int(depth)
                shown += safe is False and wrong > 0
                if safe and wrong or int(depth):
                    bad.append(what)
                print(f"{what:44} {f:8} {color:>5} of {reads} wrong" + (f", depth {depth}" if "depth" in what else "") +
                      (f", {most} times {value}" if wrong else ""), flush=True)
    if bad:
        raise SystemExit("FAIL " + ", ".join(bad))
    print("PASS " + ("every pass that the renderer allows is ready in time" if shown else "but this GPU does not show the fault, so the rule proves nothing here"))


if __name__ == "__main__":
    main()
