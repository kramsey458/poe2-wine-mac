#!/usr/bin/env python3
"""Exercise the applied renderer's exact size table, heap bounds and conflict fallback."""
from pathlib import Path
import argparse
import subprocess
import tempfile


def fragment(source, first, last):
    if source.count(first) != 1:
        raise ValueError("Expected one occurrence of " + first)
    start = source.index(first)
    end = source.index(last, start) + len(last)
    return source[start:end] + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Patched renderer src directory from the source build")
    src = parser.parse_args().source.resolve(strict=True)
    d3d = src / "d3d12"
    tex = (d3d / "d3d12_texture.cpp").read_text()
    pieces = {
        "site": fragment((d3d / "d3d12_device.hpp").read_text(), "enum class TextureSizeSite ", "};"),
        "cache": fragment((d3d / "d3d12_device.cpp").read_text(), "struct TextureSizes {", "\n};"),
        "pages": fragment((src / "dxmt/dxmt_texture.hpp").read_text(), "struct HeapBufferPages {", "\n};"),
        "placement": fragment(tex, "    UINT64 allocation_bytes = 0;", "      return S_FALSE;"),
        "top": fragment(tex, "      WMTTextureInfo info_one_slice = InfoOut;", "        return E_INVALIDARG;"),
    }
    with tempfile.TemporaryDirectory(prefix="texture-check-") as name:
        folder = Path(name)
        for key, value in pieces.items():
            (folder / f"{key}.inc").write_text(value)
        binary = folder / "check"
        subprocess.run(["/usr/bin/clang++", "-O1", "-std=c++20", "-Wall", "-Wextra", "-Werror", "-pthread",
                        "-I", folder, "-I", src / "winemetal", "-fsanitize=address,undefined",
                        "-fno-sanitize-recover=all", Path(__file__).with_name("check46.cpp"),
                        "-o", binary], check=True, timeout=60)
        subprocess.run([binary], check=True, timeout=30)


if __name__ == "__main__":
    main()
