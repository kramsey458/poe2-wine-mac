#!/usr/bin/env python3
"""Screen a renderer change without a game, network connection or Wine prefix."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

HERE = Path(__file__).resolve().parent
# Fixed, reviewable CPU-only input list. Never enumerate a checkout for export.
FILES = ("quick.py", "IterationCheck.py", "iterate.py", "TraceCheck.py", "present.py",
         "report.py", "run.py", "present_lead.hpp", "tests/present_lead.cpp", "tests/fresh_pacing.cpp")
INDEX = ('BackbufferSizeMatched', 'HDRPQ', 'WithHDRMetadata', 'BackbufferIsSRGB',
         'BackbufferIsMS', 'GammaEnabled', 'Reconstruct', 'Linear', 'Stable')


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def shader(tree):
    d = tree / 'src/dxmt'
    hdr = (d / 'dxmt_command.h').read_text()
    metal = (d / 'dxmt_command.metal').read_text()
    constants = (d / 'dxmt_command_constants.hpp').read_text()
    use = (d / 'dxmt_command.cpp').read_text()
    presenter = (d / 'dxmt_presenter.cpp').read_text()
    # Never include or compile C++ from the candidate. Only the raw MSL body is passed to Metal.
    require('#include "dxmt_command.h"' in use and
            re.search(r'newLibraryWithSource\(\s*dxmt_command\s*,', use), 'unsupported_library_source')
    match = re.fullmatch(r'\s*(?:/\*.*?\*/\s*)?constexpr char dxmt_command\[\] = R"DXMT\((.*?)\)DXMT";\s*',
                         hdr, re.S)
    require(match and hdr.count(')DXMT"') == 1, 'unsupported_embedded_header')
    msl = match[1]
    expanded = re.sub(r'^\s*/\*.*?\*/', '', metal, count=1, flags=re.S).replace(
        '#include "dxmt_command_constants.hpp"', constants.replace('#pragma once', ''))
    require(expanded.strip() == msl.strip(), 'metal_header_out_of_sync')
    defs = dict(re.findall(r'kPresentFCIndex_(\w+)\s*=\s*(0x[0-9a-fA-F]+)', msl))
    count = len(defs)
    require(count == len(INDEX) and all(int(defs.get(name, '0'), 16) == 256+i
            for i, name in enumerate(INDEX[:count])), 'unsupported_constants')
    require(all(f'function_constant(kPresentFCIndex_{s})' in msl and
                f'kPresentFCIndex_{s}' in presenter for s in defs), 'unbound_constant')
    require(f'WMTFunctionConstant constants[{count}]' in presenter and
            'newFunction("vs_present_quad")' in presenter and
            'newFunctionWithConstants("fs_present_quad"' in presenter, 'unsupported_presenter')
    return msl


def bundle(dst):
    inputs = {}
    for name in FILES:
        path = HERE / name
        require(path.resolve(strict=True) == path and path.is_file() and path.stat().st_size < 256 * 1024,
                f"Invalid source input {name}")
        inputs[name] = path.read_bytes()
    with ZipFile(dst, 'x') as z:
        for name, contents in inputs.items():
            z.writestr(ZipInfo(name), contents, compress_type=ZIP_DEFLATED)
    return dict(files=len(inputs), bytes=dst.stat().st_size, sha256=hashlib.sha256(dst.read_bytes()).hexdigest())


def compile_test(work, label, files, flags):
    # Reuse a verified executable, rebuilding when sources or tools change.
    env = dict(PATH="/usr/bin:/bin:/usr/sbin:/sbin", HOME=str(work), TMPDIR=str(work) + "/",
               CLANG_MODULE_CACHE_PATH=str(work / "modules"))
    args = ["/usr/bin/clang++", "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", *flags]
    h = hashlib.sha256(repr((args, os.uname().release, os.uname().machine)).encode())
    for cmd in ([args[0], "--version"], ["/usr/bin/xcrun", "--show-sdk-path"]):
        h.update(subprocess.check_output(cmd, env=env))
    for path in files:
        h.update(hashlib.sha256(path.read_bytes()).digest())
    exe = work / (label + "-" + h.hexdigest()[:24])
    stamp = exe.with_suffix(".sha256")
    def local(path):
        if not os.path.lexists(path):
            return False
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "Unexpected entry in compiler cache")
        return True
    if local(exe) and local(stamp) and hashlib.sha256(exe.read_bytes()).hexdigest() == stamp.read_text():
        return exe
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        out = Path(tmp) / label
        subprocess.run([*args, files[0], "-o", out], cwd=work, check=True, env=env, timeout=90)
        proof = Path(tmp) / "proof"
        proof.write_text(hashlib.sha256(out.read_bytes()).hexdigest())
        out.replace(exe)
        proof.replace(stamp)
    return exe


def run(args):
    if args.export:
        return bundle(args.export)
    cache = Path(os.path.abspath(args.cache))
    require(args.cache.resolve() == cache, "Choose a local cache path without symlinks.")
    cache.mkdir(mode=0o700, exist_ok=True)
    info = cache.lstat()
    require(cache.resolve() == cache and stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
            and not info.st_mode & 0o077, "Choose a private, unlinked cache.")
    require(shutil.disk_usage(cache).free >= 640 * 1024**2, "Leave at least 640 MiB free.")
    result = {}
    for name in ("IterationCheck", "TraceCheck"):
        process = subprocess.run([sys.executable, "-ISB", HERE / (name + ".py")], cwd=cache,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=30)
        match = re.search(r"Ran (\d+) tests?\b", process.stdout)
        if process.returncode or not match or int(match[1]) < 1:
            raise ValueError(process.stdout[-1600:] or f"No result for {name}")
        result[name] = int(match[1])
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        folder = Path(tmp)
        (folder / "tests").mkdir()
        header = folder / "present_lead.hpp"
        shutil.copyfile(args.tree / "src/d3d12/present_lead.hpp" if args.tree else HERE / header.name, header)
        for name, key in (("present_lead", "pacing"), ("fresh_pacing", "fresh pacing")):
            source = folder / "tests" / (name + ".cpp")
            shutil.copyfile(HERE / "tests" / source.name, source)
            exe = compile_test(cache, name, [source, header], ["-fsanitize=undefined", "-fno-sanitize-recover=all"])
            proof = subprocess.check_output([exe], text=True, cwd=folder, timeout=30).strip().splitlines()[-1]
            require(proof.startswith("PASS "), "Clock tests did not complete")
            result[key] = proof
    if args.tree:
        code = shader(args.tree)
        if args.negative:
            require(code.count('dxmt_reconstruct(source, input.uv)') == 1, 'negative_injection_unavailable')
            code = code.replace('dxmt_reconstruct(source, input.uv)', 'source.sample(present_fallback_sampler, input.uv)')
        exe = compile_test(cache, "motion", [HERE / "native" / name for name in ("motion.mm", "motion.inc", "detail.inc")],
                           ["-fobjc-arc", "-framework", "Metal", "-framework", "Foundation"])
        run = subprocess.run([exe], cwd=cache, input=code.encode(), stdout=subprocess.PIPE, timeout=30)
        require(run.returncode in (0, 1) and run.stdout, "Metal check did not complete")
        result["motion"] = json.loads(run.stdout)
        result["motion"]["msl"] = hashlib.sha256(code.encode()).hexdigest()
        require(result["motion"]["ok"] is (run.returncode == 0), "Inconsistent motion result")
        if args.negative:
            require(run.returncode == 1 and not result["motion"]["beats_linear"], "Negative control escaped")
            result["negative"] = True
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--cache", type=Path, default=Path.home() / ".poe2-quick", help="Local native compiler cache")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--tree", type=Path, help="Prepared experiment tree. Adds a real offscreen Metal pass.")
    group.add_argument("--export", type=Path, help="Create a small CPU-only source ZIP for a second Mac")
    p.add_argument("--negative", action="store_true", help="Replace reconstruction in memory, expect failure")
    args = p.parse_args()
    if args.negative and not args.tree:
        p.error("--negative needs --tree")
    start = time.monotonic()
    result = run(args)
    result["elapsed_ms"] = round((time.monotonic() - start) * 1000)
    print(json.dumps(result, separators=(",", ":")))
    return 0 if result.get("motion", {}).get("ok", True) else 1


if __name__ == "__main__":
    os.umask(0o077)
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
        print(f"Quick check stopped. {e}", file=sys.stderr)
        sys.exit(2)
