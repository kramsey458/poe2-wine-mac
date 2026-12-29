#!/usr/bin/env python3
"""Check the lasting key of the converted stage store (patch 90), without a GPU, game or Wine.

The store runs against the mock converter of check59. The name of the converter is
made for small libraries built here. --build looks at the bridge of a real build."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import check59
from check59 import SHADERS, STORED, VARIANTS, cold, entries, forge, kind, markers, require, warm

SCRIPT = Path(__file__).resolve().parents[1] / "converter_id.py"
LASTING = dict(DXMT_LAB_STAGE_STORE_KEY="converter")
BOTH = STORED + SHADERS
PARTS = ("names", "arm64", "x86_64")
# All that the converter may ask the system for. Memory, text, and one setting that the key covers. A clock, a
# random number, a file or a property of the machine would be an input that no key knows.
SYSTEM = set("abort bzero chkstk_darwin cxa_allocate_exception cxa_atexit cxa_guard_acquire cxa_guard_release cxa_throw dso_handle fprintf free getenv malloc memchr memcmp memcpy memmove "
             "memset memset_pattern16 stack_chk_fail stack_chk_guard stderrp strcasecmp strcpy strlen tolower toupper udivti3 umodti3".split())


class Lab(check59.Lab):
    """Renderers. The first two have the same converter, and so has the fourth, whose build looked for other settings. The last one has no name for it."""

    def compile(self, build, sanitize):
        if build == "second":
            return None
        self.exe = {}
        for name, converter, word in (("one", "a", "MOCK_SALT"), ("two", "a", "MOCK_SALT"), ("three", "b", "MOCK_SALT"), ("reworded", "a", "OTHER"), ("nameless", None, None)):
            folder = self.root / name
            folder.mkdir()
            if converter:
                (folder / "converter_id.h").write_text(f'#define DXMT_CONVERTER_ID "{hashlib.sha256(converter.encode()).hexdigest()}"\n'
                                                       f'#define DXMT_CONVERTER_WORDS "{word}\\0" "UNSET\\0" ""\n')
            self.exe[name] = folder / "check"
            subprocess.run(["/usr/bin/clang", "-arch", self.arch, "-x", "objective-c", "-std=gnu17", "-O1", "-g", "-Wall", "-Wextra", "-Werror",
                            "-Wno-unused-function", "-Wno-unused-parameter", "-Wno-missing-field-initializers", "-Wno-void-pointer-to-enum-cast",
                            f'-DMOCK_BUILD="{name}"', "-DFLAGS=" + ",".join(self.flags), "-fsanitize=" + sanitize, "-fno-sanitize-recover=all",
                            "-I", self.root, "-I", folder, Path(check59.__file__).with_name("check59.c"), "-framework", "Foundation",
                            "-o", self.exe[name]], check=True, timeout=120)
        return self.exe["one"]

    def go(self, name, folder, mode, *args, **env):
        return self.finish(self.start(folder, mode, *(args or ("x",)), exe=self.exe[name], **{**LASTING, **env}))


def marker(converter):
    return "distrust-" + hashlib.sha256(converter.encode()).hexdigest()[:32]


def store(lab):
    folder = lab.folder("lasting")
    row = lab.go("one", folder, "reuse")
    cold(row)
    require("LABSTORE entries last as long as converter " + marker("a")[9:21] in row["log"], "the log names the converter")
    require(len(entries(folder)) == BOTH == len(list(folder.iterdir())), "one entry for each distinct input")
    before = {p.name: p.read_bytes() for p in entries(folder)}
    warm(lab.go("two", folder, "reuse"), "another renderer with the same converter")
    row = lab.go("two", folder, "verify")
    require(row["checked"] == STORED and row["compiled"] == VARIANTS and not row["mismatches"], f"verify across renderers {row}")
    require({p.name: p.read_bytes() for p in entries(folder)} == before, "hits do not rewrite entries")
    cold(lab.go("three", folder, "reuse"), "another converter must not reuse entries")
    require(len(entries(folder)) == 2 * BOTH, "entries of both converters")
    warm(lab.go("one", folder, "reuse"))
    warm(lab.go("three", folder, "reuse"))
    print("store ok")


def apart(lab):
    """The two kinds of key share a folder but never an entry."""
    for first, second in ((LASTING, {}), ({}, LASTING)):
        folder = lab.folder("apart")
        cold(lab.go("one", folder, "reuse", DXMT_LAB_STAGE_STORE_KEY=first.get("DXMT_LAB_STAGE_STORE_KEY", "")))
        names = {p.name for p in entries(folder)}
        cold(lab.go("one", folder, "reuse", DXMT_LAB_STAGE_STORE_KEY=second.get("DXMT_LAB_STAGE_STORE_KEY", "")), "an entry of the other key")
        require(len(names) == BOTH and len(entries(folder)) == 2 * BOTH, "two sets without a common name")
        for key in ("", "converter"):
            warm(lab.go("one", folder, "reuse", DXMT_LAB_STAGE_STORE_KEY=key))
    # Everything but the one word is the key of the whole build.
    for name, key in (("one", "1"), ("one", "Converter"), ("one", ""), ("nameless", "converter")):
        folder = lab.folder("whole")
        cold(lab.go("two" if name == "one" else "nameless", folder, "reuse", DXMT_LAB_STAGE_STORE_KEY=""))
        row = lab.go(name, folder, "reuse", DXMT_LAB_STAGE_STORE_KEY=key)
        (cold if name == "one" else warm)(row, f"setting {key!r} of {name}")
        require("last as long" not in row["log"] and len(entries(folder)) == (2 if name == "one" else 1) * BOTH, f"setting {key!r} of {name}")
        if name == "nameless":
            cold(lab.go("one", folder, "reuse"), "a build without a name must not fill the lasting set")
    known = {name: b"DXMT_LAB_STAGE_STORE_KEY\0" in exe.read_bytes() for name, exe in lab.exe.items()}
    require(known == dict(one=True, two=True, three=True, reworded=True, nameless=False), f"only a build with a name knows the setting {known}")
    print("apart ok")


def inputs(lab):
    """What the converter can read beside its arguments."""
    folder = lab.folder("inputs")
    kinds = ({}, dict(MOCK_SALT=""), dict(MOCK_SALT="1"), dict(MOCK_SALT="2"), dict(UNSET="1"), dict(MOCK_ROUND="1"), dict(MOCK_ROUND="1", MOCK_SALT="1"))
    for n, env in enumerate(kinds, 1):
        cold(lab.go("one", folder, "reuse", **env), f"input {env}")
        require(len(entries(folder)) == n * BOTH, f"a set of its own for {env}")
    for env in kinds:
        warm(lab.go("two", folder, "reuse", **env), f"input {env}")
        row = lab.go("two", folder, "verify", "x", 4, **env)
        require(row["checked"] == 4 * STORED and not row["mismatches"], f"input {env}: {row}")
        if lab.arch == "x86_64":  # The worker of a pair converts in the mode of its caller.
            row = lab.go("two", folder, "verify", "p", 4, **env)
            require(not row["mismatches"] and not row["bad"], f"paired input {env}: {row}")
    # A build that looked for another setting did not see this one, so its entries are not for a build that does.
    folder = lab.folder("words")
    cold(lab.go("reworded", folder, "reuse", MOCK_SALT="1"))
    cold(lab.go("one", folder, "reuse"), "an entry of a build that knew other settings")
    warm(lab.go("one", folder, "reuse"))
    print("inputs ok")


def distrust(lab):
    def off(name, folder, message, **env):
        for mode in ("reuse", "verify"):
            row = lab.go(name, folder, mode, **env)
            require(row["compiled"] == VARIANTS and row["mode"] == row["hits"] == row["stored"] == 0
                    and row["log"].count("LABSTORE distrusted") == 1, f"{message}: {row}")

    for wanted in (1, 2, 4):  # reflection, stage, geometry
        folder = lab.folder("distrust")
        cold(lab.go("one", folder, "reuse"))
        bad = next(p for p in entries(folder) if kind(p) == wanted)
        cold(lab.go("three", folder, "reuse"))
        good = bad.read_bytes()
        forge(bad)
        # Written by one renderer, found by another.
        row = lab.go("two", folder, "verify")
        require(row["compiled"] == VARIANTS and row["mismatches"] == 1 and not bad.exists(), f"mismatch {row}")
        require([p.name for p in markers(folder)] == [marker("a")], "the marker names the converter")
        off("one", folder, "the renderer that wrote it")
        off("two", folder, "the renderer that found it")
        warm(lab.go("three", folder, "reuse"), "another converter stays trusted")
        cold(lab.go("one", folder, "reuse", DXMT_LAB_STAGE_STORE_KEY=""), "the key of the whole build still works")
        shutil.rmtree(folder)
        cold(lab.go("two", folder, "reuse"), "a new folder starts again")
        require(wanted == 1 or bad.read_bytes() == good, "the same entry as before")
    # A conversion that was wrong under the narrower key takes the lasting one with it.
    folder = lab.folder("narrower")
    cold(lab.go("one", folder, "reuse", DXMT_LAB_STAGE_STORE_KEY=""))
    cold(lab.go("one", folder, "reuse"))
    row = lab.go("one", folder, "verify", DXMT_LAB_STAGE_STORE_KEY="", MOCK_REFLECT="1")
    require("mismatch in reflection" in row["log"] and len(markers(folder)) == 2 and folder / marker("a") in markers(folder), f"both markers {row}")
    off("one", folder, "whole build", DXMT_LAB_STAGE_STORE_KEY="")
    off("two", folder, "same converter")
    cold(lab.go("three", folder, "reuse"), "another converter is not concerned")
    print("distrust ok")


# ---- The name ----

class Library:
    """A bridge folder, a converter of two parts and an LLVM of two libraries, all tiny."""

    def __init__(self, root, src):
        self.root, self.serial = root, 0
        self.src = root / "src"
        for name in ("winemetal/unix/winemetal_unix.c", "winemetal/unix/stage_store.h", "winemetal/airconv_thunks.h", "airconv/airconv_public.h"):
            (self.src / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src / name, self.src / name)
        self.c = {"airconv/one": 'extern char *getenv(const char *);\nint two(int);\nint one(int x) { return getenv("DXMT_LAB_MOCK") ? two(x) : 1; }\n',
                  "airconv/two": 'const char table[] = "DXMT_LAB_TABLE";\nint two(int x) { return x * 3; }\n', "parser/three": "int three(void) { return 3; }\n",
                  "LLVMCore/core": 'const char *core(void) { return "NOT_ASKED"; }\n',
                  "LLVMSupport/env": 'extern char *getenv(const char *);\nstatic const char array[] = "LLVM_ARRAY";\nconst char *keep = array;\n'
                                     'int env(void) { return getenv("LLVM_MOCK") || getenv("TMPDIR") || getenv(array); }\n'}
        self.flags, self.arch, self.order, self.link = ["-O2"], "x86_64", list(self.c), ["-lLLVMCore", "-lLLVMSupport", "-lz"]

    def make(self):
        self.serial += 1
        out = self.root / f"build{self.serial}"
        for name in self.order:
            source = out / (name + ".c")
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_text(self.c[name])
            subprocess.run(["/usr/bin/clang", "-arch", self.arch, *self.flags, "-c", source.name, "-o", source.stem + ".o"], check=True, cwd=source.parent)
        for library in dict.fromkeys(n.partition("/")[0] for n in self.order):
            subprocess.run(["/usr/bin/ar", "csr", f"../lib{library}.a", *(n.partition("/")[2] + ".o" for n in self.order if n.startswith(library + "/"))],
                           check=True, cwd=out / library)
        return out

    def name(self, out, **env):
        p = subprocess.run([sys.executable, "-I", SCRIPT, "--bridge", self.src / "winemetal/unix", "--output", out / "id.h", "--converter", out / "libairconv.a",
                            out / "libparser.a", "--link", f"-L{out}", *self.link], capture_output=True, text=True, check=True, env=env)
        text = (out / "id.h").read_text()
        found = re.search(r'^#define DXMT_CONVERTER_ID "([0-9a-f]{64})"$', text, re.M)
        require(bool(found) != ("WARNING" in p.stderr) and bool(found) == ("DXMT_CONVERTER_WORDS" in text), f"a name or a warning: {text}{p.stderr}")
        return found and found[1]


def edit(path, old, new):
    text = path.read_text()
    require(text.count(old) >= 1, f"{old!r} in {path}")
    path.write_text(text.replace(old, new, 1))


def names(root, src):
    lab = Library(root, src)
    out = lab.make()
    base = lab.name(out)
    require(base, "a name")
    words = re.findall(r'"(\w+)\\0"', (out / "id.h").read_text())
    require(words == ["DXMT_LAB_MOCK", "DXMT_LAB_TABLE", "LLVM_ARRAY", "LLVM_MOCK"], f"settings the converter can read {words}")
    stamp = (out / "id.h").stat().st_mtime_ns
    require(lab.name(out) == base and (out / "id.h").stat().st_mtime_ns == stamp, "the same name does not touch the header")
    bridge = lab.src / "winemetal/unix/winemetal_unix.c"
    seen = {base: "base"}

    def same(what):
        require(lab.name(lab.make()) == base, f"{what} must keep the name")

    def other(what):
        name = lab.name(lab.make())
        require(name and name not in seen, f"{what} must change the name, not repeat {seen.get(name)}")
        seen[name] = what

    def trial(judge, what, change, undo):
        change()
        judge(what)
        undo()

    same("another folder")
    # Outside the converter.
    original = bridge.read_text()
    trial(same, "bridge code outside the thunks", lambda: bridge.write_text("// new\n" + original + "\nint later;\n"), lambda: bridge.write_text(original))
    trial(same, "a comment in the converter", lambda: lab.c.update({"airconv/two": "/* new */ " + (kept := lab.c["airconv/two"]), "kept": kept}),
          lambda: lab.c.update({"airconv/two": lab.c.pop("kept")}))
    # Every part of the converter, and everything that decides how it is called.
    for part in list(lab.c):
        old = lab.c[part]
        trial(other, "code in " + part, lambda: lab.c.update({part: old + "int added(void) { return 7; }\n"}), lambda: lab.c.update({part: old}))
        if part not in ("parser/three", "LLVMCore/core"):  # Without its only object that library would be missing.
            order = list(lab.order)
            if part != "LLVMSupport/env":
                trial(other, "without " + part, lambda: lab.order.remove(part), lambda: setattr(lab, "order", order))
    trial(other, "a compiler flag", lambda: setattr(lab, "flags", ["-O0"]), lambda: setattr(lab, "flags", ["-O2"]))
    trial(other, "a macro", lambda: (setattr(lab, "flags", ["-O2", "-Dtwo=four"])), lambda: setattr(lab, "flags", ["-O2"]))
    trial(other, "the other architecture", lambda: setattr(lab, "arch", "arm64"), lambda: setattr(lab, "arch", "x86_64"))
    trial(other, "one library less", lambda: lab.link.remove("-lLLVMSupport"), lambda: lab.link.insert(1, "-lLLVMSupport"))
    for name, old in (("winemetal/unix/stage_store.h", "SS_MAX_CODE = 32"), ("airconv/airconv_public.h", "enum SM50_SHADER_FLAG {"),
                      ("winemetal/unix/winemetal_unix.c", "thunk_SM50GetArgumentsInfo(void *args) {"), ("winemetal/unix/winemetal_unix.c", "SS_GEOMETRY_VERTEX"),
                      ("winemetal/airconv_thunks.h", "struct sm50_compile_params")):
        path = lab.src / name
        text = path.read_text()
        trial(other, f"{old} in {name}", lambda: edit(path, old, old + " /* */"), lambda: path.write_text(text))
    same("everything back")
    # No name at all is better than a wrong one. The build goes on and keeps the key of patch 59.
    def nameless(what, change):
        out = lab.make()
        change(out)
        require(lab.name(out) is None and "define" not in (out / "id.h").read_text(), f"{what} must leave the converter without a name")

    archive = lambda out: out / "libairconv.a"
    nameless("a missing library", lambda out: archive(out).unlink())
    nameless("an empty file", lambda out: archive(out).write_bytes(b""))
    nameless("an empty library", lambda out: archive(out).write_bytes(b"!<arch>\n"))
    nameless("a cut library", lambda out: archive(out).write_bytes(archive(out).read_bytes()[:-20]))
    nameless("a thin library", lambda out: archive(out).write_bytes(archive(out).read_bytes().replace(b"!<arch>", b"!<thin>", 1)))
    nameless("other than Mac code", lambda out: archive(out).write_bytes(archive(out).read_bytes().replace(b"\xcf\xfa\xed\xfe", b"BC\xc0\xde", 1)))
    nameless("a shared LLVM", lambda out: (out / "libLLVMSupport.dylib").write_bytes(b"x"))
    nameless("no LLVM", lambda out: (out / "libLLVMCore.a").unlink())
    for old in ('#include "stage_store.h"', "_MTLCommandEncoder_setLabel(", "thunk_SM50GetArgumentsInfo(", "UInt32ToPtr("):
        nameless(f"a bridge without {old}", lambda out: bridge.write_text(original.replace(old, "gone(")))
        bridge.write_text(original)
    nameless("a bridge with two stores", lambda out: bridge.write_text(original + '\n#include "stage_store.h"\n'))
    bridge.write_text(original)
    # A header with a name is replaced once the name is gone, and comes back.
    out = lab.make()
    require(lab.name(out) == base, "a name first")
    kept = archive(out).read_bytes()
    archive(out).write_bytes(b"")
    require(lab.name(out) is None, "an old name must not stay")
    # Date, owner and group of the first member, as another machine would write them.
    archive(out).write_bytes(kept[:24] + b"1700000000  501   20    " + kept[48:])
    os.utime(archive(out), (1, 1))
    require(lab.name(out) == base, "dates and owners do not matter")
    print(f"names ok, {len(seen)} different")


def real(obj):
    """The bridge of a finished build: its name, what else is linked in, and what its converter can ask."""
    name = subprocess.run([sys.executable, "-I", SCRIPT, "--check", obj], capture_output=True, text=True)
    require(name.returncode == 0, name.stdout + name.stderr)
    require(re.fullmatch(r"Shader converter [0-9a-f]{64}\n", name.stdout), f"a name {name.stdout}{name.stderr}")
    converter = [obj / "src/airconv/darwin/libairconv.a", obj / "libs/DXBCParser/libDXBCParserNative.a"]
    symbols = lambda paths, *flags: {line for line in subprocess.run(["/usr/bin/nm", "-j", *flags, *paths], check=True, capture_output=True, text=True)
                                     .stdout.split("\n") if line and not line.endswith(":")}
    asked = symbols(converter, "-u") - symbols(converter, "-gU")
    system = {s.strip("_") for s in asked if not s.startswith("__Z")}
    require(system <= SYSTEM, f"the converter asks the system for {sorted(system - SYSTEM)}, which may be an input without a place in the key")
    library = {s for s in asked if s.startswith("__Z") and re.search("random|chrono|filesystem|fstream|thread", s)}
    require(not library, f"the converter uses {sorted(library)}")
    # std::format can ask for the C++ locale, but only with the option L. It is the plain one until someone replaces it.
    changed = {s for s in symbols([obj / "src/winemetal/unix/winemetal.so"], "-u") if re.search("locale6global|_setlocale|_uselocale", s)}
    require(not changed, f"the bridge can change the locale of the converter with {sorted(changed)}")
    # The linker prefers a function of the bridge to one of a library with the same name.
    own = symbols([obj / f"src/winemetal/unix/winemetal.so.p/{n}.c.o" for n in ("winemetal_unix", "cache")], "-gU")
    require(not own & symbols(converter, "-u"), f"the bridge replaces {sorted(own & symbols(converter, '-u'))}")
    graph = (obj / "build.ninja").read_text()
    llvm = sorted(set(re.findall(r"(/\S+/libLLVM\w+\.a)", re.search(r"^build src/winemetal/unix/winemetal\.so: .*$", graph, re.M)[0])))
    require(llvm and not own & symbols(llvm, "-u"), "the bridge replaces a function of LLVM")
    header = (obj / "src/winemetal/unix/converter_id.h").read_text()
    words = set(re.findall(r'"(\w+)\\0"', header))
    source = (obj / re.search(r"^build src/airconv/darwin/libairconv\.a\.p/\S+airconv_context\.cpp\.o: \S+ (\S+)", graph, re.M)[1]).resolve().parent
    texts = [f.read_text() for f in sorted(source.rglob("*.[ch]pp")) if f.name != "airconv_cli.cpp"]
    formats = [m for t in texts for m in re.findall(r'\bstd::v?format(?:_to)?(?:_n)?\(\s*("(?:[^"\\]|\\.)*")?', t)]
    require(formats and all(f and not re.search(r"\{[^{}]*:[^{}]*L[^{}]*\}", f) for f in formats), f"a text whose numbers can depend on the locale {sorted(set(formats))}")
    calls = [m for t in texts for m in re.findall(r"\bgetenv\(([^)]*)\)", t)]
    require(calls and all(re.fullmatch(r'"\w+"', c) and c.strip('"') in words for c in calls), f"settings of the converter {set(calls)}, in the key {words}")
    require("LLVM_OVERRIDE_PRODUCER" in words, "LLVM writes this variable into every shader")
    print(name.stdout.strip(), f"with {len(llvm)} LLVM libraries. It asks for {sorted(set(calls))}, and the key has {sorted(words)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Patched renderer src directory")
    parser.add_argument("--part", choices=PARTS, action="append", help="Default all. The parts do not depend on each other and can run at the same time")
    parser.add_argument("--build", type=Path, action="append", default=[], help="Also check the bridge in this finished Meson folder")
    args = parser.parse_args()
    src = args.source.resolve(strict=True)
    for obj in args.build:
        real(obj.resolve(strict=True))
    for part in args.part or PARTS:
        with tempfile.TemporaryDirectory(prefix="lasting-check-") as tmp:
            if part == "names":
                names(Path(tmp).resolve(), src)
                continue
            lab = Lab(Path(tmp).resolve(), src, part, "address,undefined")
            print(part, flush=True)
            for step in (store, apart, inputs, distrust):
                step(lab)


if __name__ == "__main__":
    main()
