#!/usr/bin/env python3
"""Check how patch 71 cuts copies, and that the next pass then reads what the copy wrote.

Runs the applied renderer's own split_copy on real Metal textures. It needs no Wine and no game.
"""
import argparse
from pathlib import Path
import subprocess
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("source", type=Path, help="Patched renderer src directory from the source build")
    parser.add_argument("--rounds", type=int, default=1000, help="eight copies each, for every format and way")
    a = parser.parse_args()
    text = (a.source.resolve(strict=True) / "winemetal/unix/winemetal_unix.c").read_text()
    first, last = "struct copy_part {", "static NTSTATUS\n_MTLBlitCommandEncoder_encodeCommands"
    if text.count(first) != 1 or text.count(last) != 1:
        raise SystemExit("This source does not have patch 71.")
    with tempfile.TemporaryDirectory(prefix="copy-check-") as name:
        folder = Path(name)
        (folder / "split.inc").write_text(text[text.index(first):text.index(last)])
        binary = folder / "check"
        subprocess.run(["/usr/bin/xcrun", "clang++", "-O1", "-std=c++20", "-fobjc-arc", "-Wall", "-Wextra", "-Werror",
                        "-Wno-c99-designator", "-Wno-c++11-narrowing", "-fsanitize=undefined", "-fno-sanitize-recover=all", "-I", folder,
                        Path(__file__).with_name("check71.mm"), "-framework", "Metal", "-framework", "Foundation", "-o", binary],
                       check=True, timeout=60)
        subprocess.run([binary, str(a.rounds)], check=True, timeout=170)


if __name__ == "__main__":
    main()
