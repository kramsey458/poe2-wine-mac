#!/usr/bin/env python3
"""Check applied DX12 draw table packets and policy selection without Metal or Wine."""
import argparse
from pathlib import Path
import subprocess
import tempfile


def section(text, first, stop):
    if text.count(first) != 1:
        raise ValueError("Expected one occurrence of " + first)
    start = text.index(first)
    return text[start:text.index(stop, start)] + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Patched renderer src directory from the source build")
    src = parser.parse_args().source.resolve(strict=True)
    c = (src / "d3d12/d3d12_command_list.cpp").read_text()
    pieces = {
        "tables": section(c, "  static bool\n  DeferMeshBindings()", "  VisibilityResultOffsetBumpState vro_state_;"),
        "end": section(c, "  void\n  EndCommandListPass()", "  template <typename EncoderDataType>"),
        "gate": section(c, "    const bool defer_mesh =", "    if (pso_graphics_->is_geometry && dirty_state_"),
        "bind": section(c, "    if (dirty_state_.test(DirtyState::VertexBuffer))",
                        "    if (dirty_state_.test(DirtyState::Viewport))"),
    }
    with tempfile.TemporaryDirectory(prefix="offset-check-") as name:
        folder = Path(name)
        for key, body in pieces.items():
            (folder / f"{key}.inc").write_text(body)
        binary = folder / "check"
        subprocess.run(["/usr/bin/clang++", "-O1", "-std=c++20", "-Wall", "-Wextra", "-Werror",
                        "-I", folder, "-isystem", src / "winemetal", "-isystem", src / "airconv",
                        "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                        Path(__file__).with_name("check51.cpp"), "-o", binary], check=True, timeout=60)
        # Each process reads fresh static options, as a normal application would.
        for mode in ("default", "off", "eager", "mesh-pair", "offset-pair"):
            subprocess.run([binary, mode], check=True, timeout=10)


if __name__ == "__main__":
    main()
