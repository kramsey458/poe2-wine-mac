#!/usr/bin/env python3
"""Check for which pipelines patch 75 lets a shader discard pixels without alpha.

Runs the applied renderer's own rule on every blend state and compares it with the arithmetic of DX12. It needs no Wine, no GPU and no game.
"""
import argparse
from pathlib import Path
import subprocess
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("source", type=Path, help="Patched renderer src directory from the source build")
    source = parser.parse_args().source.resolve(strict=True)
    text = (source / "d3d12/d3d12_pipeline_graphics.cpp").read_text()
    first, last = "static bool\nlabZeroAlpha(", "static SM50_SHADER_FLAG\nlabGraphicsFlags("
    if text.count(first) != 1 or text.count(last) != 1:
        raise SystemExit("This source does not have patch 75.")
    with tempfile.TemporaryDirectory(prefix="alpha-check-") as name:
        folder = Path(name)
        # Patch 83 shares the part about depth and stencil, so there it is a function of its own.
        depth = text.partition("static bool\nlabKeepsDepth(")
        shared = depth[1] + depth[2][:depth[2].index("\n}\n") + 3] if depth[1] else ""
        (folder / "rule.inc").write_text(shared + text[text.index(first):text.index(last)])
        binary = folder / "check"
        subprocess.run(["/usr/bin/xcrun", "clang++", "-O1", "-std=c++20", "-Wall", "-Wextra", "-Werror", "-Wno-ignored-attributes",
                        "-Wno-unknown-attributes", "-fsanitize=undefined", "-fno-sanitize-recover=all", "-I", folder,
                        *(x for d in ("windows", "directx") for x in ("-isystem", source.parent / "include/native" / d)),
                        Path(__file__).with_name("check75.cpp"), "-o", binary], check=True, timeout=60)
        subprocess.run([binary], check=True, timeout=60)


if __name__ == "__main__":
    main()
