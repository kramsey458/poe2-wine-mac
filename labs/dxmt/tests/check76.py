#!/usr/bin/env python3
"""Compare the applied renderer's record of the last writer of a texture with a plain model of memory.

Extracts VertexWaits, LastWrites and VertexAccesses from the patched source. It needs no Wine, GPU or game.
"""
import argparse
from pathlib import Path
import subprocess
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("source", type=Path, help="Patched renderer src directory from the source build")
    parser.add_argument("--rounds", type=int, default=20000)
    a = parser.parse_args()
    d3d = a.source.resolve(strict=True) / "d3d12"
    parts = []
    for name, first, last in (("d3d12_descriptor_heap.hpp", "struct VertexMirror {", "inline bool"),
                              ("d3d12_descriptor_heap.hpp", "struct VertexWaits {", "// Key by allocation, never by view"),
                              ("d3d12_command_encoder.hpp", "struct TextureWrites {", "enum class EncoderType {")):
        text = (d3d / name).read_text()
        if text.count(first) != 1 or last not in text:
            raise SystemExit("This source does not have patch 76.")
        begin = text.index(first)
        parts.append(text[begin:text.index(last, begin)])
    with tempfile.TemporaryDirectory(prefix="waits-check-") as name:
        folder = Path(name)
        (folder / "waits.inc").write_text("\n".join(parts))
        binary = folder / "check"
        subprocess.run(["/usr/bin/xcrun", "clang++", "-O1", "-std=c++20", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                        "-fno-sanitize-recover=all", "-I", folder, Path(__file__).with_name("check76.cpp"), "-o", binary],
                       check=True, timeout=60)
        subprocess.run([binary, str(a.rounds)], check=True, timeout=120)


if __name__ == "__main__":
    main()
