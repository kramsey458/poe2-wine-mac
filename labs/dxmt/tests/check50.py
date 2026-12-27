#!/usr/bin/env python3
"""Test the applied renderer's typed buffer lookup and publication on the CPU."""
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
    h = (src / "dxmt/dxmt_buffer.hpp").read_text()
    c = (src / "dxmt/dxmt_buffer.cpp").read_text()
    a = (src / "dxmt/dxmt_allocation.cpp").read_text()
    d = (src / "d3d12/d3d12_buffer.cpp").read_text()
    pieces = {
        "init": section(d, "buffer = new Buffer(desc_.Width,", "\n"),
        "types": section(h, "enum class BufferAllocationFlag ", "class BufferAllocation final"),
        "cache": section(h, "  WMT::Reference<WMT::Buffer> obj_;", "  void * placed_buffer"),
        "methods": section(a, "void\nAllocation::incRef()", "AllocationRefTracking::AllocationRefTracking()")
                   + section(h, "class Buffer {", "struct BufferSlice")
                   + section(c, "WMT::Texture\nBuffer::view(BufferViewKey key) {", "Rc<BufferAllocation>\nBuffer::allocate(")
                   + section(c, "Rc<BufferAllocation>\nBuffer::rename(", "} // namespace dxmt"),
    }
    with tempfile.TemporaryDirectory(prefix="buffer-check-") as name:
        folder = Path(name)
        for key, text in pieces.items():
            (folder / f"{key}.inc").write_text(text)
        exe = folder / "check"
        subprocess.run(["/usr/bin/clang++", "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-pthread",
                        "-I", folder, "-I", src / "winemetal", "-I", src / "util", "-I", src / "dxmt",
                        "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                        Path(__file__).with_name("check50.cpp"), "-o", exe], check=True, timeout=60)
        subprocess.run([exe], check=True, timeout=30)


if __name__ == "__main__":
    main()
