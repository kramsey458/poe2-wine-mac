#!/usr/bin/env python3
"""Build the lab shader translator for Apple silicon and draw original fixtures on Metal."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import runpy
import subprocess

HERE = Path(__file__).resolve().parent
DXMT = runpy.run_path(str(HERE / "build.py"))
LLVM = runpy.run_path(str(HERE / "llvm.py"))
require = DXMT["require"]
PARSER = "DXBCUtils BlobContainer ShaderBinary".split()
AIR = """
airconv_context air_type air_signature dxbc_binding_sm50 dxbc_binding_rootsig
dxbc_converter dxbc_converter_gs dxbc_converter_ts dxbc_converter_basicblock
dxbc_converter_cfg dxbc_instructions dxbc_signature dxil_converter dxil_metadata
dxil_metadata_reader metallib_writer nt/air_builder nt/air_vertex_puller
nt/dxbc_converter_base nt/dxbc_io_helper nt/dxil_converter_base
transforms/lower_16bit_texread transforms/simdgroup_implicit_membarrier
""".split()
FIXTURES = {
    "bounds": ("tests/bounds.hlsl", "TEST_RS", []),
    "sparse": ("tests/bounds.hlsl", "TEST_RS", ["-DSPARSE=1"]),
    "layer": ("native/layer.hlsl", "LAYER_RS", []),
    "strict": ("native/layer.hlsl", "LAYER_RS", ["-Gis"]),
    "records": ("native/layer.hlsl", "LAYER_RS", ["-DRECORDS=1"]),
    "records-strict": ("native/layer.hlsl", "LAYER_RS", ["-DRECORDS=1", "-Gis"]),
    "stress": ("native/stress.hlsl", "STRESS_RS", []),
    "loop": ("native/stress.hlsl", "STRESS_RS", []),
    "loop-strict": ("native/stress.hlsl", "STRESS_RS", ["-Gis"]),
    "loop-eight": ("native/stress.hlsl", "STRESS_RS", ["-DMIN_TRIPS=1u"]),
    "loop-nine": ("native/stress.hlsl", "STRESS_RS", ["-DMIN_TRIPS=2u"]),
    "loop-varying": ("native/stress.hlsl", "STRESS_RS", ["-DVARYING_TRIPS=1"]),
    "loop-fixed": ("native/stress.hlsl", "STRESS_RS", ["-DFIXED_TRIPS=1"]),
    "loop-even": ("native/stress.hlsl", "STRESS_RS", ["-DEVEN_TRIPS=1"]),
    "quad": ("native/layer.hlsl", "LAYER_RS", []),
    "quad-strict": ("native/layer.hlsl", "LAYER_RS", ["-Gis"]),
    "quad-records": ("native/layer.hlsl", "LAYER_RS", ["-DRECORDS=1"]),
    "quad-loop": ("native/stress.hlsl", "STRESS_RS", []),
    "edges": ("native/edges.hlsl", "EDGE_RS", []),
    "wave": ("native/edges.hlsl", "EDGE_RS", ["-DWAVE=1"]),
    "early": ("native/edges.hlsl", "EDGE_RS", ["-DEARLY=1"]),
    "depth": ("native/edges.hlsl", "EDGE_RS", ["-DDEPTH=1"]),
    "whole": ("native/layer.hlsl", "LAYER_RS", ["-DRECORDS=1"]),
    "whole-strict": ("native/layer.hlsl", "LAYER_RS", ["-DRECORDS=1", "-Gis"]),
    "rows": ("tests/rows.hlsl", "ROWS_RS", []),
    "short": ("native/layer.hlsl", "LAYER_RS", []),
    "overlap": ("native/ember.hlsl", "EMBER_RS", []),
    "overlap-strict": ("native/ember.hlsl", "EMBER_RS", ["-Gis"]),
    "near": ("native/layer.hlsl", "LAYER_RS", ["-DRECORDS=1"]),
    "near-strict": ("native/layer.hlsl", "LAYER_RS", ["-DRECORDS=1", "-Gis"]),
    "near-short": ("native/layer.hlsl", "LAYER_RS", []),
    "near-loop": ("native/stress.hlsl", "STRESS_RS", []),
    "forward": ("native/forward.hlsl", "FORWARD_RS", []),
    "forward-strict": ("native/forward.hlsl", "FORWARD_RS", ["-Gis"]),
    "forward-dynamic": ("native/forward.hlsl", "FORWARD_RS", ["-DDYNAMIC=1"]),
    "faded": ("native/ember.hlsl", "EMBER_RS", ["-DFADED=1"]),
    "faded-strict": ("native/ember.hlsl", "EMBER_RS", ["-DFADED=1", "-Gis"]),
    "faded-depth": ("native/ember.hlsl", "EMBER_RS", ["-DFADED=1", "-DDEEP=1"]),
    # Shaders that zero alpha must leave alone.
    "faded-solid": ("native/ember.hlsl", "EMBER_RS", ["-DFADED=1", "-DSOLID=1"]),
    "faded-late": ("native/ember.hlsl", "EMBER_RS", ["-DFADED=1", "-DLATE=1"]),
    "faded-moves": ("native/ember.hlsl", "EMBER_RS", ["-DFADED=1", "-DMOVES=1"]),
    "faded-skips": ("native/ember.hlsl", "EMBER_RS", ["-DFADED=1", "-DSKIPS=1"]),
    "faded-early": ("native/ember.hlsl", "EMBER_RS", ["-DFADED=1", "-DEARLY=1"]),
    "faded-wave": ("native/ember.hlsl", "EMBER_RS", ["-DFADED=1", "-DWAVE=1"]),
    "faded-write": ("native/ember.hlsl", "EMBER_WRITE_RS", ["-DFADED=1", "-DWRITES=1"]),
    "factor": ("native/factor.hlsl", "FACTOR_RS", []),
    "factor-strict": ("native/factor.hlsl", "FACTOR_RS", ["-Gis"]),
    "factor-either": ("native/factor.hlsl", "FACTOR_RS", ["-DEITHER=1"]),
    "factor-zero": ("native/factor.hlsl", "FACTOR_RS", ["-DZERO=1"]),
    "factor-depth": ("native/factor.hlsl", "FACTOR_RS", ["-DDEPTH=1"]),
    **{f"factor-{n}": ("native/factor.hlsl", "FACTOR_RS", [f"-D{n.upper()}=1"])
       for n in ("late", "flat", "wide", "write", "quad", "inverted", "early")},
    # Shader model 6.2 reads records with raw loads, which no option may change.
    "overlap-raw": ("native/ember.hlsl", "EMBER_RS", []),
    "forward-raw": ("native/forward.hlsl", "FORWARD_RS", []),
}


def arm(path, env):
    result = subprocess.check_output(["/usr/bin/lipo", "-archs", path], env=env, text=True)
    require("arm64" in result.split(), f"Expected arm64 at {path}")


def compile_metal(root, prefix, output, jobs, env, cache=None):
    archives = [prefix / "lib" / f"lib{name}.a" for name in LLVM["COMPONENTS"]]
    config = prefix / "include/llvm/Config/llvm-config.h"
    require('#define LLVM_VERSION_STRING "15.0.7"' in config.read_text().splitlines(),
            "Expected LLVM 15.0.7")
    for lib in archives:
        arm(lib, env)
    common = ["/usr/bin/clang++", "-arch", "arm64", "-std=c++20", "-O3", "-fblocks", "-DNDEBUG",
              "-Wno-extern-c-compat", "-Wno-ignored-attributes", "-Wno-unknown-attributes",
              "-I", root / "include", "-I", root / "libs", "-I", prefix / "include",
              "-I", root / "include/native/windows", "-I", root / "include/native/directx"]

    def flags_for(file):
        return [] if file.stem in PARSER else [
            "-fno-exceptions", "-funwind-tables", "-fno-rtti", "-D_FILE_OFFSET_BITS=64",
            "-D__STDC_CONSTANT_MACROS", "-D__STDC_FORMAT_MACROS", "-D__STDC_LIMIT_MACROS"]

    def build(file):
        path = output / (file.stem + ".o")
        flags = flags_for(file)
        # Keep diagnostics from the pinned upstream headers in one file per TU.
        log = path.with_suffix(".log")
        with log.open("w") as stream:
            result = subprocess.run([*common, *flags, "-c", file, "-o", path],
                                    stderr=stream, cwd=output, env=env)
        require(result.returncode == 0, f"Compiler error in {file.name}, see {log}")
        return path

    sources = [root / "libs/DXBCParser" / f"{name}.cpp" for name in PARSER]
    sources += [root / "src/airconv" / f"{name}.cpp" for name in AIR]
    if cache is None:
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            objects = list(pool.map(build, sources))
    else:
        helper = runpy.run_path(str(HERE / "native_objects.py"))
        units = [(file, [*common, *flags_for(file)]) for file in sources]
        objects, rebuilt = helper["build"](cache, output, prefix, units, env, jobs)
        print(f"Translator recompiled {len(rebuilt)} of {len(objects)} objects", flush=True)
    exe = output / "material"
    subprocess.run(["/usr/bin/clang++", "-arch", "arm64", "-fobjc-arc", "-std=c++20", "-O2",
                    "-Wall", "-Wextra", "-Wno-ignored-attributes", "-Wno-unknown-attributes",
                    "-I", root / "src/airconv", "-I", prefix / "include", HERE / "native/material.mm",
                    *objects, *archives, "-framework", "Foundation", "-framework", "Metal",
                    "-lz", "-o", exe], check=True, cwd=output, env=env)
    arm(exe, env)
    return exe


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--upstream", type=Path, required=True, help="Pinned local DXMT checkout")
    p.add_argument("--llvm", type=Path, required=True, help="LLVM prefix built with --arch arm64")
    p.add_argument("--dxc", type=Path, required=True, help="Trusted local native DXC executable")
    p.add_argument("--output", type=Path, required=True, help="New directory for isolated local builds")
    p.add_argument("--object-cache", type=Path, help="Private trusted cache outside inputs and output")
    p.add_argument("--jobs", type=int, default=5)
    p.add_argument("--fixture", choices=FIXTURES, action="append",
                   help="Run only this fixture. Repeat for a focused edit cycle.")
    p.add_argument("--time", action="store_true", help="Measure GPU time after checking the pixels")
    args = p.parse_args()
    names = list(dict.fromkeys(args.fixture)) if args.fixture else list(FIXTURES)
    require(os.uname().machine == "arm64", "Run from a native Apple silicon shell")
    require(1 <= args.jobs <= 32, "Choose 1 to 32 compiler jobs")
    dxc, prefix, upstream = (path.resolve(strict=True) for path in (args.dxc, args.llvm, args.upstream))
    output = args.output.resolve()
    require(not args.output.is_symlink() and not output.exists(), "Choose a new output directory")
    require(upstream not in output.parents and prefix not in output.parents, "Keep build inputs separate")
    env = dict(PATH="/usr/bin:/bin:/usr/sbin:/sbin", HOME=os.environ["HOME"], LC_ALL="C",
               MACOSX_DEPLOYMENT_TARGET="26.0", CLANG_MODULE_CACHE_PATH=str(output / "modules"))
    if args.object_cache is not None:
        helper = runpy.run_path(str(HERE / "native_objects.py"))
        args.object_cache = helper["cache_path"](args.object_cache, output, prefix, upstream, HERE, dxc)
    arm(dxc, env)
    output.mkdir(mode=0o700, parents=True)
    source = output / "experiment"
    DXMT["copy_pinned"](upstream, source, DXMT["DXMT"])
    DXMT["apply_series"](source, from_source=True)
    for name in names:
        file, root, flags = FIXTURES[name]
        model = "ps_6_2" if name.endswith("-raw") else "ps_6_0"
        for target, entry, ext in ((model, "ps", "bin"), ("rootsig_1_1", root, "sig")):
            subprocess.run([dxc, "-T", target, "-E", entry, "-O3", *flags, HERE / file,
                            "-Fo", f"{name}.{ext}"], cwd=output, env=env, check=True)
    exe = compile_metal(source, prefix, output, args.jobs, env, args.object_cache)
    for name in names:
        exclusion = name in ("wave", "early", "depth")
        verify_only = exclusion or name in ("bounds", "sparse", "edges", "rows", "short") or (
            name.startswith("loop") and name not in ("loop", "loop-strict"))
        flags = ["--time"] if args.time and not verify_only else []
        run = subprocess.run([exe, name, *flags], env=dict(env, DXMT_LAB_GROUP_LOG="1"),
                             cwd=output, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        (output / f"{name}.log").write_text(run.stdout)
        print(run.stdout, end="", flush=True)
        run.check_returncode()
        sites = re.findall(r"^LABQUAD (\d+) (\d+)$", run.stdout, re.MULTILINE)
        shared = [int(n) for n in re.findall(r"^LABRECORD (\d+)$", run.stdout, re.MULTILINE)]
        scene, whole = name.startswith(("overlap", "forward")), name.startswith("whole")
        near, raw = name.startswith("near"), name.endswith("-raw")
        early = {"factor": "1", "factor-strict": "1", "factor-either": "1", "factor-zero": "2", "factor-depth": "1"}
        require(re.findall(r"^LABEARLY (\d+) \d+$", run.stdout, re.MULTILINE) == ([early[name]] * 2 if name in early else []),
                f"{name} unexpected early discards")
        tests = re.findall(r"^LABZERO (\d+) (\d+)$", run.stdout, re.MULTILINE)
        require(tests == ([("1", "1")] if name in ("faded", "faded-strict", "faded-depth") else []), f"{name} unexpected zero alpha")
        if name.startswith("faded"):
            require(sites[::2] == sites[1::2], f"{name} unexpected quad exits")
            continue
        made = re.findall(r"^LABCONVERT shaders ps 6\.(\d)=\d+ raw loads=(\d+)$", run.stdout, re.MULTILINE)
        require(len(made) == 1 and made[0][0] == ("2" if raw else "0") and (made[0][1] != "0") == raw,
                f"{name} unexpected conversion counts")
        require(len(shared) == int(name == "rows" or (scene and not raw) or whole) and all(shared),
                f"{name} unexpected record reads")
        # Whole records, then loads that must check every word themselves.
        zeros = [tuple(map(int, n)) for n in re.findall(r"^LABNEAR (\d+) (\d+)$", run.stdout, re.MULTILINE)]
        require(len(zeros) == (2 if name == "rows" else int(scene and not raw or near)) and all(n[0] for n in zeros)
                and all(bool(n[1]) == (name in ("rows", "forward-dynamic")) for n in zeros),
                f"{name} unexpected near-zero reads")
        if name.startswith("factor"):
            continue
        if name in ("rows", "short") or scene or whole or near:
            votes = [("2", "1")] * 3 if scene else [("3", "3")] * 2 if whole or near else []
            if name == "near-loop":
                votes = [("3", "1")] * 2
            elif name.startswith("forward"):
                votes = []
            require(sites == votes, f"{name} unexpected quad exits")
            continue
        quads = name.startswith("quad") or name == "edges"
        eligible = "1" if name == "quad-loop" else "3"
        require(sites == ([("3", eligible)] if quads else []), f"{name} unexpected quad exits")
        if name == "edges" or exclusion:
            continue
        counts = re.findall(r"^LABREAD (\d+) (\d+) (\d+)$", run.stdout, re.MULTILINE)
        loops = name.startswith("loop")
        require(len(counts) == (2 if loops or quads else 1) and all(int(x) > 0 for x in counts[0][1:]),
                f"{name} must exercise the grouped reader with triples and quads")
        if quads:
            require(counts[0] == counts[1], f"Grouped reads changed in {name}")
        expanded = [s.split() for s in run.stdout.splitlines() if s.startswith("LABLOOP")]
        if loops:
            require(counts[0] == counts[1], f"Grouped reads changed in {name}")
            maximum = {"loop-eight": 8, "loop-nine": 9}.get(name, 11)
            if name in ("loop-eight", "loop-fixed", "loop-even"):
                require(not expanded, f"Unexpected loop expansion in {name}")
            else:
                require(len(expanded) == 1 and len(expanded[0]) == 5
                        and expanded[0][2:4] == [str(maximum), str(min(10, maximum - 1))],
                        f"{name} must exercise partial expansion")
        else:
            require(not expanded, f"Unexpected loop expansion in {name}")
        if name in ("bounds", "sparse"):
            require(int(counts[0][0]) > 0, "Missing two-word reads")
    if len(names) == len(FIXTURES):
        print("Native shader checks passed")
    else:
        print(f"Focused native checks passed ({len(names)}/{len(FIXTURES)}): {', '.join(names)}")


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error)) from None
