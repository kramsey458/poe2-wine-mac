#!/usr/bin/env python3
"""Switch the shaders of a still DX12 scene every few frames with patch 82, in a new private Wine prefix. The window is never shown.

setup  clones a clean engine, installs one source-built driver and compiles the fixture. The shaders need a native DXC.
check  every frame shows the same pixels, whichever version drew it. The recording proves that each frame used one version in every
       kind of pass, in the order off, on, on, off, and that the versions are those of a launch without and with the patch.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import signal
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import passes
import run as probe
import shader_abba
from check79_wine import end

ENTRIES = ("vs_fade", "ps_fade", "ps_wide", "vs_plain", "ps_plain", "ps_deep")
KINDS = {256 + 16 * i: n for i, n in enumerate(("direct", "again", "early", "indirect", "indirect-root", "inherited", "joined", "mixed", "hidden", "hidden-indirect"))}
FRAMES = 3 * shader_abba.CYCLE
# Setting, pixel shaders with two versions, pixel shaders that the patch leaves alone although it may look at them.
PATCHES = {"zero-alpha": ("ZERO_ALPHA", ("ps_fade", "ps_deep"), ()), "early-discard": ("EARLY_DISCARD", ("ps_fade", "ps_deep"), ("ps_wide", "ps_plain")),
           "narrow-outputs": ("NARROW_OUTPUTS", ("ps_fade", "ps_wide", "ps_deep"), ("ps_plain",))}


def setup(work, engine, build, dxc):
    probe.require(work.parent.is_dir() and not work.exists(), "Choose a new folder.")
    files = {name + ".dll": build / "obj/src" / name / (name + ".dll") for name in probe.DLLS}
    files["winemetal.so"] = build / "winemetal.so"
    hashes = {name: probe.digest(path) for name, path in files.items()}
    work.mkdir(mode=0o700)
    host, env = probe.profile(work, pwd.getpwuid(os.getuid()).pw_name)
    probe.clone(engine, work, host, files, hashes, True)
    compiler = shutil.which("x86_64-w64-mingw32-clang++")
    probe.require(compiler, "Add llvm-mingw's bin directory to PATH.")
    drive, identity = work / "Prefix/drive_c", (work / "Prefix").stat()
    subprocess.run([compiler, "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-static", HERE / "versions12.cpp", "-ld3d12", "-ldxgi",
                    "-ldxguid", "-o", drive / "versions12.exe"], check=True, timeout=120)
    for entry in ENTRIES:
        subprocess.run([dxc, "-T", entry[:2] + "_6_0", "-E", entry, "-O3", HERE / "versions12.hlsl", "-Fo", drive / f"versions12-{entry}.bin"], check=True, timeout=60)
    try:
        probe.command([env["WINELOADER"], "reg.exe", "add", r"HKCU\Software\Wine\WineDbg", "/v", "ShowCrashDialog", "/t",
                       "REG_DWORD", "/d", "0", "/f"], drive, env, work / "setup.log", 120)
        for name in hashes:
            if name.endswith(".dll"):
                probe.require(probe.digest(drive / "windows/system32" / name) == hashes[name], "Wrong prefix DLL " + name)
    finally:
        end(work, identity, env)
    (work / "env.json").write_text(json.dumps(env))
    print("Ready", work)


class Run:
    def __init__(self, work, name, store, given, many):
        env, log, identity = json.loads((work / "env.json").read_text()), work / (name + ".log"), (work / "Prefix").stat()
        probe.check_prefix(work, identity, env)
        self.path = work / (name + ".bin")
        probe.require(not log.exists() and not self.path.exists(), "Choose a new run name.")
        # With DXMT_LAB_TILES, as in the launcher, neighbouring lists with the same target share a pass.
        env.update(DXMT_LAB_TILES="1", DXMT_LAB_STAGE_STORE="reuse", DXMT_LAB_STAGE_STORE_PATH=str(store), DXMT_LAB_HITCHES="all", DXMT_LAB_PASSES=str(self.path),
                   DXMT_LAB_PASSES_RULE="1,1000000,1024,0", DXMT_LAB_PASSES_PIXELS="1", **{"DXMT_LAB_" + k: v for k, v in given.items()})
        try:
            probe.command([env["WINELOADER"], r"C:\versions12.exe", str(FRAMES), str(many)], work / "Prefix/drive_c", env, log, 90)
        finally:
            end(work, identity, env)
        text, self.name = log.read_text(errors="replace"), name
        probe.require(re.search(r"(?m)^VERSIONS12 end\r?$", text), f"Incomplete run. See {log}")
        rows = re.findall(r"(?m)^VERSIONS12 pass (\S+) (\d+) (\w+) painted (\d+) differ (\d+)", text)
        probe.require([(int(w), n) for n, w, *_ in rows] == list(KINDS.items()), f"Missing passes in {log}")
        self.pixels = {n: (h, int(painted)) for n, _, h, painted, _ in rows}
        moved = [n for n, *_, differ in rows if differ != "0"]
        probe.require(not moved, f"{name}: the pixels change from frame to frame in {', '.join(moved)}")
        self.ms = float(re.search(r"(?m)^VERSIONS12 made \d+ pipelines in ([\d.]+) ms", text)[1]) if many else 0
        found = [{k: int(v) for k, v in re.findall(r"(\w+)=(\d+)", line)} for line in re.findall(r"LABVERSIONS (.*)", text)]
        self.counts = max(found, key=lambda n: n["pipelines"], default=None)
        lookups, hits = max((int(a), int(b)) for a, b in re.findall(r"LABSTORE reuse lookups=(\d+) hits=(\d+) ", text))
        self.missed = lookups - hits
        self.frames = passes.read(self.path).frames
        probe.require(FRAMES - 2 <= len(self.frames) <= FRAMES, f"{name}: {len(self.frames)} frames recorded")

    def uses(self, shaders):
        """{(version of the frame, kind of pass, pixel shader): {(pipeline, covered samples in this pass)}}"""
        out = {}
        for f in self.frames:
            rows, samples, here = f.rows(), f.covered(), {}
            probe.require(samples is not None, f"{self.name}: the recorder did not count pixels")
            for (row, _, shader, pipeline, *_), n in zip(f.psos(), samples):
                r = rows[row]
                if r.kind == 0 and r.height == 256 and r.width in KINDS and shader in shaders:
                    old, total = here.get((KINDS[r.width], shaders[shader]), (set(), 0))
                    here[KINDS[r.width], shaders[shader]] = old | {pipeline}, total + n
            probe.require({k for k, _ in here} == set(KINDS.values()), f"{self.name}: frame {f.head.ticket} lacks a pass")
            probe.require(sum(r.kind == 0 and r.height == 256 and KINDS.get(r.width) == "joined" for r in rows) == 1, f"{self.name}: frame {f.head.ticket} did not join two lists")
            for key, (pipelines, n) in here.items():
                probe.require(len(pipelines) == 1, f"{self.name}: frame {f.head.ticket} drew {key} with {len(pipelines)} versions")
                out.setdefault((passes.version(f.head), *key), set()).add((*pipelines, n))
        return out


def one(found, key):
    probe.require(len(found.get(key, ())) == 1, f"{key} is not the same in every frame: {found.get(key)}")
    return next(iter(found[key]))


def check(work, name, parts):
    patches = [x for x in parts if x in PATCHES]
    drive, seconds = work / "Prefix/drive_c", []
    shaders = {int(hashlib.sha1((drive / f"versions12-{e}.bin").read_bytes()).hexdigest()[:8], 16): e for e in ENTRIES if e[0] == "p"}
    ids = {e: f"{n:08x}" for n, e in shaders.items()}
    store = work / (name + "-stages")
    store.mkdir(mode=0o700)
    kept = lambda: {p.name: p.read_bytes() for p in store.rglob("*") if p.is_file() and not p.name.startswith(".")}

    def run(step, many=0, **given):
        r = Run(work, f"{name}-{step}", store, given, many)
        probe.require(r.pixels == plain.pixels if plain else True, f"{step} differs from off: {r.pixels}")
        return r

    plain = None
    plain = run("off", 63)
    probe.require(all(n > 9000 for _, n in plain.pixels.values()), f"A pass is nearly empty: {plain.pixels}")
    usual = plain.uses(shaders)
    probe.require({k[0] for k in usual} == {None} and not plain.counts, "Off is not the default.")
    before = kept()
    for value in ("yes", "ZERO-ALPHA") if "others" in parts else ():  # Only the exact names count.
        odd = run("odd-" + value.lower(), SHADER_ABBA=value)
        probe.require(odd.uses(shaders) == usual and not odd.counts and not odd.missed and kept() == before, f"{value} is not off")

    for patch in patches:
        setting, changed, same = PATCHES[patch]
        single = run(patch + "-single", 63, **{setting: "1"})
        always, stages = single.uses(shaders), kept()
        # As many pipelines as the last report counts: 64 in all.
        many = 64 - len(changed) - len(same)
        turns = run(patch, many, SHADER_ABBA=patch)
        n = turns.counts
        want = dict(pipelines=64, made=many + len(changed), same=len(same), refused=0)
        probe.require(n and {k: n[k] for k in want} == want, f"{patch}: {n}, expected {want}")
        # Every stage of both versions is one that a launch without or with the patch has stored.
        probe.require(turns.missed == 0 and kept() == stages, f"{patch}: {turns.missed} stages were converted again")
        got = turns.uses(shaders)
        for f in turns.frames:
            probe.require(passes.version(f.head) == shader_abba.second(f.head.ticket - 1), f"{patch}: frame {f.head.ticket} has the wrong version")
        less = []
        for (_, kind, shader) in usual:
            off, on, whole_off, whole_on = one(got, (False, kind, shader)), one(got, (True, kind, shader)), one(usual, (None, kind, shader)), one(always, (None, kind, shader))
            probe.require((off[0] != on[0]) == (shader in changed), f"{patch}: {shader} in {kind} uses {off[0]:x} and {on[0]:x}")
            probe.require((off[1], on[1]) == (whole_off[1], whole_on[1]), f"{patch}: {kind} covers {off[1]} and {on[1]}, whole launches {whole_off[1]} and {whole_on[1]}")
            if shader in ("ps_fade", "ps_deep"):
                less.append(1 - on[1] / off[1])
        # Patch 75 is the only one that the GPU's own count of samples can see.
        probe.require(len(less) == len(KINDS) and all(x > .01 if patch == "zero-alpha" else x == 0 for x in less), f"{patch}: covered samples changed by {less}")
        report, *_ = shader_abba.collect(turns.path, ["0:"], False)
        probe.require((report["shift"], report["both"], report["marked"]) == (0, 0, len(turns.frames)), f"shader_abba.py reads {report}")
        seconds.append(f"{patch}: {n['made']} of {n['pipelines']} pipelines twice, {n['ms']} ms more in all threads together, longest {n['longest_us'] / 1000:.1f} ms. "
                       f"macOS knew them already. Its first launches took {plain.ms:.0f} ms for 63 pipelines without the patch and {single.ms:.0f} ms with it")

    if "depth-first" in parts:
        # Patch 78 has a second form anyway. Only direct draws that can use it take turns, and here only one shader is on its list.
        first = dict(DEPTH_FIRST="1", DEPTH_FIRST_SHADERS=ids["ps_deep"])
        always = run("depth-first-single", **first).uses(shaders)
        turns = run("depth-first", SHADER_ABBA="depth-first", **first)
        got = turns.uses(shaders)
        probe.require(turns.counts is None, f"depth-first made pipelines of its own: {turns.counts}")
        for (_, kind, shader), whole in usual.items():
            off, on = one(got, (False, kind, shader)), one(got, (True, kind, shader))
            probe.require({off} == whole and {on} == always[None, kind, shader], f"depth-first: {shader} in {kind} is not that of whole launches")
            probe.require((off[0] != on[0]) == (kind == "hidden"), f"depth-first: {shader} in {kind} uses {off[0]:x} and {on[0]:x}")
        for f in turns.frames:
            probe.require(passes.version(f.head) == shader_abba.second(f.head.ticket - 1), f"depth-first: frame {f.head.ticket} has the wrong version")
        # Beside another patch both forms have two versions.
        both = run("depth-first-beside", SHADER_ABBA="zero-alpha", **first)
        got = both.uses(shaders)
        four = {one(got, (v, kind, "ps_deep"))[0] for v in (False, True) for kind in ("hidden", "hidden-indirect")}
        probe.require(len(four) == 4, f"Only {len(four)} pipelines of a shader with two forms in two versions")
        probe.require(all(one(got, (True, k, "ps_deep"))[1] < one(got, (False, k, "ps_deep"))[1] for k in ("hidden", "hidden-indirect")),
                      "Beside depth-first the versions of zero-alpha do not differ")
    if "others" in parts:
        some = run("listed", SHADER_ABBA="narrow-outputs", SHADER_ABBA_ONLY="0123abcd," + ids["ps_wide"])
        got = some.uses(shaders)
        probe.require(some.counts and (some.counts["pipelines"], some.counts["made"]) == (1, 1), f"A list of one shader: {some.counts}")
        for shader in ("ps_fade", "ps_wide", "ps_plain"):
            off, on = one(got, (False, "mixed", shader)), one(got, (True, "mixed", shader))
            probe.require((off != on) == (shader == "ps_wide"), f"A list of one shader: {shader} uses {off} and {on}")
        none = run("unlisted", SHADER_ABBA="narrow-outputs", SHADER_ABBA_ONLY="0123abcd")
        probe.require(none.uses(shaders) == usual and not none.counts, "A list without any shader of the scene is not off")
        # Beside the other patches, and beside its own option, which serves the pipelines that have one version.
        both = run("beside", ZERO_ALPHA="1", EARLY_DISCARD="1", NARROW_OUTPUTS="1", SHADER_ABBA="zero-alpha")
        got = both.uses(shaders)
        probe.require({k[0] for k in got} == {False, True} and all(one(got, (True, k, "ps_fade"))[1] < one(got, (False, k, "ps_fade"))[1] for k in KINDS.values() if "hidden" not in k),
                      "Beside the other patches the versions do not differ")
        for shader in ("ps_wide", "ps_plain"):
            probe.require(one(got, (True, "mixed", shader)) == one(got, (False, "mixed", shader)), f"{shader} changes beside the other patches")
    print(f"PASS {FRAMES} frames of {len(KINDS)} kinds of passes show the same pixels: {', '.join(parts)}")
    print("\n".join(seconds))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("setup", "check"))
    parser.add_argument("work", type=Path)
    parser.add_argument("--engine", type=Path, help="setup: clean grid Wine engine")
    parser.add_argument("--build", type=Path, help="setup: output folder of iterate.py build or build.py")
    parser.add_argument("--dxc", type=Path, help="setup: native DXC")
    parser.add_argument("--name", default="run")
    parser.add_argument("--part", action="append", choices=(*PATCHES, "depth-first", "others"), help="check: one patch, or lists, combinations and unknown values. Repeatable, default all")
    a = parser.parse_args()
    os.umask(0o077)
    work = Path(os.path.abspath(a.work))
    if a.action == "setup":
        probe.require(a.engine and a.build and a.dxc, "setup needs --engine, --build and --dxc")
        setup(work, a.engine.resolve(strict=True), a.build.resolve(strict=True), a.dxc.resolve(strict=True))
    else:
        probe.require(re.fullmatch(r"[a-z0-9-]+", a.name), "Use small letters, digits and dashes for the name.")
        check(work, a.name, a.part or [*PATCHES, "depth-first", "others"])


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit("Stopped"))  # so that end() still runs
    main()
