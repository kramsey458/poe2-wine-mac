#!/usr/bin/env python3
"""Check the applied DX12 descriptor shadow, copy, mirror and UAV-clear contract without a GPU."""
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
    parser.add_argument("source", type=Path, help="Patched renderer src directory")
    src = parser.parse_args().source.resolve(strict=True)
    t = (src / "dxmt/dxmt_texture.hpp").read_text()
    b = (src / "dxmt/dxmt_buffer.hpp").read_text()
    h = (src / "d3d12/d3d12_descriptor_heap.hpp").read_text()
    c = (src / "d3d12/d3d12_descriptor_heap.cpp").read_text()
    l = (src / "d3d12/d3d12_command_list.cpp").read_text()
    pieces = {
        "keys": section(t, "struct TextureViewDescriptor {", "class Texture;")
                + section(b, "struct BufferViewKey {", "struct BufferViewDescriptor {")
                + section(b, "struct BufferSlice {", "} // namespace dxmt"),
        "types": section(h, "inline uintptr_t\nVertexIdentity(", "// Capture once.")
                 + section(h, "enum class ShaderVisibleDescriptorType", "class MTLD3D12SamplerDescriptorHeap :")
                 + section(c, "struct SRVTextureGPUStorage {", "class MTLD3D12DescriptorHeapImpl :"),
        "near": section(h, "// The largest legal structure stride", "struct EMBEDDED_DESCRIPTOR_HANDLE {"),
        # Assemble the actual class as a struct solely to inspect unpublished bytes in the harness.
        "heap": "struct " + section(c, "MTLD3D12DescriptorHeapImpl : public", "  HRESULT\n  STDMETHODCALLTYPE\n  QueryInterface")
                + section(c, "  virtual HRESULT\n  AddShaderResourceView(UINT Index, Texture *Texture,",
                          "class MTLD3D12RenderTargetDescriptorHeapImpl :"),
        "clear": section(l, "  void STDMETHODCALLTYPE\n  ClearUnorderedAccessViewUint(",
                         "  void STDMETHODCALLTYPE DiscardResource("),
    }
    with tempfile.TemporaryDirectory(prefix="descriptor-check-") as tmp:
        directory = Path(tmp)
        for stem, content in pieces.items():
            (directory / f"{stem}.inc").write_text(content)
        exe = directory / "check"
        subprocess.run(["/usr/bin/clang++", "-std=c++20", "-O1", "-pthread", "-Wall", "-Wextra", "-Werror",
                        "-Wno-unused-parameter", "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                        "-I", directory, Path(__file__).with_name("check52.cpp"), "-o", exe], check=True, timeout=60)
        subprocess.run([exe], check=True, timeout=30)


if __name__ == "__main__":
    main()
