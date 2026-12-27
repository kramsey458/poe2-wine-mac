#!/usr/bin/env python3
"""Test the applied renderer's texture view registration and publication on the CPU."""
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
    h = (src / "dxmt/dxmt_texture.hpp").read_text()
    c = (src / "dxmt/dxmt_texture.cpp").read_text()
    pieces = {
        "types": section(h, "enum class TextureAllocationFlag ", "class Texture;"),
        "slots": section(h, "template<class View, class Release, unsigned Inline, unsigned Bits>",
                         "class TextureAllocation final"),
        "cache": section(h, "  struct ReleaseView {", "\n};"),
        "layers": section(h, "  arrayLength() const {", "  unsigned\n  arrayLength(TextureViewKey"),
        "base": section(c, "  viewDescriptors_.push_back(baseDescriptor());", "\n}"),
        "methods": section(c, "void\nTextureView::incRef()", "TextureView::TextureView(")
                   + section(c, "void\nTexture::prepareAllocationViews(", "Texture::Texture(")
                   + section(c, "TextureView &\nTexture::view(TextureViewKey key, TextureAllocation",
                             "TextureViewKey Texture::checkViewUseArray("),
    }
    with tempfile.TemporaryDirectory(prefix="view-check-") as name:
        folder = Path(name)
        for key, text in pieces.items():
            (folder / f"{key}.inc").write_text(text)
        exe = folder / "check"
        subprocess.run(["/usr/bin/clang++", "-std=c++20", "-O1", "-Wall", "-Wextra", "-Werror", "-pthread",
                        "-I", folder, "-I", src / "winemetal", "-I", src / "util",
                        "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                        Path(__file__).with_name("check49.cpp"), "-o", exe], check=True, timeout=60)
        subprocess.run([exe], check=True, timeout=30)


if __name__ == "__main__":
    main()
