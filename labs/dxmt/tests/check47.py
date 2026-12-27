#!/usr/bin/env python3
"""Compare both sides of the attachment patch on local Metal descriptors."""
import argparse
from pathlib import Path
import statistics
import subprocess
import tempfile


def functions():
    path = Path(__file__).resolve().parents[1] / "patches/47-empty-attachments.patch"
    lines = path.read_text().splitlines(keepends=True)
    if sum(s.startswith("@@ ") for s in lines) != 1:
        raise ValueError("Expected one attachment hunk")
    hunk = lines[next(i for i, s in enumerate(lines) if s.startswith("@@ ")) + 1:]

    def side(sign):
        return "".join(s[1:] if len(s) > 1 else "\n" for s in hunk if s[0] in (sign, " ", "\n"))

    old, new = side("-"), side("+")
    parts = [new[new.index("// A fresh pass descriptor"):new.index("static NTSTATUS")]]
    for name, side_text in [("original", old), ("candidate", new)]:
        start = side_text.index("\n", side_text.index("MTLRenderPassDescriptor *descriptor = [["))
        body = side_text[start:side_text.index("  descriptor.defaultRasterSampleCount", start)]
        parts.append(f"__attribute__((noinline)) static void {name}(MTLRenderPassDescriptor *descriptor, "
                     "const struct WMTRenderPassInfo *info) {" + body + "}\n")
    skip = "if (!slot->texture"
    predicate = new[new.index(skip) + 4:new.index(")\n      continue;", new.index(skip))]
    parts.append("static bool skip(const struct WMTColorAttachmentInfo *slot) { "
                 "const bool defaults = true; return " + predicate + "; }\n")
    return "".join(parts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Patched renderer src directory from the source build")
    parser.add_argument("--arch", choices=("x86_64", "arm64"), default="x86_64")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="pass-check-") as name:
        folder = Path(name)
        (folder / "generated.inc").write_text(functions())
        exe = folder / "check"
        subprocess.run(["/usr/bin/clang", "-arch", args.arch, "-std=c11", "-O2", "-fno-modules",
                        "-Wall", "-Wextra", "-Werror", "-fblocks", "-D_DARWIN_C_SOURCE", "-I", folder,
                        "-I", args.source.resolve(strict=True) / "winemetal",
                        Path(__file__).with_name("check47.m"), "-framework", "Foundation",
                        "-framework", "Metal", "-o", exe], check=True, timeout=60)
        subprocess.run([exe, "mismatch"], check=True, timeout=15)
        rows = subprocess.check_output([exe], text=True, timeout=45).splitlines()
    if len(rows) != 73 or not rows[0].startswith("PASS"):
        raise RuntimeError("Incomplete descriptor run")
    print(args.arch, rows[0])
    for count in (0, 1, 2, 3, 4, 8):
        times = [list(map(float, r.split()[2:])) for r in rows if r.startswith(f"DESC {count} ")]
        if len(times) != 12 or any(len(v) != 2 or min(v) <= 0 for v in times):
            raise RuntimeError("Incomplete timing series")
        before, after = [statistics.median(c) for c in zip(*times)]
        print(f"bound={count} median_ns={before:.1f}/{after:.1f} "
              f"paired_delta_ns={statistics.median(a-b for a,b in times):.1f} "
              f"wins={sum(a>b for a,b in times)}/12")


if __name__ == "__main__":
    main()
