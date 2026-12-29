#!/usr/bin/env python3
"""Build a private x86_64 DXMT experiment from pinned local inputs."""

import argparse
import hashlib
import io
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile


DXMT = "f9bff574266e135291e00099de2268738b1f72ce"
DIRECTX = "9df86f2341616ef1888ae59919feaa6d4fad693d"
HEADERS = "include/native/directx"
RELEASE_SHA256 = "476e59eccd974c3dc74510ea8a9d8d923684414ff1a67c3c76d919cc05eccbe3"
BRIDGE = "v0.81/x86_64-unix/winemetal.so"
BRIDGE_SHA256 = "e45f6c936ac61e241c40b86a49f1ac59706de68bb392b32d5be5b8e1ed585ca0"
BRIDGE_SIZE = 32_087_264
DLLS = ("winemetal", "dxgi", "d3d12")
PATCH_DIR = Path(__file__).resolve().parent / "patches"
WINDOWS_PATCHES = (
    "01-lab-counters", "02-allocation", "03-device-interfaces",
    "04-recovery", "05-command-memory", "06-queue-order", "07-frame-cost",
    "08-merge-clears", "09-bind-targets", "10-dispatch-groups",
    "11-output-reflection", "12-resident-attachments", "13-small-filters", "14-vertex-lead", "15-heap-lead",
    "16-filter-grid", "35-reconstruct",
)
SOURCE_PATCHES = (
    "20-air-source", "21-dxil-join", "22-dxil-texture-and-discard",
    "23-drawable-timing", "24-dxil-order", "25-varyings",
    "26-output-reflection", "27-vertex-inputs", "28-buffer-groups", "29-pixel-loops", "30-record-fields",
    "31-partial-only", "32-dynamic-exits", "33-quad-exit", "34-texture-lead",
    "36-frame-signal", "37-input-pacing", "38-direct-present", "39-sampler-detail",
    "40-shader-cache", "41-stable-grid", "42-parallel-stages", "43-frame-intervals",
    "44-allocator-reuse", "45-depth-reuse", "46-texture-layout", "47-empty-attachments",
    "48-draw-bindings",
    "49-texture-views",
    "50-buffer-views",
    "51-draw-offsets",
    "52-heap-payloads",
    "53-record-reads",
    "57-near-zero-reads",
    "58-pass-capture",
    "59-stage-store",
    "61-stall-causes",
    "65-pause-owner",
    "56-packed-color",
    "68-effect-tiles",
    "68-pass-pixels",
    "71-copy-blocks",
    "72-tile-layouts",
    "73-effect-depth",
    "75-zero-alpha",
    "77-early-discard",
    "79-narrow-outputs",
    "76-vertex-waits",
    "80-fresh-pacing",
    "81-even-starts",
    "84-quad-reuse",
    "78-depth-first",
    "82-shader-abba",
    "83-depth-count",
    "85-steady-headroom",
    "90-lasting-store",
    "91-commit-window",
    "92-drawn-clears",
)


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def git(root, *args, data=None):
    # In particular, apply patches outside any enclosing Git worktree.
    env = dict(PATH="/usr/bin:/bin", LC_ALL="C", GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL="/dev/null", GIT_OPTIONAL_LOCKS="0",
               GIT_ALLOW_PROTOCOL="", GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1",
               GIT_CEILING_DIRECTORIES=str(root.parent))
    return subprocess.check_output(
        ["/usr/bin/git", "-c", "core.fsmonitor=false", *args], cwd=root, input=data, env=env)


def regular(path):
    require(path.is_file() and not path.is_symlink(), f"Expected a regular file at {path}")


def copy_pinned(root, dest, commit):
    require(root.resolve() == root and root.is_dir(), f"Missing or linked source tree at {root}")
    require(git(root, "rev-parse", "--verify", "HEAD").decode().strip() == commit,
            f"Expected commit {commit} at {root}")
    require(not git(root, "status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none"),
            f"Dirty source tree at {root}")

    # Copy only committed regular files. Check blob identities too, even if Git
    # has been asked to assume a working file is unchanged.
    for record in git(root, "ls-tree", "-rz", commit).split(b"\0")[:-1]:
        header, name = record.decode().split("\t", 1)
        mode, kind, oid = header.split()
        if mode == "160000":
            if name == HEADERS:
                require(oid == DIRECTX, "Unexpected DirectX gitlink")
                copy_pinned(root / name, dest / name, DIRECTX)
            else:
                require(name == "external/nvapi", f"Unexpected submodule {name}")
            continue
        src, dst = root / name, dest / name
        require(kind == "blob" and mode in ("100644", "100755") and src.resolve() == src,
                f"Unexpected source entry {name}")
        regular(src)
        data = src.read_bytes()
        require(hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest() == oid,
                f"Source differs from pinned bytes at {src}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(data)
        if mode == "100755":
            dst.chmod(0o700)


def read_bridge(path):
    regular(path)
    require(path.stat().st_size == 35_092_578, "Unexpected DXMT v0.81 release size")
    release = path.read_bytes()
    require(hashlib.sha256(release).hexdigest() == RELEASE_SHA256, "Bad DXMT v0.81 release SHA-256")
    with tarfile.open(fileobj=io.BytesIO(release), mode="r:gz") as archive:
        matches = [member for member in archive if member.name == BRIDGE]
        require(len(matches) == 1, f"Expected exactly one {BRIDGE}")
        member = matches[0]
        require(member.type == tarfile.REGTYPE and member.size == BRIDGE_SIZE,
                f"Unexpected type or size for {BRIDGE}")
        with archive.extractfile(member) as stream:
            data = stream.read(BRIDGE_SIZE + 1)
    require(len(data) == BRIDGE_SIZE and hashlib.sha256(data).hexdigest() == BRIDGE_SHA256,
            "Bad winemetal.so size or SHA-256")
    return data


def apply_patch(source, path):
    regular(path)
    patch = path.read_bytes()
    # Ask Git which paths it will actually use after stripping one prefix.
    stat = git(source, "apply", "-p1", "--numstat", "--summary", "-z", "-", data=patch)
    *entries, summary = stat.split(b"\0")
    require(entries and not summary, f"Expected edits to existing files only in {path}")
    for entry in entries:
        added, removed, name = entry.split(b"\t", 2)
        require(added.isdigit() and removed.isdigit() and
                re.fullmatch(rb"(?:src|include)/(?:[\w+-][\w+.-]*/)*[\w+-][\w+.-]*", name) and
                not name.lower().startswith(HEADERS.encode() + b"/"), f"Invalid patch target {name!r}")
        regular(source / name.decode())
    git(source, "apply", "-p1", "-", data=patch)
    print("Applied", path.name, hashlib.sha256(patch).hexdigest(), flush=True)


def apply_series(source, *, from_source):
    for name in WINDOWS_PATCHES + (SOURCE_PATCHES if from_source else ()):
        apply_patch(source, PATCH_DIR / (name + ".patch"))
    if from_source:
        # Only these local headers and one build step are new. Keep the patch parser restricted
        # to edits of existing files and never replace an upstream file here.
        for name, folder in (("present_lead.hpp", "src/d3d12"), ("shader_cache.hpp", "src/d3d12"),
                             ("stage_store.h", "src/winemetal/unix"), ("converter_id.py", "src/winemetal/unix"), ("narrow_varyings.hpp", "src/airconv/transforms"),
                             ("depth_first.hpp", "src/airconv/transforms"),
                             ("count_pixels.hpp", "src/airconv/transforms"),
                             ("quad_corners.hpp", "src/airconv/transforms"),
                             ("commit_window.hpp", "src/d3d12")):
            header = PATCH_DIR.parent / name
            regular(header)
            with (source / folder / name).open("xb") as dst:
                dst.write(header.read_bytes())


def runtime_msl(source, bundled_bridge):
    def replace(name, old, new):
        path = source / name
        text = path.read_text(encoding="utf-8")
        require(text.count(old) == 1, f"Expected one match in {name} for {old!r}")
        path.write_text(text.replace(old, new), encoding="utf-8")

    if bundled_bridge:
        replace("src/airconv/meson.build", "  subdir('darwin')", "  # Converter supplied by winemetal.so.")
        replace("src/winemetal/meson.build", "  subdir('unix')", "  # Use the upstream v0.81 Unix bridge.")
    replace("meson.build", "command: ['git', 'describe', '--always']",
            f"command: ['echo', '{DXMT[:7]}+runtime-msl']")

    folder = source / "src/dxmt"
    metal = (folder / "dxmt_command.metal").read_text(encoding="utf-8")
    constants = (folder / "dxmt_command_constants.hpp").read_text(encoding="utf-8")
    include = '#include "dxmt_command_constants.hpp"'
    require(metal.count(include) == 1 and constants.count("#pragma once") == 1,
            "Unexpected shader includes")
    # Keep the original copyright header verbatim outside the ASCII string
    # passed to the bridge via NSASCIIStringEncoding.
    notice, end, body = metal.replace(include, constants.replace("#pragma once", "")).partition("*/")
    require(notice.startswith("/*") and end and body.isascii() and ')DXMT"' not in body
            and "\0" not in body, "Unexpected MSL source")
    header = notice + end + '\nconstexpr char dxmt_command[] = R"DXMT(' + body + ')DXMT";\n'
    (folder / "dxmt_command.h").write_text(header, encoding="utf-8")
    replace("src/dxmt/dxmt_command.cpp", "device.newLibrary(dxmt_command, dxmt_command_len, error)",
            "device.newLibraryWithSource(dxmt_command, error)")
    script = (folder / "meson.build").read_text(encoding="utf-8")
    start = script.index("dxmt_shaders = [")
    stop = script.index("dxmt_lib = ", start)
    replace("src/dxmt/meson.build", script[start:stop], "dxmt_shaders_header = files('dxmt_command.h')\n\n")


def build(out, wine, jobs, llvm, companion=False):
    source, obj = out / "experiment", out / "obj"
    subprocess.run(["meson", "setup", obj, source, "--cross-file", source / "build-win64.txt",
                    "--prefix", out / "install", "--buildtype=release", "--wrap-mode=nodownload",
                    f"-Dwine_build_path={wine}", "-Dwine_builtin_dll=true", "-Denable_d3d12=true",
                    "-Db_ndebug=true", *([f"-Dnative_llvm_path={llvm}"] if llvm else [])], check=True, cwd=out)
    modules = DLLS + ("d3d11",) if companion else DLLS
    targets = [f"src/{dll}/{dll}.dll" for dll in modules]
    bridge = "src/winemetal/unix/winemetal.so"
    subprocess.run(["ninja", "-C", obj, "-j", str(jobs), *(t + ".postproc" for t in targets),
                    *([bridge] if llvm else [])],
                   check=True, cwd=out)
    for target in targets:
        regular(obj / target)
        with (obj / target).open("rb") as dll:
            require(b"Wine builtin DLL\0" in dll.read(128), f"Wine postprocessing missing for {target}")
        print(obj / target)
    if llvm:
        regular(obj / bridge)
        # An old name on a new converter would hand out shaders of the old one.
        subprocess.run([sys.executable, "-IB", source / "src/winemetal/unix/converter_id.py", "--check", obj], check=True)
        so = out / "winemetal.so"
        shutil.copy2(obj / bridge, so)
        subprocess.run(["/usr/bin/codesign", "-s", "-", "--timestamp=none", so], check=True)
        subprocess.run(["/usr/bin/codesign", "--verify", "--strict", so], check=True)
        print("--bridge-sha256", hashlib.sha256(so.read_bytes()).hexdigest())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upstream", type=Path, required=True, help="Clean DXMT Git worktree")
    kind = parser.add_mutually_exclusive_group(required=True)
    kind.add_argument("--llvm", type=Path, help="x86_64 LLVM 15.0.7 prefix for the editable shader compiler")
    kind.add_argument("--release-tar", type=Path, help="Reference only. Original dxmt-v0.81.tar.gz")
    parser.add_argument("--wine-build", type=Path, help="Wine build directory with tools/winebuild/winebuild")
    parser.add_argument("--output", type=Path, required=True, help="New directory to create")
    parser.add_argument("--patch", type=Path, action="append", default=[], help="Reviewed text diff, repeat in order")
    parser.add_argument("--jobs", type=int, default=min(8, os.cpu_count() or 1))
    parser.add_argument("--companion", action="store_true", help="Also build the matching Wine D3D11 DLL for companion apps")
    parser.add_argument("--prepare-only", action="store_true", help="Skip Meson and Ninja")
    args = parser.parse_args()
    require(args.jobs > 0, "Use a positive job count")
    require(not args.upstream.is_symlink(), "Expected a real upstream directory")
    upstream = args.upstream.resolve(strict=True)
    require(not args.output.is_symlink() and not args.output.exists(), "Use a new output directory")
    out = args.output.resolve()
    require(upstream not in out.parents, "Choose an output outside the DXMT tree")
    if not args.prepare_only:
        require(args.wine_build, "A build requires --wine-build")
        wine = args.wine_build.resolve(strict=True)
        require(wine not in out.parents, "Choose an output outside the Wine build")
        tool = wine / "tools/winebuild/winebuild"
        require(tool.is_file() and os.access(tool, os.X_OK), f"Expected executable {tool}")

    llvm = args.llvm.resolve(strict=True) if args.llvm else None
    if llvm:
        config = llvm / "include/llvm/Config/llvm-config.h"
        regular(config)
        require('#define LLVM_VERSION_STRING "15.0.7"' in config.read_text().splitlines(), "Expected LLVM 15.0.7")
        regular(llvm / "lib/libLLVMCore.a")
        require(llvm not in out.parents, "Choose an output outside the compiler prefix")
    bridge = read_bridge(args.release_tar) if args.release_tar else None
    out.mkdir(mode=0o700, parents=True)
    source = out / "experiment"
    copy_pinned(upstream, source, DXMT)
    apply_series(source, from_source=llvm is not None)
    for patch in args.patch:
        apply_patch(source, patch)
    runtime_msl(source, bundled_bridge=bridge is not None)
    if bridge:
        (out / "winemetal.so").write_bytes(bridge)
    print("Prepared", out, flush=True)
    if not args.prepare_only:
        build(out, wine, args.jobs, llvm, args.companion)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (OSError, ValueError, tarfile.TarError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error)) from None
