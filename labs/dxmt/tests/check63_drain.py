#!/usr/bin/env python3
"""Review of patch 63: one release by a drawing thread must not take on an unbounded number of other threads' removals.

Uses the device functions and the strict stand-in for Metal of check63.py. No GPU, Wine or game. Fails at f49504e."""
import argparse
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check63 as base


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Patched renderer src directory")
    parser.add_argument("--others", type=int, default=64, help="releases by loading threads during the one call")
    parser.add_argument("--limit", type=int, default=4, help="most Metal commits the one call may take")
    args = parser.parse_args()
    src = args.source.resolve(strict=True)
    device = (src / "d3d12/d3d12_device.cpp").read_text()
    with tempfile.TemporaryDirectory(prefix="residency-drain-") as tmp:
        root = Path(tmp)
        for name, text in base.STUBS.items():
            (root / name).parent.mkdir(exist_ok=True)
            (root / name).write_text(text)
        (root / "setup.inc").write_text(base.section(device, '    if (env::getEnvVar("DXMT_LAB_RESIDENCY")', "    format_inspector_.Inspect("))
        (root / "device.inc").write_text(base.section(device, "  void\n  AttachResidency(", "  InternalCommandLibrary &\n  GetLib()"))
        shutil.copyfile(src / "d3d12/residency_sets.hpp", root / "residency_sets.hpp")
        subprocess.run(["/usr/bin/clang++", "-std=c++20", "-O1", "-g", "-Wno-unused-function", "-I", root, "-isystem", src / "winemetal",
                        HERE / "drain63.cpp", "-o", root / "drain"], check=True, timeout=120)
        r = subprocess.run([root / "drain", str(args.others), str(args.limit)], capture_output=True, text=True, timeout=90)
        print(r.stdout + r.stderr, end="")
        raise SystemExit(r.returncode)


if __name__ == "__main__":
    main()
