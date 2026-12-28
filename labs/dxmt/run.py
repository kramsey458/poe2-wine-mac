#!/usr/bin/env python3
"""Build and run this repository's offscreen D3D12 probes in one fresh Wine prefix."""
import argparse
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import signal
import subprocess
import sys
import zipfile

HERE = Path(__file__).resolve().parent
ENGINE_CODE = HERE.parents[1] / "engine"
SYSTEM = "/usr/bin:/bin:/usr/sbin:/sbin"
BRIDGE = "e45f6c936ac61e241c40b86a49f1ac59706de68bb392b32d5be5b8e1ed585ca0"
DXC = "c3a3a2ae487b80907671eb2b141749a875fe316f50de228d1bf20eb96374f113"
DLLS = ("winemetal", "dxgi", "d3d12")
PIPELINE_CASES = {"pipelines": "off", "pipelines-verify": "verify", "pipelines-reuse": "reuse"}
PAIR_CASES = {"paired-" + case: mode for case, mode in PIPELINE_CASES.items()}
PIPELINE_CASES.update(PAIR_CASES)
COLD_CASES = {case.replace("pipelines", "cold"): mode for case, mode in PIPELINE_CASES.items()}
READER_CASES = {"readers-off": "off", "readers-reuse": "reuse"}
PIPELINE_CASES.update(READER_CASES)
EARLY_SHADERS = ("first", "last", "slope", "none", "forced", "depth", "mask", "tally", "quad")
NEAR_CASES = {"near": 0, "near-committed": 1, "near-placed": 2, "near-written": 3, "near-store": 0}
DXC_CASES = ("typed", "dss", "dxil", "switch", "dispatch", "groups", "records", "stray", "early", *NEAR_CASES, *PIPELINE_CASES, *COLD_CASES)
CACHE_LEAD = {"lead-cache-off": "off", "lead-cache-verify": "verify", "lead-cache-reuse": "reuse"}
TEXTURE_CASES = ("lead-textures", "lead-texture-tiles", *CACHE_LEAD)
PLACED_CASES = ("lead-heaps", "lead-mixed", "lead-overlap")
LEAD_CASES = ("lead", "lead-tiles", *PLACED_CASES, *TEXTURE_CASES)
# Target macro, tile policy, pixels per image, number of eligible passes.
FILTERS = {
    "filters": (1, "1", 188 * 106, 18),
    "filters-mid": (2, "1", 377 * 212, 0),
    "filters-wide": (2, "wide", 377 * 212, 18),
    "filters-limit": (3, "wide", 385 * 226, 0),
}
ALLOCATOR_HELPERS = {"copy-burst": "clear-programs.cpp", "immediate": "immediate.cpp",
                     "transfers": "transfers.cpp"}
BIND_CASES = {"bindings": 0, "bindings-indirect": 1, "bindings-gs": 2, "bindings-inline": 3}
OFFSET_CASES = {name.replace("bindings", "offsets"): probe for name, probe in BIND_CASES.items()}
BIND_CASES.update(OFFSET_CASES)
HEAP_CASES = ("heaps", "heaps-tracked")
PACKED_CASES = ("packed-color", "packed-setup", "packed-bench")
# Per queue. Copies seen, copies that needed the exact words, whether a wait ran ahead.
PACKED_COPIES = ((35, 33, 1), (1, 1, 1))
SOURCE_CASES = (*BIND_CASES, *HEAP_CASES, "typed", "typed-sm5", "views", "viewthreads", "textures", "dss", "allocators", "companion", "tiles", *FILTERS, "color-copy", *PACKED_CASES, "groups", "records", "stray", "early", *NEAR_CASES, *LEAD_CASES, *PIPELINE_CASES, *COLD_CASES)
SOURCES = {
    **{name: "heaps.cpp" for name in HEAP_CASES},
    "typed": "typed.cpp", "typed-sm5": "typed.cpp",
    "views": "views.cpp",
    "viewthreads": "viewthreads.cpp",
    "textures": "textures.cpp",
    "allocators": "clear-programs.cpp",
    "companion": "companion.c",
    "draw": "dxmt_draw_test.c", "passes": "dxmt_draw_test.c",
    **{name: "clear_cases.c" for name in ("clears", "tiles", *FILTERS)},
    **{name: name + ".cpp" for name in ("device4", "cast4", "list4", "list4-entry", "allocator")},
    **{name: "filter-dxil.cpp" for name in ("compute", "dxil", "switch")},
    "dispatch": "dispatch.cpp",
    **{name: "dependency.cpp" for name in LEAD_CASES},
    "color-copy": "color-copy.cpp",
    "groups": "groups.cpp", "records": "groups.cpp", **dict.fromkeys(NEAR_CASES, "groups.cpp"),
    "stray": "stray.cpp", "early": "early.cpp",
    **{name: "packed-color.cpp" for name in PACKED_CASES},
    "dss": "dss.cpp",
    **{case: "bindings.cpp" for case in BIND_CASES},
    **{name: "pipelines.cpp" for name in PIPELINE_CASES},
    **{name: "cold.cpp" for name in COLD_CASES},
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def local(path):
    blocked = {"applications", "application support", ".wine", "prefix", "drive_c", "dosdevices", "games"}
    def check(item):
        require(not any(p.casefold() in blocked or p.casefold().endswith(".app") or
                        "game porting toolkit" in p.casefold() for p in item.parts),
                "Choose local build paths outside apps, installations and profiles")
        require(":" not in str(item), "A lab path cannot contain a colon")
    path = Path(os.path.abspath(path))
    check(path)
    require(not path.is_symlink(), f"Refusing a symlink: {path}")
    path = path.resolve()
    check(path)
    return path


def regular(path):
    require(path.resolve() == path and path.is_file() and path.stat().st_size > 0,
            f"Expected a regular file: {path}")
    return path


def digest(path):
    h = hashlib.sha256()
    with regular(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def command(args, cwd, env, log, timeout):
    with log.open("ab") as output:
        try:
            subprocess.run(args, cwd=cwd, env=env, timeout=timeout, check=True,
                           stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT)
        except subprocess.CalledProcessError as error:
            raise ValueError(f"{Path(args[0]).name} exited {error.returncode}. See {log}") from error


def verify(engine, work, env, lab_grid=False):
    # The receipt verifier invokes codesign. Bound the entire check in a clean interpreter.
    for name in ("assemble.py", "receipt.py"):
        regular(ENGINE_CODE / name)
    code = ("import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); "
            f"from receipt import verify_build; verify_build(Path(sys.argv[2]), lab_grid={bool(lab_grid)})")
    command([sys.executable, "-ISB", "-c", code, ENGINE_CODE, engine], work, env, work / "verify.log", 30)
    return regular(engine / "poe-wine.json").read_bytes()


def clone(engine, work, env, files, hashes, lab_grid=False):
    require(engine.is_dir(), "Expected the engine directory from engine/build.py")
    for item in ("lib/external", "lib/wine/x86_64-unix/winemetal.so",
                 "lib/wine/x86_64-windows/winemetal.dll", "drive_c", "system.reg", "Prefix"):
        require(not os.path.lexists(engine / item), f"Expected a clean Wine build, found {item}")
    receipt = verify(engine, work, env, lab_grid)
    wine = work / "Wine"
    command(["/bin/cp", "-cR", engine, wine], work, env, work / "clone.log", 240)
    require(verify(wine, work, env, lab_grid) == receipt, "Cloned engine receipt changed")
    (wine / "poe-wine.json").unlink()
    for name, source in files.items():
        arch = "unix" if name.endswith(".so") else "windows"
        dest = wine / f"lib/wine/x86_64-{arch}" / name
        require(dest.parent.resolve(strict=True) == dest.parent, f"Unsafe destination: {dest}")
        if os.path.lexists(dest):
            regular(dest).unlink()
        shutil.copy2(source, dest)
        require(digest(dest) == hashes[name], f"Changed input: {name}")
    return json.loads(receipt)["tree"]


def profile(work, user):
    home, prefix, wine = work / "Home", work / "Prefix", work / "Wine"
    drive, bin_dir = prefix / "drive_c", wine / "bin"
    for folder in ("Library", "Temp", ".cache", ".config", "Shaders", "Documents",
                   "Desktop", "Downloads", "Music", "Pictures", "Videos"):
        (home / folder).mkdir(parents=True)
    account = drive / "users" / user
    for folder in ("Desktop", "Downloads", "Music", "Pictures", "Videos"):
        (account / folder).mkdir(parents=True)
    (account / "Documents").symlink_to(home / "Documents")
    (drive / "logs").mkdir()
    mounts = prefix / "dosdevices"
    mounts.mkdir()
    (mounts / "c:").symlink_to(drive)
    (mounts / "z:").symlink_to(work)
    host = dict(USER=user, LOGNAME=user, LANG="en_US.UTF-8", PATH=SYSTEM,
                HOME=str(home), CFFIXED_USER_HOME=str(home), TMPDIR=f"{home}/Temp/",
                XDG_CONFIG_HOME=f"{home}/.config", XDG_CACHE_HOME=f"{home}/.cache")
    runtime = dict(host, PATH=f"{bin_dir}:{SYSTEM}", WINEPREFIX=str(prefix),
                   WINELOADER=f"{bin_dir}/wine", WINESERVER=f"{bin_dir}/wineserver",
                   WINEDEBUG="-all,err+all", WINEMSYNC="1", MVK_CONFIG_LOG_LEVEL="1",
                   WINEDLLOVERRIDES="winemenubuilder.exe,mscoree,mshtml=d;dxgi,d3d12,winemetal=b",
                   DYLD_FALLBACK_LIBRARY_PATH=f"{wine}/lib:/usr/lib",
                   DXMT_LOG_PATH="C:/logs", DXMT_LOG_LEVEL="info", DXMT_LAB_TIMING="1",
                   DXMT_SHADER_CACHE_PATH=f"{home}/Shaders")
    return host, runtime


def compile_probe(case, src, drive, host, *, cold_dxc=False):
    source = ALLOCATOR_HELPERS.get(case) or SOURCES[case]
    draw = source.endswith(".c")
    compiler = "x86_64-w64-mingw32-clang" + ("" if draw else "++")
    found = shutil.which(compiler)
    require(found, f"Add llvm-mingw's bin directory to PATH for {compiler}")
    tool = Path(found).absolute()  # Preserve the target wrapper's argv[0].
    exe = drive / (case + ".exe")
    d3dcompiler = "-ld3dcompiler_47" if case in (*LEAD_CASES, *BIND_CASES, "groups", "records", "stray", *NEAR_CASES, "typed-sm5", *HEAP_CASES) else "-ld3dcompiler"
    flags = ["-std=c11"] if draw else ["-std=c++17", "-ld3d12", "-ldxgi", d3dcompiler, "-ldxguid"]
    if case in BIND_CASES:
        flags.append(f"-DBIND_PROBE={BIND_CASES[case]}")
        if case in OFFSET_CASES:
            flags.append("-DBIND_OFFSETS")
    if case == "typed":
        flags.append("-DVIEW_DXIL")
    if case == "records" or case in NEAR_CASES:
        flags.append("-DLONG_RECORDS=1")
    if case in NEAR_CASES:
        flags.append(f"-DNEAR_ROUND=Round({NEAR_CASES[case]})")
    if case == "copy-burst":
        flags.append("-DCOPY_BURST")
    if cold_dxc:
        exe = drive / "Compiler/cold-dxc.exe"
        flags = ["-std=c++17", "-DCOLD_DXC"]
    if case == "companion":
        flags.append("-ld3d11")
    if case == "passes":
        flags.append("-DDO_PASSES")
    if case in FILTERS:
        flags.append(f"-DFILTER_TARGET={FILTERS[case][0]}")
    if case in PLACED_CASES:
        flags.append("-DTEST_PLACEMENT")
    if case == "lead-overlap":
        flags.append("-DTEST_OVERLAP")
    if case in TEXTURE_CASES:
        flags.append("-DTEST_TEXTURE_LEAD")
    if case in CACHE_LEAD:
        flags.append("-DTEST_CACHE_REPLAY")
    if case == "dxil":
        flags.append("-DUSE_DXIL")
    if case == "switch":
        flags.append("-DDXIL_SWITCH")
    command([tool, "-O2", "-static", regular(src / source), *flags, "-o", exe], src,
            dict(host, PATH=f"{tool.parent}:{SYSTEM}"), src.parent / "compile.log", 90)
    return regular(exe)


def stage_dxc(data, drive):
    folder = drive / "Compiler"
    folder.mkdir()
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for name in ("dxc.exe", "dxcompiler.dll", "dxil.dll"):
            (folder / name).write_bytes(archive.read("bin\\x64\\" + name))


def repeated_predecessor(data):
    for line in data.splitlines():
        if " = phi float [" in line:
            labels = re.findall(r"\[\s*[^,\]]+,\s*(%[-\w.$]+)\s*\]", line)
            if len(labels) > len(set(labels)):
                return True
    return False


def make_typed(src, drive, env):
    folder = drive / "Compiler"
    code = re.findall(r'R"HLSL\((.*?)\)HLSL"', (src / "typed.cpp").read_text(), re.S)
    require(len(code) == 4, "Missing typed buffer programs")
    opts = dict(env, WINEDLLOVERRIDES=env["WINEDLLOVERRIDES"] + ";dxcompiler,dxil=n")
    with (src / "typed.dxil.h").open("x") as header:
        for i, hlsl in enumerate(code):
            source, output = f"typed{i}.hlsl", f"typed{i}.dxil"
            (folder / source).write_text(hlsl)
            command([env["WINELOADER"], r"C:\Compiler\dxc.exe", "-T", "cs_6_0", "-E", "main", "-O3",
                     source, "-Fo", output], folder, opts, src.parent / "dxc.log", 45)
            data = regular(folder / output).read_bytes()
            require(data.startswith(b"DXBC") and b"DXIL" in data and len(data) < 300000,
                    f"Incomplete typed program {i}")
            header.write(f"alignas(16) static const unsigned char h{i}[]={{\n")
            for j in range(0, len(data), 24):
                header.write(",".join(map(str, data[j:j + 24])) + ",\n")
            header.write("};\n")
        header.write("static const D3D12_SHADER_BYTECODE shaders[]={\n")
        for i in range(4):
            header.write(f"{{h{i},sizeof(h{i})}},\n")
        header.write("};\n")


def make_stray(src, drive, env):
    # Shader model 6.2 compiles structured accesses to raw ones. ps_look and ps_beside need the grouped reads of 6.0.
    programs = {entry: (entry, entry[:2] + ("_6_0" if entry in ("ps_look", "ps_beside") else "_6_2")) for entry in
                ("vs", "vs_act", "vs_pass", "vs_pass_act", "ps", "ps_act", "ps_look", "ps_beside", "gs", "gs_act", "cs_act")}
    programs["count"] = ("cs_count", "cs_6_0")
    programs["half"] = ("cs_act", "cs_6_2", "-enable-16bit-types", "-D", "HALF=1")
    make_programs("stray", programs, src, drive, env)


def make_programs(case, programs, src, drive, env):
    """Compile the HLSL inside a probe. Each program is a name with its entry point, its profile and more arguments."""
    folder = drive / "Compiler"
    code = re.findall(r'R"SHADER\((.*?)\)SHADER";', (src / f"{case}.cpp").read_text(), re.S)
    require(len(code) == 1, "Expected one embedded HLSL shader")
    (folder / f"{case}.hlsl").write_text(code[0])
    opts = dict(env, WINEDLLOVERRIDES=env["WINEDLLOVERRIDES"] + ";dxcompiler,dxil=n")
    with (src / f"{case}.dxil.h").open("x") as header:
        for name, (entry, target, *extra) in programs.items():
            output = f"{case}-{name}.dxil"
            command([env["WINELOADER"], r"C:\Compiler\dxc.exe", "-T", target, "-E", entry, "-O3", *extra,
                     f"{case}.hlsl", "-Fo", output], folder, opts, src.parent / "dxc.log", 45)
            data = regular(folder / output).read_bytes()
            require(data.startswith(b"DXBC") and b"DXIL" in data and len(data) < 300000, f"Incomplete program {name}")
            header.write(f"alignas(16) static const unsigned char m_{name}[]={{\n")
            for i in range(0, len(data), 24):
                header.write(",".join(map(str, data[i:i + 24])) + ",\n")
            header.write("};\n")


def make_dxil(case, src, drive, env, *, pipeline_tags=4):
    folder = drive / "Compiler"
    shader = {"switch": "switchA", "dispatch": "dispatch", "groups": "bounds", "records": "rows",
              **dict.fromkeys(NEAR_CASES, "rows")}.get(case, "filter")
    if case in PIPELINE_CASES:
        shader = "pipelines"
    if shader == "rows" and (src / "rows.dxil.h").exists():
        return  # The same programs serve every case that reads long records.
    hlsl = folder / (shader + ".hlsl")
    if case in ("switch", "dispatch", "groups", "records", *NEAR_CASES):
        shutil.copyfile(src / hlsl.name, hlsl)
    else:
        parts = re.findall(r'R"SHADER\((.*?)\)SHADER";', (src / SOURCES[case]).read_text(), re.S)
        require(len(parts) == 1, "Expected one embedded HLSL shader")
        hlsl.write_text(parts[0])
    dxc_env = dict(env, WINEDLLOVERRIDES=env["WINEDLLOVERRIDES"] + ";dxcompiler,dxil=n")
    with (src / (shader + ".dxil.h")).open("x") as header:
        if case in PIPELINE_CASES:
            for stage in ("vs", "ps"):
                for tag in range(1, pipeline_tags + 1):
                    var = f"{stage}{tag}"
                    name = var + ".h"
                    args = [env["WINELOADER"], r"C:\Compiler\dxc.exe", "-T", stage + "_6_0", "-E", stage,
                            "-O3", "-D", f"TAG={tag}", "-Qstrip_rootsignature", "-Fh", name, "-Vn", var, hlsl.name]
                    command(args, folder, dxc_env, src.parent / "dxc.log", 45)
                    data = regular(folder / name).read_text()
                    require(len(data) < 300000 and "DXIL" in data.upper() and var + "[]" in data,
                            f"Incomplete pipeline header for {var}")
                    header.write(data + "\n")
            return
        if case in ("groups", "records", *NEAR_CASES):
            for stage, var in (("ps", "codeBounds"), ("vs", "codeVertex"))[:2 if shader == "rows" else 1]:
                name = f"{shader}-{stage}.h"
                args = [env["WINELOADER"], r"C:\Compiler\dxc.exe", "-T", stage + "_6_0", "-E", stage, "-O3",
                        "-Qstrip_rootsignature", "-Fh", name, "-Vn", var, hlsl.name]
                command(args, folder, dxc_env, src.parent / "dxc.log", 45)
                data = regular(folder / name).read_text()
                require(len(data) < 300000 and "DXIL" in data.upper() and var + "[]" in data,
                        "Incomplete structured-buffer header")
                header.write(data + "\n")
            return
        variants = ((8, 8),) if case == "dispatch" else ((8, 8), (16, 8), (32, 4))
        for x, y in variants:
            name = f"{shader}-{x}x{y}.h"
            args = [env["WINELOADER"], r"C:\Compiler\dxc.exe", "-T", "cs_6_0", "-E", "main", "-O3",
                    "-D", f"TX={x}", "-D", f"TY={y}", "-Fh", name, "-Vn", f"code{x}", hlsl.name]
            command(args, folder, dxc_env, src.parent / "dxc.log", 45)
            data = regular(folder / name).read_text()
            require(len(data) < 300000 and "DXIL" in data.upper() and f"code{x}[]" in data,
                    "Incomplete DXC header")
            if case == "switch":
                require(repeated_predecessor(data), f"Missing duplicate phi predecessor in {name}")
            header.write(data + "\n")


def make_cold(src, drive, host, env):
    # One disposable compiler process. Keep DXC out of the measured processes.
    folder = drive / "Compiler"
    compile_probe("cold", src, drive, host, cold_dxc=True)
    dxc_env = dict(env, WINEDLLOVERRIDES=env["WINEDLLOVERRIDES"] + ";dxcompiler,dxil=n")
    command([env["WINELOADER"], r"C:\Compiler\cold-dxc.exe"], folder, dxc_env, src.parent / "dxc.log", 90)
    with regular(folder / "cold.bin").open("rb") as stream, (src / "cold.dxil.h").open("x") as out:
        for stage in ("vertex", "pixel"):
            entries, seen = [], set()
            for tag in range(1, 73):  # 64 distinct pairs plus eight for invalid descriptors.
                name = f"{stage}{tag}"
                size = int.from_bytes(stream.read(4), "little")
                require(32 < size <= 65536, f"Invalid DXIL size for {name}")
                data = stream.read(size)
                # A reflection chunk can also contain the string DXIL. Check the actual
                # program chunk and SM6.0 stage word before generating the C++ array.
                chunks = int.from_bytes(data[28:32], "little")
                require(len(data) == size and data[:4] == b"DXBC" and data[24:28] == size.to_bytes(4, "little")
                        and 0 < chunks <= (size-32)//4 and data not in seen, f"Invalid or duplicate DXIL for {name}")
                offsets = (int.from_bytes(data[i:i+4], "little") for i in range(32, 32+4*chunks, 4))
                programs = [data[n+8:n+12] for n in offsets if data[n:n+4] == b"DXIL"]
                require(programs == [bytes((0x60, 0, int(stage == "vertex"), 0))], f"Wrong shader model for {name}")
                seen.add(data)
                out.write("alignas(4) static const BYTE " + name + "[]={\n")
                for i in range(0, size, 32):
                    out.write(",".join(map(str, data[i:i+32])) + ",\n")
                out.write("};\n")
                entries.append("{" + name + ",sizeof(" + name + ")}")
            out.write("static const D3D12_SHADER_BYTECODE " + stage + "[]={\n" + ",\n".join(entries) + "};\n")
        require(not stream.read(1), "Trailing DXIL data")
    return compile_probe("cold", src, drive, host)


def evaluate_cold(text, mode, workers, invalid, paired=False):
    key = f"workers={workers} invalid={invalid}"
    verdict = f"RESULT: PASS: cold {key} psos=64 pixels=4096"
    require(text.splitlines().count(verdict) == text.count("RESULT:") == 1 and
            not re.search(r"\b(FAIL|INCONCLUSIVE)\b", text), "Missing or contradictory cold readback")
    start = rf"^COLD BEGIN {key} cache={mode} calls=64 hz=([1-9][0-9]{{0,18}})$"
    clocks = re.findall(start, text, re.M)
    require(len(clocks) == text.count("COLD BEGIN ") == 1, "Wrong cold workload")
    rows = re.findall(r"^COLD CALL wave=(\d+) lane=(\d+) i=(\d+) begin=(\d+) end=(\d+) hr=(\w+)$", text, re.M)
    require(len(rows) == text.count("COLD CALL ") == 64 + invalid*workers, "Incomplete cold calls")
    overlap = first8 = span = outer = skew = 0
    durations = []
    for i in range(0, len(rows), workers):
        wave = i // workers
        base = 64 if wave < invalid else i - invalid*workers
        intervals = []
        for lane, row in enumerate(rows[i:i+workers]):
            require(tuple(map(int, row[:3])) == (wave, lane, base+lane) and int(row[3]) <= int(row[4]) and
                    row[5] == ("80070057" if wave < invalid else "00000000"), "Wrong cold call or status")
            intervals.append((int(row[3]), int(row[4])))
        if base >= 64:  # Deliberate failures do not enter the timing sample.
            continue
        starts, ends = zip(*intervals)
        if base < 8:
            first8 += max(ends) - min(starts)
            continue
        durations.extend(b - a for a, b in intervals)
        overlap += max(starts) < min(ends)
        span += max(ends) - min(starts)
        outer += max(ends)
        skew += max(starts) - min(starts)
    require(workers == 1 or overlap, "No fully overlapping post-initialization calls")
    prefix = f"COLD SAMPLE workers={workers} n=56 waves={56//workers} overlap={overlap} "
    fields = "first8_us span_us outer_us mean_skew_us p50_us p95_us max_us".split()
    pattern = prefix + " ".join(name + r"=\d+\.\d{2}" for name in fields)
    sample = re.findall("^" + pattern + "$", text, re.M)
    require(len(sample) == text.count("COLD SAMPLE ") == 1, "Missing or inconsistent cold timing")
    # Reconstruct the printed summary from the raw, wave-relative QPC ticks.
    # The middle pair gives the median. p95 is nearest-rank (54 of 56).
    durations.sort()
    ticks = (first8, span, outer, skew / (56 // workers),
             (durations[27] + durations[28]) / 2, durations[53], durations[-1])
    us = 1e6 / int(clocks[0])
    printed = dict(s.split("=") for s in sample[0][len(prefix):].split())
    require(all(abs(float(printed[k]) - value*us) <= 0.005001 for k, value in zip(fields, ticks)),
            "Cold timing does not match the recorded calls")
    stats = [s.split("LABSTAGES ", 1)[1].split() for s in text.splitlines() if "LABSTAGES " in s]
    # Concurrent inserts can bypass. Every input is unique, so any hit is wrong.
    require(bool(stats) == (mode != "off") and all(
        len(r) == 11 and r[0] == mode and all(n.isascii() and n.isdigit() for n in r[1:]) and
        r[2:6] == ["0"]*4 and r[-1] == "0" for r in stats), "Unexpected cache mode, hit or mismatch")
    marks = [line for line in text.splitlines() if "LABPAIR" in line]
    if paired and workers == 1:
        require(marks == [f"LABPAIR parallel {n}" for n in (1, 32, 64)], "Missing single-creator pairing")
    else:
        # Each worker issues once per wave. At most the first creator can match
        # the previous wave, so neither parallel nor fallback can reach 32.
        allowed = {"LABPAIR parallel 1", "LABPAIR serial 1"} if paired else set()
        require(len(marks) == len(set(marks)) and set(marks) <= allowed, "Unexpected cold pairing")
    return sample[0]


def run_cold(case, exe, work, identity, env):
    mode = COLD_CASES[case]
    probe_env = dict(env, DXMT_LAB_STAGE_CACHE=mode) if mode != "off" else env
    paired = case.startswith("paired-")
    if paired:
        probe_env = dict(probe_env, DXMT_LAB_PARALLEL_STAGES="1", DXMT_LAB_PAIR_LOG="1")
    samples = {}
    for workers, invalid in ((1, 0), (4, 0), (8, 0), (8, 1)):
        key = str(workers) + ("-invalid" if invalid else "")
        log = work / f"{case}-{key}.out"
        check_prefix(work, identity, probe_env)
        args = [env["WINELOADER"], "C:\\" + regular(exe).name, "--workers", str(workers)]
        command(args + (["--invalid"] if invalid else []), exe.parent, probe_env, log, 90)
        samples[key] = evaluate_cold(log.read_text(errors="replace"), mode, workers, invalid, paired)
    return samples


def evaluate_pipelines(text, mode, paired=False):
    # Serial and Verify need 768 translations per stage. Reuse hits each
    # stage 316 times in the same requests. Diagnostics are sparse.
    expected_marks = []
    if paired:
        count = 452 if mode == "reuse" else 768
        expected_marks = [f"LABPAIR parallel {n}" for n in (1, *range(32, count + 1, 32))]
    require([s for s in text.splitlines() if "LABPAIR" in s] == expected_marks,
            "Unexpected or missing parallel translation checkpoints")
    expected = "RESULT: PASS: pipelines model=dxil order=all psos=768 pixels=49152"
    require(text.splitlines().count(expected) == 1 and text.count("RESULT:") == 1,
            "Missing or contradictory pipeline readback")
    orders = ("create", "evict", "resident")
    starts = re.findall(r"^PIPELINES BEGIN model=dxil order=(\w+) hz=[1-9]\d* calls=256$", text, re.M)
    require(starts == list(orders), "Missing pipeline workloads")
    plan = [("create", name, str(n)) for name, n in
            (("first", 1), ("fresh", 3), ("cross", 12), ("state", 112), ("repeat", 128))]
    for order in orders[1:]:
        plan.extend((order, name, str(n)) for name, n in
                    (("first", 1), ("fresh", 127), ("older", 64), ("recent", 64)))
    rows = re.findall(r"^PIPELINES GROUP order=(\w+) group=(\w+) n=(\d+) ", text, re.M)
    require(rows == plan and text.count("PIPELINES GROUP ") == len(plan), "Incomplete pipeline timing groups")
    stats = [s.split("LABSTAGES ", 1)[1].split() for s in text.splitlines() if "LABSTAGES " in s]
    if mode == "off":
        require(not stats, "Unexpected cache activity with reuse off")
        return expected
    require(stats and all(len(row) == 11 and row[0] == mode and all(n.isascii() and n.isdigit() for n in row[1:])
                          and int(row[-1]) == 0 for row in stats), "Missing or inconsistent shader cache report")
    # Count actual hits, not just successful images produced via a bypass.
    checkpoints = [row for row in stats if row[1] == "1536"]
    require(len(checkpoints) == 1, "Missing final shader-stage checkpoint")
    calls, vs, ps, reuse, verified, stored, evicted, bypass, size, errors = map(int, checkpoints[0][1:])
    # Per stage: 252 hits with stable roots, zero on the churn pass, 64 on the
    # reverse replay. A root-insensitive key would also hit in the churn pass.
    require(vs == ps == 316 and reuse + verified == vs + ps
            and (reuse == 0 if mode == "verify" else verified == 0)
            and stored + vs + ps == calls and evicted == stored - 128 and bypass == errors == 0
            and 0 < size <= 8 * 1024 * 1024, "Unexpected shader cache hits, evictions or verification")
    return f"{expected} mode={mode} hits={vs+ps} evictions={evicted}"


def evaluate_readers(text, mode):
    expected = "READERS PASS warm=256 parallel=256 pixels=16384"
    require(text.splitlines().count(expected) == text.count("READERS PASS") == 1
            and "RESULT:" not in text and "LABPAIR" not in text, "Wrong reader workload")
    start = r"^READERS BEGIN workers=4 waves=64 hz=[1-9][0-9]*$"
    require(len(re.findall(start, text, re.M)) == text.count("READERS BEGIN") == 1,
            "Missing reader clock")
    fields = "span_us mean_skew_us call50_us call95_us wave50_us wave95_us".split()
    pattern = r"^READERS SAMPLE overlap=([0-9]+) " + " ".join(k + r"=[0-9]+\.[0-9]{2}" for k in fields)
    samples = list(re.finditer(pattern + "$", text, re.M))
    require(len(samples) == text.count("READERS SAMPLE") == 1 and 1 <= int(samples[0][1]) <= 64,
            "Missing overlapping pipeline calls")
    rows = [line.split("LABSTAGES ", 1)[1].split() for line in text.splitlines() if "LABSTAGES " in line]
    require(bool(rows) == (mode == "reuse"), "Unexpected reader cache mode")
    if rows:
        require(all(len(row) == 11 and row[0] == "reuse" and
                    all(n.isascii() and n.isdigit() for n in row[1:]) and row[-1] == "0"
                    for row in rows), "Invalid reader counters")
        # Concurrent counters are only compared at the two quiescent boundaries.
        for attempt, hits in ((512, 252), (1024, 508)):
            found = [r for r in rows if r[1] == str(attempt)]
            require(len(found) == 1 and list(map(int, found[0][2:9])) ==
                    [hits, hits, hits*2, 0, 8, 0, 0] and 0 < int(found[0][9]) <= 8*1024*1024,
                    "Unexpected translation, eviction or bypass in the warm reader workload")
        require(max(int(r[1]) for r in rows) == 1024, "Extra reader calls")
    return expected + " " + samples[0][0]


def evaluate_bindings(case, log, report):
    from statistics import median
    probe = BIND_CASES[case]
    modes = [4 + probe] if probe else list(range(5))
    frames = 2 * 20 * len(modes)
    rows, text = report.parse(log)
    verdict = f"PASS bindings arm={probe} frames={frames} draws=1036 bytes={32768 * frames}"
    require(text.splitlines().count(verdict) == 1 and len(rows) == 2 * frames, "Incomplete binding run")
    policies = re.findall(r"LAB(?:MESH|OFFSETS) \w+", text)
    expected = ["LABOFFSETS full", "LABOFFSETS offset"] if case in OFFSET_CASES else ["LABMESH eager", "LABMESH lazy"]
    require(policies == expected, "Missing or conflicting binding pair")
    require(all(row[0] == ("signal" if i % 2 else "execute") and
                (i % 2 or (row[1] > 0 and row[3] == 1 and row[-1] > row[-2]))
                for i, row in enumerate(rows)), "Unexpected binding command sequence")
    require(all(a[1:5] == b[1:5] for a, b in zip(rows[0::4], rows[2::4])), "Different encoders")
    if probe == 3:
        require(text.splitlines().count("LABINLINE 0 0 0 0 0") == text.count("LABINLINE ") == 1,
                "Invalid inline index view readback matrix")
    names = ("unchanged", "sparse", "roots", "changing", "boundary", "indirect", "geometry", "inline")
    timing = [line.split() for line in text.splitlines() if line.startswith("LABBIND ")]
    require(len(timing) == len(modes) * 32, "Incomplete binding samples")
    result = {}
    for j, m in enumerate(modes):
        samples = [[], []]
        deltas = [[], []]
        for i in range(16):
            # Four warmups. Reverse the mode order on odd rounds. Match each
            # member of the alternating pair to its own execute interval.
            r = i + 4
            bucket = len(modes) - 1 - j if r % 2 else j
            first = (r ^ (r // 4) ^ m) & 1
            for arm in range(2):
                line = timing[j * 32 + i * 2 + arm]
                require(len(line) == 8 and line[1:4] == [str(m), str(i), str(arm)] and
                        all(re.fullmatch(r"[0-9]{1,12}", t) for t in line[4:]), "Invalid binding sample")
                frame = 2 * (r * len(modes) + bucket) + (first ^ arm)
                row = rows[frame * 2]
                reset, record, execute, drain = map(int, line[4:])
                cpu = record + execute
                samples[arm].append((cpu, cpu + drain, (row[-1] - row[-2]) / 1000))
            deltas[first].append(tuple(a - b for a, b in zip(samples[0][-1], samples[1][-1])))
        # First compute differences within each matched pair, then give the
        # two orders equal weight. A difference of medians can invert the sign.
        require(all(len(group) == 8 for group in deltas), "Unbalanced binding order")
        a, b, ab, ba = (tuple(median(v) for v in zip(*group)) for group in (*samples, *deltas))
        result[names[m]] = a, b, tuple((x + y) / 2 for x, y in zip(ab, ba))
    return result


def run_bindings(case, work, identity, env, exe, report):
    """Use two command lists in the same process and verify both readbacks."""
    from statistics import median
    runs = []
    offsets = case in OFFSET_CASES
    for i in range(2 if BIND_CASES[case] else 4):
        check_prefix(work, identity, env)
        opts = dict(env, DXMT_LAB_BIND_PAIR="offsets" if offsets else "1")
        log = work / f"{case}-{i:02d}.out"
        command([opts["WINELOADER"], "C:\\" + exe.name], work / "Prefix/drive_c", opts, log, 90)
        runs.append(evaluate(case, log, report))
    labels = "full/offset" if offsets else "eager/lazy"
    output = [f"PASS {case} draws=1036 processes={len(runs)}",
              f"median us {labels}/paired saving (record+execute, through fence, execute GPU)"]
    for mode in runs[0]:
        pair = []
        for group in zip(*(run[mode] for run in runs)):
            data = zip(*group)
            pair.append(",".join(f"{median(v):.2f}" for v in data))
        output.append(mode + " " + "/".join(pair))
    return " ".join(output)


def evaluate(case, log, report):
    text = log.read_text(errors="replace")
    require(not re.search(r"\b(FAIL|INCONCLUSIVE)\b", text), f"Failed verdict in {log}")
    if case in BIND_CASES:
        return evaluate_bindings(case, log, report)
    if case in READER_CASES:
        return evaluate_readers(text, READER_CASES[case])
    if case in PIPELINE_CASES:
        return evaluate_pipelines(text, PIPELINE_CASES[case], case in PAIR_CASES)
    if case == "companion":
        expected = "PASS companion device=10.0"
        require(text.splitlines().count(expected) == 1, f"Missing companion verdict in {log}")
        return expected
    if case in ("groups", "records"):
        expected = f"PASS {case} draws=48 pixels=1925616 lanes=7702464 guards=475392"
        require(text.splitlines().count(expected) == 1, f"Missing buffer view verdict in {log}")
        coverage = r"LABREAD 7 1 5" if case == "groups" else r"LABREAD 0 2 3\r?\nLABRECORD 27"
        require(re.search(rf"(?m)^{coverage}\r?$", text), f"Missing grouped read coverage in {log}")
        rows, _ = report.parse(log)
        require([r[0] for r in rows] == ["execute", "signal"], f"Incomplete view probe in {log}")
        return expected
    if case in NEAR_CASES:
        expected = "PASS near draws=96 pixels=3851232 lanes=15404928 guards=950784"
        require(text.splitlines().count(expected) == 1, f"Missing buffer view verdict in {log}")
        # Only the pixel shader changes. The vertex shader reads the same views.
        reads = re.findall(r"(?m)^LABNEAR (\d+) (\d+)\r?$", text)
        require(reads == [("27", "2")] and "LABRECORD" not in text, f"Missing near-zero reads in {log}")
        return expected
    if case == "stray":
        expected = "PASS stray stages=11 writers=234 readers=22 overruns=2 besides=72 counts=8"
        require(text.splitlines().count(expected) == 1, f"Missing stray access verdict in {log}")
        require(re.findall(r"(?m)^LABNEAR (\d+) (\d+)\r?$", text), f"Missing near-zero reads in {log}")
        # Both formats in every stage.
        made = "".join(rf" {stage} 5\.0=\d+ (?:6\.0=\d+ )?6\.2=\d+" for stage in ("ps", "vs", "gs", "cs"))
        require(re.search(rf"(?m)^LABCONVERT shaders{made} raw loads=[1-9]\d*\r?$", text),
                f"Missing conversion counts in {log}")
        require("D3D12Buffer: no 32-bit reach across 17179869184 bytes" in text, f"Unexplained refusal in {log}")
        return expected
    if case == "color-copy":
        expected = "PASS color-copy formats=9 pixels=589824 casts=3 cast_pixels=196608"
        require(text.splitlines().count(expected) == 1, f"Missing color-copy verdict in {log}")
        rows, _ = report.parse(log)
        require([r[0] for r in rows] == ["execute", "signal"] * 2, f"Incomplete color copy in {log}")
        return expected
    if case in CACHE_LEAD:
        mode = CACHE_LEAD[case]
        stats = [s.split("LABSTAGES ", 1)[1].split() for s in text.splitlines() if "LABSTAGES " in s]
        if mode == "off":
            require(not stats, "Unexpected shader cache activity")
        else:
            # Eight two-stage pipelines trigger the first mandatory cache report.
            # WRITER, TEXTURE and BUFFER have distinct roots. Only TEXTURE repeats.
            hits = ["10", "0"] if mode == "reuse" else ["0", "10"]
            require(len(stats) == 1 and len(stats[0]) == 11 and
                    stats[0][:9] == [mode, "16", "5", "5", *hits, "6", "0", "0"] and
                    stats[0][10] == "0" and 0 < int(stats[0][9]) <= 8 * 1024 * 1024,
                    "Expected five texture-stage pairs, six stores and no mismatch or bypass")
        # Run every original texture-tiles validation including the 18 early reads.
        case = "lead-texture-tiles"
    if case in LEAD_CASES:
        expected = "PASS dependency modes=4 batches=8 submissions=120 frames=48 images=144 checked=8810064 failed_batches=0"
        require(text.splitlines().count(expected) == 1, f"Missing dependency verdict in {log}")
        rows, _ = report.parse(log)
        modes = ("joined", "split", "barrier", "alias")
        sequence = []
        for mode in modes:
            sequence.extend((["execute"] * (42 if mode == "split" else 6) + ["signal"]) * 2)
        require([r[0] for r in rows] == sequence, f"Incomplete submission or replay in {log}")
        images = re.findall(r"^mode=(\w+) replay=([12]) pixels=1101258 digest=a5b581be00b1eb3e "
                            r"mismatched=0 differential=0 guard_changed=0$", text, re.M)
        require(images == [(mode, n) for mode in modes for n in ("1", "2")], f"Wrong dependency image in {log}")
        join = case in ("lead-tiles", "lead-texture-tiles")
        placed = case in PLACED_CASES
        textures = case in TEXTURE_CASES
        require(text.splitlines().count("placed buffer after joined replay 1") == int(placed),
                f"Unexpected placement sequence in {log}")
        clears = 24 if placed else 0
        renders = (192 if join else 240) + clears + (48 if textures else 0)
        require(re.findall(r"LABTILES (\d+)", text) == (["48"] if join else []) and
                sum(r[4] for r in rows) == clears and sum(r[1] for r in rows) == renders,
                f"Unexpected encoder joins or clears in {log}")
        buffers = {"lead": "90", "lead-tiles": "54", "lead-heaps": "15", "lead-overlap": "15",
                   "lead-mixed": "90", "lead-textures": "108", "lead-texture-tiles": "60"}[case]
        require(re.findall(r"LABLEAD (\d+) (\d+)", text) == [("96" if textures else "48", buffers)],
                f"Unexpected independent or buffer-only vertex count in {log}")
        # The split mode submits each list separately. Of the remaining 36
        # frames, half use the earlier texture and half read the new writer.
        enabled = textures or case in ("lead-mixed", "lead-overlap")
        require(re.findall(r"LABTEXTURES (\d+)", text) == (["18" if textures else "0"] if enabled else []),
                f"Unexpected texture-dependent vertex count in {log}")
        return expected
    if case == "dispatch":
        expected = "PASS groups runs=16 dispatches=1584 checked=4353024"
        require(text.splitlines().count(expected) == 1, f"Missing group readback in {log}")
        rows, _ = report.parse(log)
        require([row[:5] for row in rows] ==
                [("execute", 0, 1, 1, 0), ("signal", 0, 0, 0, 0)] * 16,
                f"Unexpected dispatch or readback count in {log}")
        require(re.findall(r"LABPARALLEL (\d+)", text) == ["16"],
                f"Expected 16 concurrent encoders in {log}")
        return expected
    if case in ("passes", "compute", *DXC_CASES):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            if case == "passes":
                report.passes(log)
                rows, _ = report.parse(log)
                require([rows[3 * i][1] for i in range(4)] == [1, 8, 1, 1],
                        f"Unexpected render pass count in {log}")
            else:
                report.compute(log)
        return output.getvalue().strip()

    expected = {
        "draw": r"RESULT: PASS: all 5133232 pixels match exactly on DXMT",
        "clears": r"RESULT: PASS: clear_cases cases=10 executions=20 pixels=101910",
        **{name: f"RESULT: PASS: clear_cases cases=10 executions=20 pixels={30 * size}"
           for name, (_, _, size, _) in FILTERS.items()},
        "device4": r"PASS 0 unexpected results",
        "cast4": r"cast4 PASS checks=2094 objects=32 transfers=4 verified_bytes=16384",
        "list4": r"PASS list4 checks=188",
        "list4-entry": r"PASS list4-entry",
        "allocator": r"PASS allocator cycles=7168 batches=28 mean_cycle_median_us=\d+\.\d+ p95_us=\d+\.\d+",
    }
    verdict = re.findall("^" + expected["clears" if case == "tiles" else case] + "$", text, re.M)
    require(len(verdict) == 1, f"Missing or ambiguous {case} verdict in {log}")
    if case in ("clears", "tiles", *FILTERS):
        joined = case != "clears"
        rows, _ = report.parse(log)
        require([r[0] for r in rows] == ["execute", "execute", "signal"] * 20,
                f"Missing reset, replay or completion in {log}")
        cases = {"scissor": 1, "slot": 2, "siblings": 1, "split": 1, "acquire": 1, "array": 2, "barrier": 2,
                 "mrt": 2, "depth": 2, "prepass": 1}
        require(re.findall(r"LABTILES (\d+)", text) == (["4"] if joined else []),
                f"Unexpected number of render encoder joins in {log}")
        grid = [str(FILTERS[case][3])] if case in FILTERS else []
        require(re.findall(r"LABGRID (\d+)", text) == grid,
                f"Unexpected number of small-tile passes in {log}")
        for i, name in enumerate(cases):
            if name in ("siblings", "split", "acquire"):
                count = 1 if joined and name != "split" else 2
                require([rows[3 * (2 * i + n) + 1][1] for n in range(2)] == [count, count],
                        f"Wrong encoder count for {name} in {log}")
        pixels = FILTERS[case][2] if case in FILTERS else 3397
        images = re.findall(rf"^(\w+) run=([12]) image=\S+ pixels={pixels} mismatched=0 guard_changed=0$",
                            text, re.M)
        require(images == [(name, run) for name, count in cases.items()
                           for run in "12" for _ in range(count)], f"Incomplete clear results in {log}")
    if case in ("draw", "list4-entry"):
        rows, _ = report.parse(log)
        require([r[0] for r in rows] == ["execute", "signal"] * (1 if case == "draw" else 2),
                f"Unexpected queue in {log}")
        if case == "draw":
            require(rows[0][1] > 0 and rows[0][3] == 1 and "guard bytes changed 0" in text,
                    f"Missing render, copy or guard check in {log}")
        else:
            require(all(row[3] == 257 for row in rows[::2]) and
                    re.findall(r"PASS list4-entry round=(\d+) copies=257 empty=1 bytes=4112", text) == ["1", "2"],
                    f"Missing copy verification in {log}")
    if case == "cast4":
        # Each transfer releases a separate queue. Sequence numbers restart at one.
        records = re.findall(r"LAB(?:GPU|END).*", text)
        require(len(records) == 12, f"Incomplete cast4 queue reports in {log}")
        for i, line in enumerate(records):
            pattern = (r"LABGPU 1 execute 0 0 1 0 ([1-9]\d*) ([1-9]\d*) 0",
                       r"LABGPU 2 signal 0 0 0 0 ([1-9]\d*) ([1-9]\d*) 0", r"LABEND 2 2")[i % 3]
            m = re.fullmatch(pattern, line)
            require(m and (not m.groups() or int(m[1]) <= int(m[2])), f"Invalid cast4 timing: {line}")
    return verdict[0]


def check_prefix(work, identity, env):
    prefix = work / "Prefix"
    require(env["WINEPREFIX"] == str(prefix) and prefix.resolve(strict=True) == prefix
            and os.path.samestat(identity, prefix.stat()), "Scratch prefix changed")
    require(regular(work / "Wine/bin/wineserver") == Path(env["WINESERVER"]), "Unexpected server")
    require(regular(work / "Wine/bin/wine") == Path(env["WINELOADER"]), "Unexpected loader")


def stop_server(work, identity, env):
    def server(flag, timeout):
        check_prefix(work, identity, env)
        command([env["WINESERVER"], flag], work, env, work / "server.log", timeout)
    try:
        server("-w", 15)
    except subprocess.TimeoutExpired:
        server("-k", 5)
        server("-w", 10)
        raise ValueError("Scratch wineserver required forced shutdown")


def view_lines(text, tag, expected):
    """Read only probe records. Diagnostics can precede or follow stdout on close."""
    lines = text.splitlines()
    require(lines.count(expected) == text.count("PASS ") == 1 and not re.search(r"\b(FAIL|INCONCLUSIVE)\b", text),
            "Missing or conflicting view result")
    data = [line for line in lines if tag in line]
    require(len(data) == text.count(tag) and all(line.startswith(tag + " ") for line in data),
            "Malformed view records")
    return data


def evaluate_typed(text, workers, clear):
    lines = view_lines(text, "LABTYPED", f"PASS typed threads={workers} clear={clear} frames=9 bytes=1179648")
    require(workers in (1, 4) and clear in (0, 1) and len(lines) == 36, "Incomplete typed buffer run")
    frequency, warm = None, []
    for group in range(9):
        cohort, phase = divmod(group, 3)
        repeat = 32 if phase else 1
        for kind in range(3):
            line = lines[group * 4 + kind]
            match = re.fullmatch(
                rf"LABTYPED {workers} {cohort} {phase} {kind} 64 {repeat} "
                r"([1-9]\d{0,15}) (\d{1,20}) (\d{1,20}) (\d{1,20}) (\d{1,20})", line)
            require(match, "Malformed or missing typed buffer timing")
            hz, total, mid, tail, worst = map(int, match.groups())
            require(frequency in (None, hz) and mid <= tail <= worst <= total <= worst * 64,
                    "Inconsistent typed buffer timing")
            frequency = hz
            if phase and kind:
                warm.append(total * 1e9 / (hz * repeat * 64))
        require(lines[group * 4 + 3] == f"LABTYPED check {cohort} {phase} 0 0", "Typed buffer data mismatch")
    return warm


def run_typed(case, work, identity, env, exe):
    from statistics import median
    samples = {1: [], 4: []}
    for workers, clear in ((1, 0), (4, 0), (1, 1), (4, 1)):
        check_prefix(work, identity, env)
        opts = dict(env)
        opts.pop("DXMT_LAB_TIMING", None)
        log = work / f"{case}-{workers}-{clear}.out"
        command([opts["WINELOADER"], "C:\\" + exe.name, str(workers), str(clear)],
                work / "Prefix/drive_c", opts, log, 90)
        samples[workers].extend(evaluate_typed(log.read_text(errors="replace"), workers, clear))
    return (f"PASS {case} 36 full readbacks, warm typed descriptor service ns/call "
            f"one worker {median(samples[1]):.1f}, four workers {median(samples[4]):.1f}")


def evaluate_views(text, *, traced=False, eager=False):
    rows = view_lines(text, "RTVSET", "PASS views 22 submissions")
    require(len(rows) == 23 and re.fullmatch(r"RTVSET qpc_hz=[1-9]\d*", rows[0]), "Missing view timer")
    expected = [(0, 24, 0)]
    for rep in range(1, 4):
        expected.append((rep, 1, 0))
        for n in (24, 512, 8192):
            expected.extend([(rep, n, 1 - rep % 2), (rep, n, rep % 2)])
    values = {}
    for line, (rep, n, dense) in zip(rows[1:], expected):
        used, checked = (1, 256) if n == 1 else (5, 836)
        match = re.fullmatch(
            rf"RTVSET rep={rep} views={n} dense={dense} used={used} "
            r"register_us=(\d{1,12}\.\d{2}) cold_us=(\d{1,12}\.\d{2}) sparse_us=(\d{1,12}\.\d{2}) "
            r"hot8192_us=(\d{1,12}\.\d{2}) catchup_us=(\d{1,12}\.\d{2}) release_us=(\d{1,12}\.\d{2}) "
            rf"bytes={checked}", line)
        require(match, "Unexpected view shape, order, timing or readback")
        register, cold, sparse, hot, catchup, release = map(float, match.groups())
        require(cold <= sparse and (dense or not catchup), "Inconsistent view timing")
        if rep:
            values.setdefault((n, dense), []).append((register + sparse + catchup, hot, release))
    bins = []
    if traced:
        # The implicit full descriptor counts as a key even on array textures.
        bins = [(0, 3, 3, 3, 0), (1, 7, 175, 175 if eager else 92, 0 if eager else 83),
                (3, 12, 52236, 52236 if eager else 26142, 0 if eager else 26094)]
    wanted = [f"LABVIEWS bin={i} textures={tex} keys={keys} made={made} unused={unused}"
              for i, tex, keys, made, unused in bins]
    require(text.count("LABVIEWS") == len(wanted) and
            [line[line.index("LABVIEWS"):] for line in text.splitlines() if "LABVIEWS" in line] == wanted,
            "Texture view count, dispatch policy or tracing mismatch")
    return values


def evaluate_viewthreads(text, workers):
    require(workers in (1, 4, 8), "Invalid recorder count")
    rows = view_lines(text, "THREADVIEWS", f"PASS viewthreads workers={workers} cases=9 lists={workers * 9}")
    require(len(rows) == 10 and re.fullmatch(r"THREADVIEWS qpc_hz=[1-9]\d* batch=128 blocks=96", rows[0]),
            "Missing recorder timer")
    expected = [(0, 24, 1)]
    for rep in (1, 2):
        for n in (24, 512):
            expected.extend([(rep, n, rep % 2), (rep, n, 1 - rep % 2)])
    overlap = 0
    for line, (rep, n, same) in zip(rows[1:], expected):
        # 340 bytes per 8x8 RGBA mip chain plus one private readback per recorder.
        extra = {1: 4, 4: 340, 8: 680}[workers] if not same else workers * 4
        match = re.fullmatch(
            rf"THREADVIEWS rep={rep} workers={workers} views={n} same={same} cold_overlap=([01]) "
            r"cold_max_us=\d+\.\d{2} publish_us=\d+\.\d{2} duplicate_max_us=\d+\.\d{2} clean_p95_us=\d+\.\d{2} "
            r"mixed_p95_us=(-1\.00|\d+\.\d{2}) mixed_max_us=(-1\.00|\d+\.\d{2}) inside=(\d+) "
            rf"inside_p95_us=(-1\.00|\d+\.\d{{2}}) bytes={n * 85 + extra}", line)
        require(match, "Unexpected recorder shape, order, timing or readback")
        crossed, p95, worst, inside, inner = map(float, match.groups())
        require(inside <= 96 * (workers - 1) and (inner < 0) == (inside == 0) and
                (not crossed or workers > 1) and (p95 < 0) == (worst < 0) == (workers == 1)
                and p95 <= worst and inner <= worst, "Inconsistent recorder activity")
        overlap += int(crossed)
    return overlap


def evaluate_heaps(text, size):
    from statistics import median

    def fields(line):
        values = line.split()[1:]
        require(all(re.fullmatch(r"0|[1-9][0-9]{0,18}", x) for x in values), "Malformed heap measurement")
        numbers = list(map(int, values))
        require(all(v < 1 << 63 for v in numbers), "Heap sample overflow")
        return numbers

    proof = [fields(s) for s in text.splitlines() if s.startswith("HEAPOK ")]
    rows = [fields(s) for s in text.splitlines() if s.startswith("HEAPROW ")]
    require(size in (65536, 1000000) and len(rows) == 48 and len(proof) == 1 and len(proof[0]) == 5,
            "Missing heap measurements or readback proof")
    n, hz, *shape = proof[0]
    require(n == size and hz > 0 and shape == [48, 2, 256], "Wrong heap size or readback count")
    groups = {}
    for i, row in enumerate(rows):
        mode = i % 8
        visible, dense, copy = mode & 1, (mode >> 1) & 1, mode >> 2
        require(len(row) == 11 and row[:6] == [n, i // 8, visible, dense, copy, n if dense else 256],
                "Wrong heap sample order or work count")
        key = "-".join(("visible" if visible else "staging", "dense" if dense else "sparse",
                        "copy" if copy else "direct"))
        values = row[6:]
        require(0 < sum(values) <= 90 * hz, "Invalid heap clock")
        groups.setdefault(key, []).append(values + [sum(values[:2]), sum(values)])

    def us(ticks):
        return round(ticks * 1e6 / hz, 2)

    metrics = ("create", "first", "rewrite", "opposite", "release", "createAndFirst", "total")
    result = {}
    for key, samples in groups.items():
        result[key] = {name: dict(roundZeroUs=us(column[0]), medianUs=us(median(column[1:])),
                                  maxUs=us(max(column[1:])))
                       for name, column in zip(metrics, zip(*samples))}
    return dict(size=n, hz=hz, checkedWords=256, measuredRounds=5, groups=result)


def run_heaps(case, work, identity, env, exe):
    results = []
    opts = dict(env)
    opts.pop("DXMT_LAB_TIMING", None)
    opts.pop("DXMT_LAB_HITCHES", None)
    if case == "heaps-tracked":
        opts.update(DXMT_LAB_TEXTURE_LEAD="1", DXMT_LAB_BUFFER_GROUPS="1")
    for n in (65536, 1000000):
        check_prefix(work, identity, env)
        log = work / f"{case}-{n}.out"
        command([opts["WINELOADER"], "C:\\" + exe.name, str(n)], work / "Prefix/drive_c", opts, log, 90)
        result = evaluate_heaps(log.read_text(errors="replace"), n)
        results.append(result)
        for key, metrics in result["groups"].items():
            values = [metrics[name]["medianUs"] for name in ("create", "first", "rewrite", "opposite", "release", "total")]
            print(case, n, key, "median us (create first rewrite opposite release total)", *values, flush=True)
    return results


def run_views(case, work, identity, env, exe):
    from statistics import median

    def launch(i, *, workers=0, eager=False, trace=False):
        check_prefix(work, identity, env)
        opts = dict(env)
        for key in ("DXMT_LAB_TIMING", "DXMT_LAB_HITCHES", "DXMT_LAB_VIEWS", "DXMT_LAB_VIEW_INDEX"):
            opts.pop(key, None)
        if eager:
            opts.update(DXMT_LAB_VIEWS="eager", DXMT_LAB_VIEW_INDEX="off")
        if trace:
            opts["DXMT_LAB_HITCHES"] = "1"
        mode = "eager" if eager else "demand"
        log = work / f"{case}-{i:02d}-{mode}-{workers}.out"
        argv = [opts["WINELOADER"], "C:\\" + exe.name]
        command(argv + ([str(workers)] if workers else []), work / "Prefix/drive_c", opts, log, 90)
        return log.read_text(errors="replace")

    if case == "viewthreads":
        overlap = 0
        for i, count in enumerate((1, 4, 8)):
            overlap += evaluate_viewthreads(launch(i, workers=count), count)
        return f"PASS viewthreads 117 lists, 27 shared textures, {overlap}/18 parallel cold intervals overlapped"

    for i in (0, 1):
        evaluate_views(launch(i, eager=not i, trace=True), traced=True, eager=not i)
    samples = [{}, {}]
    for i, code in enumerate((0, 1, 1, 0), 2):
        for group, values in evaluate_views(launch(i, eager=not code)).items():
            samples[code].setdefault(group, []).extend(values)
    def summary(group):
        return "/".join(f"{median(row[0] for row in table[group]):.2f}" for table in samples)
    return ("PASS views 22 submissions/process, registration + binds median us eager/demand "
            + ", ".join(f"{n} {'all' if dense else 'first'} {summary((n, dense))}" for n, dense in samples[0]))


def run_packed(case, work, identity, env, exe, report):
    """Compare one binary with and without the compressible R11G11B10_FLOAT layout."""
    import statistics

    bench = case == "packed-bench"
    launcher = dict.fromkeys(("DXMT_LAB_COMPUTE", "DXMT_LAB_TILES", "DXMT_LAB_COLOR", "DXMT_LAB_LEAD",
                              "DXMT_LAB_HEAP_LEAD", "DXMT_LAB_TEXTURE_LEAD", "DXMT_LAB_BUFFER_GROUPS"), "1")
    launcher["DXMT_LAB_DISTRIBUTE"] = "wide"
    # Each arm is a fresh process. The functional pass also runs without the other options.
    arms = "0110100110010110" if bench else "01ab"
    samples, results = ([], []), set()
    for i, code in enumerate(arms):
        check_prefix(work, identity, env)
        enabled = code in "1b"
        opts = dict(env, **(launcher if bench or code in "ab" else {}))
        opts.pop("DXMT_LAB_PACKED_COLOR", None)
        opts.pop("DXMT_LAB_COLOR_LOG", None)
        if enabled:
            opts["DXMT_LAB_PACKED_COLOR"] = "1"
        if code in "ab":
            opts["DXMT_LAB_COLOR_LOG"] = "1"
        log = work / f"{case}-{i:02d}-{'on' if enabled else 'off'}.out"
        command([opts["WINELOADER"], "C:\\" + exe.name, *(["--bench"] if bench else [])],
                work / "Prefix/drive_c", opts, log, 90)
        text = log.read_text(errors="replace")
        require(not re.search(r"\b(FAIL|INCONCLUSIVE)\b", text), f"Failed packed color probe in {log}")
        active = [tuple(map(int, row)) for row in re.findall(r"\bLABPACKED (\d+) (\d+) ([01])\r?$", text, re.M)]
        if bench:
            rows, _ = report.parse(log)
            times = [(r[6] - r[5]) / 1e3 for r in rows if r[0] == "execute"]
            require(text.count("PASS packed-bench rounds=150") == 1 and len(times) == 150 and
                    active == ([(0, 0, 0)] if enabled else []), f"Invalid bench arm in {log}")
            samples[enabled].append(statistics.median(times[20:]))
            continue
        verdict = re.findall(r"^PASS packed-color pixels=(\d+) hash=([0-9a-f]{16})\r?$", text, re.M)
        require(len(verdict) == 1, f"Missing packed color verdict in {log}")
        require(len(re.findall(r"\bLABEND \d+ \d+", text)) == 2 and
                not re.search(r"\bLABGPU (?:\S+ ){8}1\b", text), f"Failed or missing GPU work in {log}")
        # The census sees the same passes. Only the option moves them to the native layout.
        census = re.findall(r"\bLABCOLOR 0 native (\d+ \d+) .* other (\d+ \d+) copies", text)
        expected = ("3 196608", "0 0") if enabled else ("0 0", "3 196608")
        require(sorted(census) == (sorted([("0 0", "0 0"), expected]) if code in "ab" else []),
                f"Unexpected color census {census} in {log}")
        # Without the option neither the layout nor the copy path may change.
        require(sorted(active) == (sorted(PACKED_COPIES) if enabled else []),
                f"Unexpected packed copies {active} in {log}")
        results.add(verdict[0])
    if bench:
        off, on = map(statistics.median, samples)
        pairs = [b - a for a, b in zip(*samples)]
        return (f"PASS packed-bench processes={len(arms)} submissions={130 * len(arms)} "
                f"off/on median us={off:.1f}/{on:.1f} paired={statistics.median(pairs):+.1f} "
                f"range={min(pairs):+.1f}..{max(pairs):+.1f}")
    require(len(results) == 1, "Packed color output differs between arms")
    pixels, value = results.pop()
    return f"PASS packed-color arms={len(arms)} pixels={pixels} hash={value}"


def run_packed_setup(work, identity, env, exe):
    """The merge shader may neither delay a submission nor, if it fails, cost any bits."""
    import secrets
    import statistics

    # Only the private copies change. A new function name of equal length defeats
    # Metal's shader cache, whichever driver build is under test.
    dlls = [regular(work / path / "d3d12.dll")
            for path in ("Wine/lib/wine/x86_64-windows", "Prefix/drive_c/windows/system32")]
    original, name, body = dlls[0].read_bytes(), b"cs_packed_words", b"= target.read(pos).rgb;"
    require(dlls[1].read_bytes() == original and original.count(name) == 2 and original.count(body) == 1,
            "Unexpected merge shader in d3d12.dll")

    def probe(label, data, mode, enabled=True):
        check_prefix(work, identity, env)
        for path in dlls:
            path.write_bytes(data)
        opts = {k: v for k, v in env.items() if k not in ("DXMT_LAB_PACKED_COLOR", "DXMT_LAB_COLOR_LOG")}
        if enabled:
            opts["DXMT_LAB_PACKED_COLOR"] = "1"
        log = work / f"packed-setup-{label}.out"
        command([opts["WINELOADER"], "C:\\" + exe.name, mode], work / "Prefix/drive_c", opts, log, 60)
        text = log.read_text(errors="replace")
        require(not re.search(r"\b(FAIL|INCONCLUSIVE)\b", text), f"Failed packed setup probe in {log}")
        return text, log

    def times(label, data):
        text, log = probe(label, data, "--setup")
        row = re.findall(r"^PASS packed-setup device=([\d.]+) first=([\d.]+) second=([\d.]+)\r?$", text, re.M)
        require(len(row) == 1, f"Missing setup times in {log}")
        return tuple(map(float, row[0]))

    def pixels(label, data, enabled):
        text, log = probe(label, data, "--fallback", enabled)
        row = re.findall(r"^PASS packed-color pixels=(\d+) hash=([0-9a-f]{16})\r?$", text, re.M)
        require(len(row) == 1, f"Missing packed color verdict in {log}")
        return text, row[0]

    try:
        fresh = [original.replace(name, b"cs_" + secrets.token_hex(6).encode()) for _ in range(3)]
        cold = [times(f"cold-{i}", data) for i, data in enumerate(fresh)]
        warm = times("warm", fresh[-1])
        device, first, second = (statistics.median(column) for column in zip(*cold))
        compile_ms = device + first - warm[0] - warm[1]
        require(compile_ms > 5, f"INCONCLUSIVE: Metal did not compile the shader again: {cold} {warm}")
        require(first - warm[1] < compile_ms / 4, f"A submission waited for the merge shader: {cold} {warm}")
        text, broken = pixels("broken", original.replace(body, b"= target.reaX(pos).rgb;"), True)
        counts = re.findall(r"\bLABPACKED (\d+) (\d+) [01]\r?$", text, re.M)
        require(text.count("keep the viewable layout") == 1 and counts == [("0", "0")] * 2,
                f"Expected one failed compile and no packed target, got {counts}")
        require(pixels("off", original, False)[1] == broken, "A failed compile changes the output")
    finally:
        for path in dlls:
            path.write_bytes(original)
    return (f"PASS packed-setup cold/warm ms device={device:.1f}/{warm[0]:.1f} "
            f"first copy={first:.2f}/{warm[1]:.2f} second copy={second:.2f}/{warm[2]:.2f} hash={broken[1]}")


def run_textures(work, identity, env, exe):
    """Use one binary and compare only allocation queries. Exercise mips separately."""
    import statistics

    expected = "RESULT: PASS: textures shapes=4 subresources=63 bytes=3044704"
    samples = ([], [])
    for i, code in enumerate("v0110100110010110v"):
        mode = {"v": "verify", "0": "off", "1": "reuse"}[code]
        check_prefix(work, identity, env)
        opts = dict(env)
        opts.pop("DXMT_LAB_TIMING", None)
        for key in ("DXMT_LAB_LAYOUT", "DXMT_LAB_MIP_TRACKERS"):
            opts.pop(key, None)
            if mode != "off":
                opts[key] = mode
        log = work / f"textures-{i:02d}-{mode}.out"
        command([opts["WINELOADER"], "C:\\" + exe.name], work / "Prefix/drive_c", opts, log, 90)
        text = log.read_text(errors="replace")
        require(text.splitlines().count(expected) == text.count("RESULT:") == 1 and
                not re.search(r"\b(FAIL|INCONCLUSIVE)\b", text), f"Invalid texture readback in {log}")
        sizes = re.findall(r"^SIZE requests=4096 ticks=([1-9][0-9]*) hz=([1-9][0-9]*)$", text, re.M)
        require(len(sizes) == text.count("SIZE requests=") == 1, f"Invalid allocation timing in {log}")
        ticks, hz = map(int, sizes[0])
        if mode == "off":
            require("LABLAYOUT" not in text and "LABMIPS" not in text, "Texture control must be off")
        else:
            mips = re.findall(r"\bLABMIPS calls=4 eligible=3 placed=2 dynamic=(\d+) bytes=(\d+)$", text, re.M)
            require(len(mips) == text.count("LABMIPS") == 1 and
                    tuple(map(int, mips[0])) == ((0, 0) if mode == "reuse" else (3, 47872)),
                    f"Unexpected tracker allocations in {log}")
        if mode == "verify":
            rows = re.findall(r"\bLABLAYOUT site=(\d+) calls=(\d+) hits=(\d+) ns=\d+ hitNs=\d+ "
                              r"peakHitNs=\d+ mismatch=0$", text, re.M)
            require(len(rows) == text.count("LABLAYOUT") == 3 and
                    [tuple(map(int, row)) for row in rows] == [(0, 4100, 3072), (1, 8, 8), (2, 1029, 1028)],
                    f"Incomplete or divergent layout verification in {log}")
            continue
        if mode == "reuse":
            require(text.count("LABLAYOUT") == 1 and re.search(r"\bLABLAYOUT reuse=4108$", text, re.M),
                    f"Unexpected texture reuse count in {log}")
        samples[int(code)].append(ticks * 1e6 / hz)
    off, reuse = map(statistics.median, samples)
    return ("PASS textures 63 subresources, 3044704 bytes per process, 0 layout mismatches, "
            f"4096 queries off/reuse median us={off:.2f}/{reuse:.2f}")


def run_near_store(work, identity, env, exe):
    """Give four sets of options one folder of converted shaders. None may be served a shader of another."""
    verdict = "PASS near draws=96 pixels=3851232 lanes=15404928 guards=950784"
    # What the translator logs for each set, and only when it runs.
    arms = {"groups": ((), []), "records": (("RECORDS",), ["LABRECORD 27"]), "near": (("NEAR_ZERO",), ["LABNEAR 27 2"]),
            "fused": (("FUSED_MAD",), [])}
    stages = 0
    for step, mode in (("first", "reuse"), ("again", "reuse"), ("compare", "verify")):
        for arm, (options, marks) in arms.items():
            check_prefix(work, identity, env)
            opts = dict(env, DXMT_LAB_STAGE_STORE=mode, DXMT_LAB_STAGE_STORE_PATH=str(work / "Stages"),
                        **{"DXMT_LAB_" + name: "1" for name in ("BUFFER_GROUPS", "GROUP_LOG", *options)})
            log = work / f"near-store-{step}-{arm}.out"
            command([opts["WINELOADER"], "C:\\" + exe.name], work / "Prefix/drive_c", opts, log, 90)
            text = log.read_text(errors="replace")
            require(text.splitlines().count(verdict) == 1, f"Wrong pixels in {log}")
            rows = re.findall(r"(?m)^LABSTORE " + mode + r" lookups=(\d+) hits=(\d+) stored=(\d+) checked=(\d+) "
                              r"bad=0 mismatches=0 unwritten=0\r?$", text)
            require(len(rows) == text.count("LABSTORE") == 1, f"Missing or bad store report in {log}")
            lookups, hits, stored, checked = map(int, rows[0])
            found = re.findall(r"(?m)^(LAB(?:RECORD|NEAR|CONVERT) .*?)\r?$", text)
            made = ["LABCONVERT shaders ps 6.0=1 vs 6.0=1 raw loads=0"]
            require(found == ([] if step == "again" else marks + made), f"Shaders of other options in {log}")
            require(lookups and (hits, bool(stored), checked) == {
                "first": (0, True, 0), "again": (lookups, False, 0), "compare": (lookups, False, lookups)}[step],
                f"Unexpected store use in {log}: {rows[0]}")
            stages += lookups if step == "first" else 0
    return f"PASS near-store options={len(arms)} stages={stages} runs={3 * len(arms)}"


def run_early(work, identity, env, exe):
    """Draw the same scenes with late and early depth tests. No color and no occlusion query may tell them apart."""
    launcher = ("BUFFER_GROUPS", "PIXEL_LOOPS", "QUAD_EXIT", "GROUP_LOG")
    arms = {"late": (), "early": ("EARLY_TESTS",), "late-near": ("NEAR_ZERO",), "early-near": ("NEAR_ZERO", "EARLY_TESTS"),
            "early-cached": ("EARLY_TESTS", "STAGE_CACHE"),
            # Blended targets may differ from the arms above by one step of a 16-bit float: Apple's compiler merges
            # blending with the shader, and rounds by the code around it. Early tests leave blended pipelines alone.
            "late-whole": ("-QUAD_EXIT",), "early-whole": ("-QUAD_EXIT", "EARLY_TESTS"),
            # These three share one folder of converted shaders. The last finds all of its own there, the second none of the first.
            "late-stored": ("STAGE_STORE",), "early-stored": ("EARLY_TESTS", "STAGE_STORE"), "early-again": ("EARLY_TESTS", "STAGE_STORE")}
    verdict = r"(?m)^(PASS early scenes=(\d+) blended=\d+ counted=(\d+) pipelines=(\d+) late=(\d+))\r?$"
    scenes, quads, forced = {}, {}, set()
    for arm, options in arms.items():
        check_prefix(work, identity, env)
        listed, log = work / f"early-{arm}.txt", work / f"early-{arm}.out"
        # The pass recorder names the pipelines. Without a present it writes no frame.
        opts = dict(env, DXMT_LAB_HITCHES="all", DXMT_LAB_PASSES=str(work / f"early-{arm}.bin"), DXMT_LAB_SHADER_COUNTS=str(listed),
                    DXMT_LAB_STAGE_STORE_PATH=str(work / "Stages"),
                    **{"DXMT_LAB_" + name: "reuse" if name.startswith("STAGE_") else "1" for name in (*launcher, *options)
                       if name[0] != "-" and "-" + name not in options})
        command([opts["WINELOADER"], "C:\\" + exe.name], work / "Prefix/drive_c", opts, log, 90)
        text = log.read_text(errors="replace")
        found = re.findall(verdict, text)
        require(len(found) == 1 and not re.search(r"\bFAIL\b|LABSHADERS lost", text), f"Missing verdict in {log}")
        line, *numbers = found[0]
        count, _, pipelines, late = map(int, numbers)
        rows = re.findall(r"(?m)^SCENE (.*?)\r?$", text)
        require(len(rows) == count, f"Missing scenes in {log}")
        like = "NEAR_ZERO" in options, "-QUAD_EXIT" in options
        base = scenes.setdefault(like, rows)
        wrong = [a for a, b in zip(rows, base) if a != b]
        require(not wrong, f"{len(wrong)} scenes changed in {log}, first {wrong[:1]}")
        # One shader asks for early tests itself. All others only get them from the option, and never when anything but color depends on it.
        named = dict(re.findall(r"(?m)^([0-9a-f]{8}) pipeline ([0-9a-f]{8}) .* early=1 ", listed.read_text()))
        forced = forced or set(named.values())
        by_option = [p for p, shader in named.items() if shader not in forced]
        made = re.findall(r"(?m)^LABEARLY pipelines=\d+ codeKB=\d+ late=(\d+)\r?$", text)
        want = (pipelines, late) if "EARLY_TESTS" in options else (0, 0)
        require(len(forced) == 1 and (len(by_option), int(made[-1]) if made else 0) == want,
                f"{len(by_option)} early pipelines and {made[-1:]} late ones in {log}, expected {want}")
        votes = sorted(re.findall(r"(?m)^LABQUAD (.*?)\r?$", text))
        if arm == "early-again":
            store = re.findall(r"(?m)^LABSTORE reuse lookups=(\d+) hits=(\d+) stored=0 checked=0 bad=0 mismatches=0 unwritten=0\r?$", text)
            require(not votes and store and len(store) == text.count("LABSTORE") and all(a == b for a, b in store),
                    f"Shaders were converted again in {log}")
        else:
            require(set(votes) == set(quads.setdefault(like, votes)) and bool(votes) != like[1], f"Other quad exits in {log}")
    return f"{line} arms={len(arms)}"


def run_dss(work, identity, env, exe):
    """Interleave runs of one executable. Time only depth state creation."""
    import statistics

    verdict = "RESULT: PASS: dss psos=37 draws=543 cells=261 pixels=2560"
    samples = ([], [])
    for i, flag in enumerate("0110100110010110"):
        enabled = int(flag)
        check_prefix(work, identity, env)
        opts = dict(env, DXMT_LAB_DEPTH_TIME="1")
        opts.pop("DXMT_LAB_TIMING", None)
        opts.pop("DXMT_LAB_STAGE_CACHE", None)
        if enabled:
            opts["DXMT_LAB_STAGE_CACHE"] = "reuse"
        log = work / f"dss-{i:02d}-{enabled}.out"
        command([opts["WINELOADER"], "C:\\" + exe.name], work / "Prefix/drive_c", opts, log, 90)
        text = log.read_text(errors="replace")
        require(text.splitlines().count(verdict) == text.count("RESULT:") == 1 and
                not re.search(r"\b(FAIL|INCONCLUSIVE)\b", text), f"Invalid depth readback in {log}")
        rows = re.findall(r"\bLABDSS ready=([01]) setupNs=([0-9]+) slow=([0-9]+) totalNs=([0-9]+) "
                          r"maxNs=([0-9]+) served=([0-9]+)$", text, re.M)
        require(len(rows) == text.count("LABDSS") == 1, f"Missing or ambiguous depth report in {log}")
        ready, setup, slow, total, peak, served = map(int, rows[0])
        require((ready, slow, served) == ((1, 0, 35) if enabled else (0, 35, 0)) and
                peak <= total and (total == 0 < setup if enabled else setup == 0 < peak),
                f"Unexpected depth path in {log}")
        samples[enabled].append((setup + total) / 1000)
    off, reuse = map(statistics.median, samples)
    return ("PASS dss psos=37 eligible=35 pixels=2560 per process, "
            f"off/reuse median state creation us={off:.2f}/{reuse:.2f}")


def run_allocators(work, identity, env, programs):
    """Separate call-count checks from timed processes. Never time log printing."""
    import statistics

    def launch(case, args, tag, enabled, expected, trace=False):
        check_prefix(work, identity, env)
        opts = dict(env)
        opts.pop("DXMT_LAB_TIMING", None)
        if enabled:
            opts["DXMT_LAB_STAGE_CACHE"] = "reuse"
        if trace:
            opts.update(DXMT_LAB_ALLOCATOR_STATS="1", DXMT_LAB_HITCHES="1")
        log = work / (tag + ".out")
        command([opts["WINELOADER"], "C:\\" + programs[case].name, *args],
                work / "Prefix/drive_c", opts, log, 60)
        text = log.read_text(errors="replace")
        require(not re.search(r"\b(FAIL|INCONCLUSIVE)\b", text) and
                text.splitlines().count("RESULT: PASS: " + expected) == text.count("RESULT:") == 1,
                f"Unexpected allocator results in {log}")
        require(trace or not re.search(r"LAB(?:GPU|ALLOC|HITCH)", text),
                "Allocator timing must run without diagnostic output")
        return text

    # Verify this specific driver responds before issuing the boundary workload.
    for kind, type_id, words in (("copy", 3, 128), ("compute", 2, 5632), ("direct", 0, 6144)):
        for workers in (1, 4, 8):
            for enabled in (False, True):
                count = 21 * workers
                text = launch("allocators", [kind, str(workers)], f"{kind}-{workers}-{int(enabled)}",
                              enabled, f"allocator type={kind} workers={workers} creates={count} "
                              f"timed_resets={2304*workers} passes={2*workers} words={words*workers}", True)
                builds, hits, skips, maps = (text.count(f"LABALLOC {k} {type_id}")
                                              for k in ("build", "hit", "skip", "map"))
                require(builds + hits + skips == count and maps == count - skips and
                        text.count("LABALLOC ") == count + maps, "Incomplete allocator counters")
                if not enabled:
                    require(builds == count, "Expected private clear programs")
                elif kind == "copy":
                    require(skips == count, "COPY allocator built unused state")
                else:
                    require(1 <= builds <= workers and not skips, "Missing device-local reuse")
                rows = re.findall(r"LABALLOCLOAD type=(\d+) calls=(\d+) totalNs=(\d+) maxNs=(\d+)", text)
                require(len(rows) == 1 and tuple(map(int, rows[0][:2])) == (type_id, count)
                        and int(rows[0][2]) >= int(rows[0][3]) > 0, "Inconsistent allocation totals")
    for mode, enabled in (("basic", False), ("basic", True), ("capacity", True)):
        expected = "4 words=18432" if mode == "basic" else "2 words=32"
        text = launch("immediate", [mode], f"immediate-{mode}-{int(enabled)}", enabled,
                      f"immediate mode={mode} batches={expected}", True)
        require(text.count("LABALLOC map 3") == 1, "Expected exactly one backing allocation")

    # Eight processes per arm. The large batch keeps the short measurement
    # well above the timer resolution. Confirm every byte in a separate test.
    samples = {key: ([], []) for key in ("create64", "new32", "pool32")}
    for i, flag in enumerate("0110100110010110"):
        enabled = flag == "1"
        text = launch("copy-burst", ["copy", "1"], f"create-{i:02d}-{flag}", enabled,
                      "allocator type=copy workers=1 creates=641 timed_resets=2304 passes=2 words=128")
        found = re.findall(r"^ALLOC cold_n=1 .* warm_n=64 batches=9 .* create_median_us=(\d+\.\d+) ", text, re.M)
        require(len(found) == 1 and float(found[0]) > 0, "Missing creation timing")
        samples["create64"][enabled].append(float(found[0]))
        text = launch("transfers", ["32", "--rows"], f"transfer-{i:02d}-{flag}", enabled,
                      "transfer lists=32 bursts=28 checked_bytes=117440512")
        frequency = re.findall(r"^SETUP qpc_hz=(\d+) ", text, re.M)
        require(len(frequency) == 1 and int(frequency[0]) > 0, "Missing transfer clock")
        for arm, key in (("churn", "new32"), ("reuse", "pool32")):
            rows = re.findall(r"^TICKS pair=(\d+) order=(\d+) arm=" + arm + r" alloc=(\d+) record=(\d+) "
                              r"submit=(\d+) wait=(\d+) cleanup=(\d+) total=(\d+)$", text, re.M)
            require(len(rows) == 12, "Wrong transfer sample count")
            elapsed = []
            for n, values in enumerate(rows):
                pair, order, *parts, total = map(int, values)
                require(pair == n and order == ((n + (arm == "reuse")) % 2) and
                        sum(parts) == total > 0, "Inconsistent transfer timing")
                elapsed.append(total * 1e6 / int(frequency[0]))
            samples[key][enabled].append(statistics.median(elapsed))
    return "PASS allocators off/reuse median us " + " ".join(
        f"{key}={statistics.median(a):.2f}/{statistics.median(b):.2f}" for key, (a, b) in samples.items())



def run_cases(work, host, env, cases, hashes, dxc):
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(HERE))
    import report
    require(Path(report.__file__).resolve() == regular(HERE / "report.py"), "Unexpected report module")
    prefix = work / "Prefix"
    drive = prefix / "drive_c"
    identity = prefix.stat()
    src = work / "src"
    src.mkdir()
    inputs = {SOURCES[case] for case in cases}
    if "allocators" in cases:
        inputs.update(ALLOCATOR_HELPERS.values())
    if "clear_cases.c" in inputs:
        inputs.add("dxmt_draw_test.c")
    if "dxmt_draw_test.c" in inputs:
        inputs.update(("pattern.h", "shaders.h"))
    if "passes" in cases or "clear_cases.c" in inputs:
        inputs.add("passes.h")
    if "switch" in cases:
        inputs.add("switchA.hlsl")
    if "dispatch" in cases:
        inputs.add("dispatch.hlsl")
    if "groups" in cases:
        inputs.add("bounds.hlsl")
    if "records" in cases or set(cases).intersection(NEAR_CASES):
        inputs.update(("rows.hlsl", "rows.h"))
    if set(cases).intersection(NEAR_CASES):
        inputs.add("near.h")
    if "dss" in cases:
        inputs.add("pipelines.cpp")
    for name in sorted(inputs):
        shutil.copyfile(regular(HERE / "tests" / name), src / name)
    programs = {case: compile_probe(case, src, drive, host) for case in cases if case not in DXC_CASES}
    if dxc:
        stage_dxc(dxc, drive)
    check_prefix(work, identity, env)
    results = {}
    try:
        command([env["WINELOADER"], "reg.exe", "add", r"HKCU\Software\Wine\WineDbg",
                 "/v", "ShowCrashDialog", "/t", "REG_DWORD", "/d", "0", "/f"],
                drive, env, work / "setup.log", 100)
        for name in hashes:
            if not name.endswith(".dll"):
                continue
            require(digest(drive / "windows/system32" / name) == hashes[name], f"Wrong prefix DLL: {name}")
        pipeline_probe = cold_probe = None
        pipeline_header = False
        for case in cases:
            print(f"Running {case}", flush=True)
            check_prefix(work, identity, env)
            if case in COLD_CASES:
                if cold_probe is None:
                    cold_probe = make_cold(src, drive, host, env)
            elif case in PIPELINE_CASES and pipeline_probe is not None:
                programs[case] = pipeline_probe  # Only the environment varies.
            elif case in DXC_CASES:
                if case == "typed":
                    make_typed(src, drive, env)
                elif case == "stray":
                    make_stray(src, drive, env)
                elif case == "early":
                    make_programs(case, {"vs": ("vs", "vs_6_0"), **{name: ("ps_" + name, "ps_6_0") for name in EARLY_SHADERS}}, src, drive, env)
                elif case == "dss" or case in PIPELINE_CASES:
                    if not pipeline_header:
                        tags = 4 if set(cases).intersection(PIPELINE_CASES) else 1
                        make_dxil("pipelines", src, drive, env, pipeline_tags=tags)
                        pipeline_header = True
                else:
                    make_dxil(case, src, drive, env)
                programs[case] = compile_probe(case, src, drive, host)
                if case in PIPELINE_CASES:
                    pipeline_probe = programs[case]
            if case in ("switch", *SOURCE_CASES):
                # v0.81 can crash in the host shader compiler on this input.
                bridge = work / "Wine/lib/wine/x86_64-unix/winemetal.so"
                require(digest(bridge) == hashes["winemetal.so"] != BRIDGE, f"Unsafe {case} bridge")
            if case in HEAP_CASES:
                results[case] = run_heaps(case, work, identity, env, programs[case])
                continue
            if case in BIND_CASES:
                results[case] = run_bindings(case, work, identity, env, programs[case], report)
                print(results[case], flush=True)
                continue
            if case in ("typed", "typed-sm5"):
                results[case] = run_typed(case, work, identity, env, programs[case])
                print(results[case], flush=True)
                continue
            if case in ("views", "viewthreads"):
                results[case] = run_views(case, work, identity, env, programs[case])
                print(results[case], flush=True)
                continue
            if case in PACKED_CASES:
                results[case] = (run_packed_setup(work, identity, env, programs[case]) if case == "packed-setup"
                                 else run_packed(case, work, identity, env, programs[case], report))
                print(results[case], flush=True)
                continue
            if case == "textures":
                results[case] = run_textures(work, identity, env, programs[case])
                print(results[case], flush=True)
                continue
            if case == "near-store":
                results[case] = run_near_store(work, identity, env, programs[case])
                print(results[case], flush=True)
                continue
            if case == "early":
                results[case] = run_early(work, identity, env, programs[case])
                print(results[case], flush=True)
                continue
            if case == "dss":
                results[case] = run_dss(work, identity, env, programs[case])
                print(results[case], flush=True)
                continue
            if case == "allocators":
                extra = {name: compile_probe(name, src, drive, host) for name in ALLOCATOR_HELPERS}
                results[case] = run_allocators(work, identity, env, {case: programs[case], **extra})
                print(results[case], flush=True)
                continue
            if case in COLD_CASES:
                results[case] = run_cold(case, cold_probe, work, identity, env)
                print(results[case], flush=True)
                continue
            log = work / (case + ".out")
            probe_env = dict(env, DXMT_LAB_COMPUTE="1") if case == "dispatch" else env
            if case == "companion":
                probe_env = dict(env, WINEDLLOVERRIDES=env["WINEDLLOVERRIDES"] + ";d3d11=b")
            if case in PIPELINE_CASES and PIPELINE_CASES[case] != "off":
                probe_env = dict(env, DXMT_LAB_STAGE_CACHE=PIPELINE_CASES[case])
            if case in PAIR_CASES:
                probe_env = dict(probe_env, DXMT_LAB_PARALLEL_STAGES="1", DXMT_LAB_PAIR_LOG="1")
            if case in ("groups", "records"):
                probe_env = dict(env, DXMT_LAB_BUFFER_GROUPS="1", DXMT_LAB_GROUP_LOG="1")
                if case == "records":
                    probe_env["DXMT_LAB_RECORDS"] = "1"
            if case == "stray" or case in NEAR_CASES:
                # The record switch is also on. Near zeros must take its place.
                probe_env = dict(env, **{"DXMT_LAB_" + option: "1" for option in
                                         ("BUFFER_GROUPS", "RECORDS", "NEAR_ZERO", "GROUP_LOG")})
            if case == "color-copy":
                probe_env = dict(env, DXMT_LAB_COLOR="1")
            if case in LEAD_CASES:
                probe_env = dict(env, DXMT_LAB_LEAD="1")
                if case in ("lead-tiles", "lead-texture-tiles"):
                    probe_env["DXMT_LAB_TILES"] = "1"
                if case in PLACED_CASES:
                    probe_env["DXMT_LAB_HEAP_LEAD"] = "1"
                if case in (*TEXTURE_CASES, "lead-mixed", "lead-overlap"):
                    probe_env["DXMT_LAB_TEXTURE_LEAD"] = "1"
            if case in CACHE_LEAD:
                # Keep compiler and dependency flags identical across all three arms.
                # This is offscreen. No display, timing or input options belong here.
                for option in ("COMPUTE", "TILES", "COLOR", "HEAP_LEAD", "BUFFER_GROUPS", "PIXEL_LOOPS", "QUAD_EXIT"):
                    probe_env["DXMT_LAB_" + option] = "1"
                probe_env["DXMT_LAB_DISTRIBUTE"] = "wide"
                if CACHE_LEAD[case] != "off":
                    probe_env["DXMT_LAB_STAGE_CACHE"] = CACHE_LEAD[case]
            if case in ("tiles", *FILTERS):
                probe_env = dict(env, DXMT_LAB_TILES="1", DXMT_LAB_COLOR="1")
                if case in FILTERS:
                    probe_env["DXMT_LAB_DISTRIBUTE"] = FILTERS[case][1]
            args = [env["WINELOADER"], "C:\\" + programs[case].name]
            command(args + (["--readers"] if case in READER_CASES else []), drive, probe_env, log, 90)
            results[case] = evaluate(case, log, report)
            print(results[case], flush=True)
    finally:
        stop_server(work, identity, env)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--lab-grid", action="store_true", help="Require the separate --lab-grid Wine build")
    parser.add_argument("--engine", type=Path, required=True, help="Clean build from engine/build.py")
    parser.add_argument("--build", type=Path, required=True, help="DXMT output with obj/ and winemetal.so")
    parser.add_argument("--scratch", type=Path, required=True, help="New directory to create for this run")
    parser.add_argument("--case", action="append", choices=tuple(SOURCES), help="Repeat to select probes")
    parser.add_argument("--dxc", type=Path, help="Local DXC 1.10.2611 ZIP for DXIL probes")
    parser.add_argument("--bridge-sha256", default=BRIDGE, type=str.lower,
                        help="Explicit SHA-256 for a trusted source-built winemetal.so")
    args = parser.parse_args()
    cases = args.case or [case for case in SOURCES if case not in DXC_CASES and case not in SOURCE_CASES]
    if not args.case and args.lab_grid:
        cases.append("companion")
    if not args.case and args.bridge_sha256 != BRIDGE:
        cases.append("tiles")
    require(not set(SOURCE_CASES).intersection(cases) or args.bridge_sha256 != BRIDGE,
            "These render probes need source-built shader metadata")
    if args.dxc and not args.case:
        cases.extend(("dxil", "dispatch"))
        if args.bridge_sha256 != BRIDGE:
            cases.append("switch")
    require(len(set(cases)) == len(cases), "Select each case only once")
    require(bool(set(cases).intersection(DXC_CASES)) == bool(args.dxc), "Use --dxc with typed, dxil, dispatch, switch, groups, records, near, stray, early, dss, pipelines or cold cases")
    require("switch" not in cases or args.bridge_sha256 != BRIDGE,
            "The switch probe requires a fixed source bridge and --bridge-sha256. DXMT v0.81 is unsafe.")
    require(re.fullmatch("[0-9a-f]{64}", args.bridge_sha256), "Invalid --bridge-sha256")
    require(sys.platform == "darwin" and os.getuid() != 0, "Run as a regular macOS user")
    user = pwd.getpwuid(os.getuid()).pw_name
    require(re.fullmatch(r"[\w-][\w.-]*", user), "Unsupported account name")
    engine, build, work = map(local, (args.engine, args.build, args.scratch))
    require(not os.path.lexists(work) and all(not p.samefile(engine) and not p.samefile(build) for p in work.parents),
            "Use a new scratch directory outside the input trees")
    files = {x + ".dll": build / "obj/src" / x / (x + ".dll") for x in DLLS}
    if "companion" in cases:
        files["d3d11.dll"] = build / "obj/src/d3d11/d3d11.dll"
    files["winemetal.so"] = build / "winemetal.so"
    hashes = {name: digest(source) for name, source in files.items()}
    require(hashes["winemetal.so"] == args.bridge_sha256, "Unexpected winemetal.so SHA-256")
    dxc = None
    if args.dxc:
        dxc = regular(local(args.dxc)).read_bytes()
        require(hashlib.sha256(dxc).hexdigest() == DXC, "Unexpected DXC archive SHA-256")
    work.mkdir(mode=0o700)
    print("Scratch", work, flush=True)
    host, env = profile(work, user)
    tree = clone(engine, work, host, files, hashes, args.lab_grid)
    results = run_cases(work, host, env, cases, hashes, dxc)
    data = dict(tree=tree, sha256=hashes, dxc=DXC if dxc else None, results=results)
    with (work / "results.json").open("x") as output:
        json.dump(data, output, indent=2)
        output.write("\n")
    print("Verified", work / "results.json")


if __name__ == "__main__":
    os.umask(0o077)
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        main()
    except (ValueError, OSError, subprocess.SubprocessError, zipfile.BadZipFile) as error:
        raise SystemExit(str(error)) from None
