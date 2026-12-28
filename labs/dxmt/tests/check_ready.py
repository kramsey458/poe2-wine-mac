#!/usr/bin/env python3
"""Look for blocks of a compressed Metal texture that the next pass reads before they are ready.

Something writes parts of a texture, the next pass reads it, and a check reads it again when the GPU is idle. The copies go
through the applied renderer's own split_copy (patch 71). It needs no Wine and no game.

  controls   the fault has to show up in each of these, otherwise the other groups prove nothing
  covered    what patches 71 to 73 cover, and draws at Metal's own tile size
  several    more than one partial copy into the same texture before anybody reads it, each of them cut by patch 71

Without --group it runs controls and covered. A case of one's own: --case "do=copy,draw format=r32f" (keys in check_ready.mm).
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
GROUPS = {
    "controls": """
do=copy cut=0
do=copy cut=0 format=r32f noise=1
do=buffer cut=0 format=d32f
do=buffer cut=0 format=s8 size=633x355
do=copy cut=0 levels=5 level=1 size=1280x720 format=rgba16f
do=copy cut=0 read=blit
do=draw tile=16x16
do=draw tile=32x16
do=draw tile=32x16 format=rgba16f""",
    "covered": """
do=copy
do=copy format=r32f noise=1
do=copy format=rgba16f size=633x355
do=buffer format=d32f
do=buffer format=s8 size=633x355
do=buffer format=d16 size=633x355
do=buffer slices=4 slice=2 format=d32f
do=copy levels=5 level=1 size=1280x720 format=rgba16f
do=copy levels=5 level=2 size=1520x1000 format=r32f
do=copy read=blit
do=copy write=1
do=draw
do=draw format=rgba16f draws=opaque:part,over:part,opaque:small
do=draw draws=opaque:part,discard:whole,one:part
do=draw draws=holes:part,over:part
do=draw draws=mask:part
do=draw load=clear draws=opaque:part,discard:part
do=draw load=dontcare
do=draw area=203x117
do=draw layers=3 slices=4 slice=1
do=draw levels=5 level=1 size=760x500 format=rgba16f
do=draw samples=4 depth=memoryless
do=draw targets=5 format=rgba16f depth=memoryless
do=draw targets=8 format=rgba16f depth=test
do=draw format=d32f draws=opaque:part,opaque:part
do=draw tile=16x16 format=d32f draws=opaque:part,opaque:part
do=draw tile=16x16 view=1
do=draw tile=32x16 view=1
do=compute write=1 noise=1
do=mips levels=5 level=2""",
    "several": """
do=copy,copy format=r32f noise=1
do=copy,copy,copy,copy format=r32f noise=1
do=copy,copy,copy,copy format=d32f
do=copy,copy,copy,copy format=rg11 noise=1
do=draw,copy,draw,copy format=r32f noise=1
do=thin format=r32f noise=1
do=copy,copy,copy,copy format=r32f noise=1 view=1""",
}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], epilog=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("source", type=Path, help="Patched renderer src directory from the source build")
    parser.add_argument("--group", action="append", choices=GROUPS)
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("--rounds", type=int, help="eight reads each: 1000, and 8000 for several")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--jobs", type=int, default=4)
    a = parser.parse_args()
    text = (a.source.resolve(strict=True) / "winemetal/unix/winemetal_unix.c").read_text()
    first, last = "struct copy_part {", "static NTSTATUS\n_MTLBlitCommandEncoder_encodeCommands"
    if text.count(first) != 1 or text.count(last) != 1:
        raise SystemExit("This source does not have patch 71.")
    groups = a.group or ([] if a.case else ["controls", "covered"])
    cases = [(g, c, a.rounds or (8000 if g == "several" else 1000)) for g in groups for c in GROUPS[g].split("\n") if c]
    cases += [("own", c, a.rounds or 1000) for c in a.case]
    failed = 0
    with tempfile.TemporaryDirectory(prefix="ready-check-") as name:
        (Path(name) / "split.inc").write_text(text[text.index(first):text.index(last)])
        binary = Path(name) / "ready"
        subprocess.run(["/usr/bin/xcrun", "clang++", "-O2", "-std=c++20", "-fobjc-arc", "-Wall", "-Wextra", "-Werror", "-Wno-missing-field-initializers",
                        "-Wno-c99-designator", "-Wno-c++11-narrowing", "-I", name, HERE / "check_ready.mm", "-framework", "Metal",
                        "-framework", "Foundation", "-o", binary], check=True, timeout=90)

        def one(case):
            r = subprocess.run([binary, str(case[2]), f"seed={a.seed}", *case[1].split()], capture_output=True, text=True, timeout=300)
            return case, r.returncode, (r.stdout.strip().splitlines() or [r.stderr.strip()[-300:]])[-1]

        with ThreadPoolExecutor(a.jobs) as pool:
            for (group, case, _), code, line in pool.map(one, cases):
                m = re.match(r"READ (\d+) wrong (\d+)", line)
                good = code == 0 and m and (int(m[2]) > 0) == (group == "controls")
                failed += not good
                print(f"{'PASS' if good else 'FAIL'} {group:8} {case:75} {line}", flush=True)
    print(f"{len(cases) - failed} of {len(cases)} as expected")
    sys.exit(bool(failed))


if __name__ == "__main__":
    main()
