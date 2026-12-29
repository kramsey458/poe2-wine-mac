#!/usr/bin/env python3
"""Incremental DXMT experiments. Keep a private compiler workspace and publish fresh test-only snapshots."""
import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import build as driver


def require(ok, message):
    if not ok:
        raise ValueError(message)


def regular(path):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, f"Expected an unlinked file at {path}")
    return info


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(256 << 10), b""):
            h.update(block)
    return h.hexdigest()


def check_dir(path):
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077
            and path.resolve(strict=True) == path, f"Use an owned, private working directory at {path}")


@contextmanager
def exclusive(root, *, shared=False):
    # A killed process automatically releases the lock. There is no stale PID file.
    if not os.path.lexists(root):
        root.mkdir(mode=0o700, exist_ok=True)
    check_dir(root)
    fd = os.open(root, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    try:
        try:
            fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("A build or measurement already owns this workspace.") from None
        yield fd
    finally:
        os.close(fd)


def inventory(source):
    files = {}
    for base, folders, names in os.walk(source, onerror=fail_walk):
        for d in folders:
            path = Path(base) / d
            require(not path.is_symlink(), f"Linked directory at {path}")
        for name in names:
            path = Path(base) / name
            regular(path)
            files[str(path.relative_to(source))] = digest(path)
    return files


def fail_walk(error):
    raise error


def canonical(data):
    return (json.dumps(data, sort_keys=True, separators=(",", ":")) + "\n").encode()


def install(path, data):
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def refresh(fresh, source, expected, known):
    # The cache belongs only to this script. Never overwrite local source edits.
    actual = inventory(source)
    require(actual == known, "The working source changed. Preserve it and choose a fresh workspace.")
    require(actual.keys() == expected.keys(), "Source layout changed. Choose a fresh workspace.")
    changes = sorted(name for name in expected if expected[name] != actual[name])
    for name in changes:
        require(name.startswith(("src/", "include/")) and
                Path(name).suffix in (".c", ".cc", ".cpp", ".h", ".hpp", ".inl", ".m", ".mm", ".metal"),
                f"Build inputs changed at {name}. Choose a fresh workspace.")
    for name in changes:
        dst = source / name
        before = regular(dst).st_mtime_ns
        install(dst, (fresh / name).read_bytes())
        require(regular(dst).st_mtime_ns > before, "Non-monotonic source timestamps. Recreate the workspace.")
    return changes


def identity(llvm, wine):
    # Capture the drivers selected by the cross file and Meson's native build.
    # A wrapper may be the same executable under several names.
    seen, tools = {}, {}

    def note(name, path):
        real = path.resolve(strict=True)
        if real not in seen:
            seen[real] = digest(real)
        tools[name] = [str(path), str(real), seen[real]]

    for name in ("meson", "ninja", "cc", "c++", "clang", "clang++", "ar", "ld", "ld.lld",
                 *("x86_64-w64-mingw32-" + t for t in ("gcc", "g++", "clang", "clang++", "ar", "strip", "windres"))):
        path = shutil.which(name)
        require(path or name not in ("meson", "ninja", "cc", "c++"), f"Missing {name}")
        if path:
            note(name, Path(path))
    if shutil.which("xcrun") == "/usr/bin/xcrun":
        for option in (["--find", "clang"], ["--show-sdk-path"]):
            item = Path(subprocess.check_output(["/usr/bin/xcrun", *option], text=True).strip())
            note("xcrun:" + option[-1], item if option[-1] == "clang" else item / "SDKSettings.json")
    for path in (Path(__file__), HERE / "build.py", wine / "tools/winebuild/winebuild",
                 llvm / "include/llvm/Config/llvm-config.h", *sorted((llvm / "lib").glob("libLLVM*.a"))):
        driver.regular(path)
        note(str(path), path)
    env = {name: os.environ.get(name) for name in (
        "PATH", "CC", "CXX", "LD", "AR", "CC_FOR_BUILD", "CXX_FOR_BUILD", "CFLAGS", "CXXFLAGS",
        "OBJCFLAGS", "OBJCXXFLAGS", "CPATH", "CPLUS_INCLUDE_PATH", "LDFLAGS", "LIBRARY_PATH",
        "DEVELOPER_DIR", "SDKROOT", "MACOSX_DEPLOYMENT_TARGET")}
    for name in driver.WINDOWS_PATCHES + driver.SOURCE_PATCHES:
        path = driver.PATCH_DIR / (name + ".patch")
        driver.regular(path)
        note(name, path)
    for name in ("present_lead.hpp", "shader_cache.hpp", "stage_store.h", "converter_id.py", "narrow_varyings.hpp", "quad_corners.hpp", "depth_first.hpp", "count_pixels.hpp", "commit_window.hpp"):
        note(name, HERE / name)
    return dict(version=3, dxmt=driver.DXMT, headers=driver.DIRECTX, tools=tools, env=env)


def build_state(cache):
    # Ninja uses timestamps as well as content. A partial, touched or linked
    # object is never the starting point for a new experiment.
    objects = cache / "obj"
    check_dir(objects)
    entries = inventory(objects)
    state = {name: (digest_, regular(objects / name).st_mtime_ns) for name, digest_ in entries.items()}
    bridge = cache / "winemetal.so"
    regular(bridge)
    state["../winemetal.so"] = digest(bridge)
    return hashlib.sha256(canonical(state)).hexdigest()


def export(cache, output, report):
    targets = [f"obj/src/{dll}/{dll}.dll" for dll in (*driver.DLLS, "d3d11")] + ["winemetal.so"]
    with tempfile.TemporaryDirectory(dir=output.parent) as scratch:
        target = Path(scratch) / "trial"
        for name in targets:
            src = cache / name
            regular(src)
            dst = target / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            report["files"][name] = digest(dst)
            require(report["files"][name] == digest(src), f"Changed binary {src}")
        (target / "trial.json").write_bytes(canonical(report))
        require(not os.path.lexists(output), "Output appeared during build.")
        # Temporary directory and destination share a filesystem.
        target.rename(output)


def build(root, args):
    start = time.monotonic()
    output = args.output.absolute()
    llvm, wine, upstream = [x.resolve(strict=True) for x in (args.llvm, args.wine_build, args.upstream)]
    require(not os.path.lexists(output) and output.parent.resolve(strict=True) == output.parent,
            "Choose a fresh output on a local path.")
    for item in (root, output):
        require(all(p not in item.parents for p in (upstream, llvm, wine, HERE)),
                "Keep all outputs outside their inputs.")
    require(root != output and root not in output.parents, "Choose an output outside the build cache.")
    require(1 <= args.jobs <= 32, "Use between 1 and 32 jobs.")
    driver.regular(llvm / "lib/libLLVMCore.a")
    require('#define LLVM_VERSION_STRING "15.0.7"' in
            (llvm / "include/llvm/Config/llvm-config.h").read_text().splitlines(), "Expected LLVM 15.0.7")
    config = identity(llvm, wine)
    cache = root / "driver"
    baseline = root / "baseline"
    marker = root / "sources.json"
    cold = not os.path.lexists(cache)
    if cold:
        require(not os.path.lexists(marker) and not os.path.lexists(baseline),
                "Incomplete cache. Choose a new workspace.")
    else:
        check_dir(cache)
        check_dir(cache / "experiment")
        check_dir(baseline)
        require(os.path.lexists(marker), "Previous compile did not finish. Use a fresh workspace.")
        regular(marker)
        prior = json.loads(marker.read_bytes())
        require(prior["config"] == config, "Toolchain changed. Use a new workspace.")
        require(build_state(cache) == prior["objects"], "Compiler output changed. Choose a fresh workspace.")
    with tempfile.TemporaryDirectory(dir=root) as scratch:
        prepared = Path(scratch) / "next"
        # Keep the expensive fixed patch series separate from each trial.
        # Revalidate the upstream revision and bytes even on a warm build.
        prepared.mkdir(mode=0o700)
        checkout = Path(scratch) / "upstream"
        driver.copy_pinned(upstream, checkout, driver.DXMT)
        if cold:
            driver.apply_series(checkout, from_source=True)
            checkout.rename(baseline)
        base_digest = hashlib.sha256(canonical(inventory(baseline))).hexdigest()
        require(cold or prior["baseline"] == base_digest, "Patched baseline changed. Use a new workspace.")
        source = prepared / "experiment"
        shutil.copytree(baseline, source)
        for patch in args.patch:
            driver.apply_patch(source, patch.absolute())
        driver.runtime_msl(source, bundled_bridge=False)
        files = inventory(source)
        require(files, "Expected a prepared source tree.")
        if cold:
            prepared.rename(cache)
            changes = list(files)
        else:
            # No partially updated workspace can be accepted after a failed build.
            marker.unlink()
            changes = refresh(source, cache / "experiment", files, prior["files"])
            (cache / "winemetal.so").unlink()
    prepared_at = time.monotonic()
    # Meson retains its graph on repeated setup with the same toolchain. Ninja
    # follows the actual C/C++ dependencies and runs Wine's postprocessing.
    driver.build(cache, wine, args.jobs, llvm, companion=True)
    built_at = time.monotonic()
    require(inventory(cache / "experiment") == files, "Source changed during compilation.")
    require(identity(llvm, wine) == config, "Toolchain changed during compilation.")
    state = build_state(cache)
    install(marker, canonical(dict(files=files, config=config, objects=state, baseline=base_digest)))
    report = dict(cold=cold, changed=len(changes), source=hashlib.sha256(canonical(files)).hexdigest(),
                  prepare_s=round(prepared_at-start, 3), compile_s=round(built_at-prepared_at, 3), files={})
    export(cache, output, report)
    print("DXMT cycle", json.dumps({k: v for k, v in report.items() if k != "files"}, sort_keys=True),
          f"total_s={time.monotonic()-start:.3f}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--lane", type=Path, help="Shared build/measurement lock, defaults to a sibling of the workspace")
    actions = parser.add_subparsers(dest="action", required=True)
    p = actions.add_parser("build", allow_abbrev=False)
    for field in ("upstream", "llvm", "wine-build", "output"):
        p.add_argument("--" + field, type=Path, required=True)
    p.add_argument("--patch", type=Path, action="append", default=[])
    p.add_argument("--jobs", type=int, default=min(os.cpu_count() or 4, 8))
    p = actions.add_parser("measure", allow_abbrev=False)
    p.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    root = args.workspace.absolute()
    lane = args.lane.absolute() if args.lane else root.parent / ".dxmt-lane"
    require(lane != root and root not in lane.parents, "Use a separate lane outside the workspace.")
    with exclusive(lane, shared=args.action == "build") as group_fd, exclusive(root) as work_fd:
        if args.action == "build":
            build(root, args)
        else:
            cmd = args.command[1:] if args.command[:1] == ["--"] else args.command
            require(cmd, "Pass a foreground test command after --.")
            subprocess.run(cmd, check=True, pass_fds=(group_fd, work_fd))


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"DXMT iteration stopped. {exc}") from None
