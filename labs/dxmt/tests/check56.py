#!/usr/bin/env python3
"""Run the applied renderer's packed color encoder and merge shader on real Metal textures."""
from pathlib import Path
import argparse
import subprocess
import tempfile


def between(source, first, last):
    if source.count(first) != 1:
        raise ValueError("Expected one occurrence of " + first)
    start = source.index(first) + len(first)
    return source[start:source.index(last, start)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Patched renderer src directory from the source build")
    d3d = parser.parse_args().source.resolve(strict=True) / "d3d12"
    encode = "  static constexpr uint32_t Encode("
    helpers = encode + between((d3d / "d3d12_device.hpp").read_text(), encode, "  PackedColor(MTLD3D12Device *device")
    shader = between((d3d / "d3d12_command_queue.cpp").read_text(), 'static constexpr char source[] = R"(', ')";')
    with tempfile.TemporaryDirectory(prefix="packed-check-") as name:
        folder = Path(name)
        (folder / "packed.inc").write_text("struct PackedColor {\n" + helpers + "};\n"
                                           'static const char mergeSource[] = R"(' + shader + ')";\n')
        binary = folder / "check"
        subprocess.run(["/usr/bin/xcrun", "clang++", "-O1", "-std=c++20", "-fobjc-arc", "-Wall", "-Wextra", "-Werror",
                        "-fsanitize=undefined", "-fno-sanitize-recover=all", "-I", folder,
                        Path(__file__).with_name("check56.mm"), "-framework", "Metal", "-framework", "Foundation",
                        "-o", binary], check=True, timeout=60)
        subprocess.run([binary], check=True, timeout=30)


if __name__ == "__main__":
    main()
