#!/usr/bin/env python3
"""Check the documented local DXMT inputs. No downloads, builds, profiles or client access."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
DXC_FILE = "dxc_2026_11_26.zip"
# The PATH of DXMT.command. The last folder belongs to oneclick.py.
FINDER_PATH = f"/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin:{Path.home()}/DXMTInputs/tools/bin"


def checkout(play, path, sha):
    play.require(path.is_dir() and path.resolve() == path, "Missing or linked checkout.")
    git = play.driver.git
    play.require(git(path, "rev-parse", "--verify", "HEAD").decode().strip() == sha,
                 f"Expected revision {sha}.")
    play.require(not git(path, "status", "--porcelain", "--untracked-files=all",
                         "--ignore-submodules=none"), "The checkout has local changes.")


def archive(play, path, expected):
    play.require(path.resolve() == path and path.is_file() and path.stat().st_size > 0,
                 "Missing, empty or linked archive.")
    play.require(play.probe.digest(path) == expected, "Wrong SHA-256.")


WINE_LIBRARIES = ("target/libs/winecrt0/x86_64-windows/libwinecrt0.a",
                  "target/dlls/ntdll/x86_64-windows/libntdll.a",
                  "target/dlls/dbghelp/x86_64-windows/libdbghelp.a",
                  "target/dlls/winemac.drv/winemac.so", "target/dlls/ntdll/ntdll.so")


def wine_tools(play, root):
    play.require(root.resolve() == root, "Use the original grid-wine folder.")
    tools = ("target/tools/winebuild/winebuild", "llvm/bin/x86_64-w64-mingw32-clang",
             "llvm/bin/x86_64-w64-mingw32-clang++")
    missing = [tool for tool in tools if not ((root / tool).is_file() and os.access(root / tool, os.X_OK))]
    for name in WINE_LIBRARIES:
        path = root / name
        if not (path.is_file() and path.resolve() == path and path.stat().st_size):
            missing.append(name)
    play.require(not missing, "Missing or unusable Wine build inputs " + ", ".join(missing) + ".")


def llvm_files(play, prefix, components):
    # The compiler prefix is the sole permitted 'prefix' leaf. Stop before
    # inventorying an unexpected Wine tree, even after a partial build.
    play.require(prefix.is_dir() and prefix.resolve() == prefix and
                 not any(os.path.lexists(prefix / n) for n in ("drive_c", "system.reg", "dosdevices")),
                 "Expected a separate compiler prefix.")
    problems = []
    config = prefix / "include/llvm/Config/llvm-config.h"
    try:
        play.probe.regular(config)
        if '#define LLVM_VERSION_STRING "15.0.7"' not in config.read_text().splitlines():
            problems.append("Expected LLVM 15.0.7.")
    except (OSError, ValueError, RuntimeError):
        problems.append("Missing or unreadable include/llvm/Config/llvm-config.h.")
    missing = []
    for name in components:
        try:
            play.probe.regular(prefix / "lib" / ("lib" + name + ".a"))
        except (OSError, ValueError, RuntimeError):
            missing.append("lib" + name + ".a")
    if missing:
        if len(missing) == len(components):
            problems.append(f"All {len(missing)} LLVM archives are missing or invalid in lib/.")
        else:
            problems.append("Missing or invalid in lib/ " + ", ".join(missing) + ".")
    if "libLLVMCore.a" not in missing:
        try:
            arch = subprocess.check_output(["/usr/bin/lipo", "-archs", prefix / "lib/libLLVMCore.a"], text=True)
            if arch.strip() != "x86_64":
                problems.append("libLLVMCore.a must be x86_64 only.")
        except (OSError, subprocess.SubprocessError, UnicodeError):
            problems.append("lipo could not verify libLLVMCore.a.")
    play.require(not problems, " ".join(problems))
    play.require(play.compiler_prefix(prefix) == prefix, "Unexpected LLVM prefix.")


def check(play, folder, ready):
    probe, driver = play.probe, play.driver
    llvm = play.load(play.HERE / "llvm.py")
    base = probe.local(folder)
    play.require(base.is_dir() and base == Path(os.path.abspath(folder)) and
                 all(c.isalnum() or c in "/._-" for c in str(base)),
                 "Choose an existing unlinked folder without spaces, such as ~/DXMTInputs.")
    play.require(not any(os.path.lexists(base / n) for n in ("drive_c", "system.reg", "dosdevices")),
                 "Choose DXMTInputs outside Wine profiles.")
    print("Checking prepared build inputs" if ready else "Checking source archives and checkouts", flush=True)
    errors = []

    def inspect(label, action, hint):
        try:
            action()
        except (OSError, RuntimeError, ValueError, SystemExit, subprocess.SubprocessError) as exc:
            if isinstance(exc, subprocess.SubprocessError):
                detail = "The local verification command failed."
            elif isinstance(exc, OSError):
                detail = exc.strerror or "Cannot read this input."
            else:
                detail = str(exc).replace(str(base) + "/", "")
            errors.append(f"[FIX] {label}\n      {detail}\n      {hint}")
        else:
            print(f"[OK]  {label}", flush=True)

    for name in (("meson", "ninja") if ready else ("cmake", "meson", "ninja")):
        available = shutil.which(name)
        inspect(name, lambda: play.require(available, f"Missing {name} on PATH."),
                "See the prerequisites at the beginning of Inputs.md.")
        if name != "cmake" and available and not shutil.which(name, path=FINDER_PATH):
            print(f"Finder cannot find {name}. Use desk.py build in this Terminal.")

    upstream = base / "dxmt-upstream"
    inspect("dxmt-upstream", lambda: checkout(play, upstream, driver.DXMT),
            "Use the clean pinned checkout from Inputs.md step 1.")
    inspect("dxmt-upstream/" + driver.HEADERS, lambda: checkout(play, upstream / driver.HEADERS, driver.DIRECTX),
            "Initialize the DirectX headers submodule as shown in Inputs.md step 1.")
    inspect(DXC_FILE, lambda: archive(play, base / DXC_FILE, probe.DXC),
            "Use the original Windows DXC release ZIP. Leave it compressed.")
    if not ready:
        name = llvm.SOURCE + ".tar.xz"
        inspect(name, lambda: archive(play, base / name, llvm.SHA256),
                "Use the LLVM release asset from Inputs.md step 1. Leave it compressed.")
    else:
        wine = base / "grid-wine"

        def engine():
            path = wine / "engine"
            play.require(path.is_dir() and path.resolve() == path, "Missing or linked engine.")
            play.clean_engine(probe.local(path))

        inspect("grid-wine/engine", engine, "Build Wine with --lab-grid --win64-only in Inputs.md step 2.")
        inspect("grid-wine tools", lambda: wine_tools(play, wine),
                "Keep target/ and llvm/bin/ from the same Wine build.")
        inspect("llvm-local/prefix", lambda: llvm_files(play, base / "llvm-local/prefix", llvm.COMPONENTS),
                "Build LLVM with --arch x86_64 in a fresh output folder. See Inputs.md step 2.")

    if errors:
        status = "1 check needs attention." if len(errors) == 1 else f"{len(errors)} checks need attention."
        raise ValueError(status + "\n" + "\n".join(errors))
    if ready:
        print("Build inputs verified.", base, sep="\n")
    else:
        print("Both archives and Git revisions match. Continue with the Wine and LLVM builders.")


def main():
    args = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    args.add_argument("folder", type=Path, help="The input folder from Inputs.md")
    args.add_argument("--ready", action="store_true", help="Check built Wine and LLVM instead of the LLVM archive")
    opts = args.parse_args()
    if not (HERE / "play.py").is_file() or not (HERE / "desk.py").is_file():
        raise SystemExit("Use a reviewed source package with play.py and desk.py together in labs/dxmt.")
    sys.path.insert(0, str(HERE))
    import play
    play.bind(HERE.parents[1])
    play.wine.check_host()
    check(play, opts.folder, opts.ready)


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    try:
        main()
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        raise SystemExit(f"Input check stopped. {error}") from None
