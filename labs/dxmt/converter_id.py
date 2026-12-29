#!/usr/bin/env python3
"""Name the shader converter by the code that the linker takes from it (patch 90).

Meson runs this on every build, after the converter was compiled and before the
bridge that stores its results is. build.py runs --check on the finished bridge.
Without a name the bridge keeps the key of patch 59, which is its own identity."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import shlex
import struct
import subprocess
import sys

# Code of the bridge between a request and the converter, from a line to a line.
# Everything else in that file can change without changing a stored shader.
SECTIONS = (('#include "stage_store.h"', "static NTSTATUS\n_MTLCommandEncoder_setLabel("),
            ("static NTSTATUS\nthunk_SM50GetArgumentsInfo(", "static inline void *\nUInt32ToPtr("))
# LLVM asks for these only to find files and to draw on a terminal. They differ
# between two ways to start the same game, and would then split its store.
PLACES = {"HOME", "PATH", "PWD", "TEMP", "TEMPDIR", "TMP", "TMPDIR", "COLUMNS", "TERM"}
NAME = re.compile(r'#define DXMT_CONVERTER_ID "([0-9a-f]{64})"\n')


def require(ok, message):
    if not ok:
        raise ValueError(message)


def members(data, path):
    """Names and contents of a static library, without dates and owners."""
    require(data[:8] == b"!<arch>\n", f"{path} is no ordinary static library")
    at, out = 8, []
    while at < len(data):
        head = data[at:at + 60]
        require(len(head) == 60 and head[58:] == b"`\n", f"{path} is damaged")
        name, size = head[:16].rstrip(), int(head[48:58])
        body = data[at + 60:at + 60 + size]
        require(len(body) == size, f"{path} is cut off")
        if name.startswith(b"#1/"):
            length = int(name[3:])
            name, body = body[:length].rstrip(b"\0"), body[length:]
        # The table of contents only repeats what the members say.
        if not name.startswith(b"__.SYMDEF"):
            out.append((name, body))
        at += 60 + size + size % 2
    require(out, f"{path} is empty")
    return out


def words(body):
    """Every text constant of an object file that could name an environment variable."""
    require(body[:4] == b"\xcf\xfa\xed\xfe", "The converter holds something else than 64-bit Mac code")
    # Ours anywhere, and any name with an underscore, because an array of characters is no text constant for the compiler.
    found = set(re.findall(rb"DXMT_[A-Z0-9_]+", body)) | set(re.findall(rb"(?<![A-Za-z0-9_$.])[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+(?=\0)", body))
    at = 32
    for _ in range(struct.unpack_from("<I", body, 16)[0]):
        command, size = struct.unpack_from("<II", body, at)
        if command == 0x19:  # LC_SEGMENT_64
            for section in range(at + 72, at + 72 + 80 * struct.unpack_from("<I", body, at + 64)[0], 80):
                length, offset = struct.unpack_from("<QI", body, section + 40)
                if body[section + 64] == 2:  # S_CSTRING_LITERALS
                    found.update(w for w in body[offset:offset + length].split(b"\0") if re.fullmatch(rb"[A-Z][A-Z0-9_]{2,63}", w))
        at += size
    return {w.decode() for w in found}


def libraries(arguments):
    """The static libraries of a link, found as Apple's linker finds them."""
    folders = [Path(a[2:]) for a in arguments if a.startswith("-L")]
    out = []
    for a in arguments:
        if a.startswith("-L"):
            continue
        if not a.startswith("-l"):
            require(a.endswith(".a"), f"{a} is no static library")
            out.append(Path(a))
            continue
        found = [f / f"lib{a[2:]}{end}" for f in folders for end in (".tbd", ".dylib", ".a") if (f / f"lib{a[2:]}{end}").exists()]
        # One that is in none of the folders belongs to macOS, whose build is in the key.
        if found:
            require(found[0].suffix == ".a", f"{found[0]} is not linked in, so it can change later")
            out.append(found[0])
    return out


def identify(bridge, converter, arguments):
    """The name, and every word in the converter that could be an environment variable."""
    whole = hashlib.sha256(b"DXMT converter, format 1")

    def add(name, data):
        whole.update(len(name).to_bytes(8, "little") + name + hashlib.sha256(data).digest())

    text = (bridge / "winemetal_unix.c").read_text()
    for first, stop in SECTIONS:
        require(text.count(first) == 1 and stop in text[text.index(first):], f"winemetal_unix.c has changed around {first!r}")
        start = text.index(first)
        add(first.encode(), text[start:text.index(stop, start)].encode())
    for path in (bridge / "stage_store.h", bridge.parent / "airconv_thunks.h", bridge.parents[1] / "airconv/airconv_public.h"):
        add(path.name.encode(), path.read_bytes())
    asked = set()
    for path in converter:
        for name, body in members(path.read_bytes(), path):
            add(name, body)
            asked |= words(body)
    llvm = libraries(arguments)
    require(any(p.name == "libLLVMCore.a" for p in llvm), "LLVM is not among the linked libraries")
    for path in llvm:
        for name, body in members(path.read_bytes(), path):
            add(name, body)
            if re.search(rb"\0_(secure_)?getenv\0|_NSGetEnviron\0|\0_environ\0|Process6GetEnv", body):
                asked |= words(body) - PLACES
    return whole.hexdigest(), sorted(asked)


def header(bridge, converter, arguments):
    try:
        name, asked = identify(bridge, converter, arguments)
    except (OSError, ValueError, struct.error) as error:
        reason = " ".join(str(error).split())
        print(f"WARNING: the shader converter has no name, so every build keeps its own shader store. {reason}", file=sys.stderr)
        return "// Written by converter_id.py. This converter has no name, so stage_store.h uses the key of the whole build.\n"
    return ("// Written by converter_id.py on every build.\n"
            f'#define DXMT_CONVERTER_ID "{name}"\n'
            "#define DXMT_CONVERTER_WORDS " + " ".join(f'"{w}\\0"' for w in asked) + ' ""\n')


def write(output, text):
    # Meson asks on every build. Only another text compiles and links the bridge again.
    if output.is_file() and output.read_text() == text:
        return
    part = output.with_name(output.name + ".new")
    part.write_text(text)
    os.replace(part, output)


def check(obj):
    """Prove that a finished bridge carries the name of exactly the converter that was linked into it."""
    target = "src/winemetal/unix/winemetal.so"
    graph = (obj / "build.ninja").read_text()
    edge = re.search(rf"^build {re.escape(target)}: \S+ (.*?) \|.*\n((?: .*\n)+)", graph, re.M)
    require(edge, "Meson's build file does not link the bridge as expected")
    linked = shlex.split(re.search(r"^ LINK_ARGS = (.*)$", edge[2], re.M)[1])
    own = [f"{target}.p/{name}.c.o" for name in ("winemetal_unix", "cache")]
    converter = ["src/airconv/darwin/libairconv.a", "libs/DXBCParser/libDXBCParserNative.a"]
    parts = [p for p in [*edge[1].split(), *linked] if p.endswith(".o") or p.endswith(".a") and not os.path.isabs(p)]
    require(sorted(parts) == sorted(own + converter), f"The bridge links other parts than its own code and the converter: {parts}")
    llvm = [a for a in linked if a.startswith(("-L", "-l")) or a.endswith(".a") and os.path.isabs(a)]
    source = Path(shlex.split(re.search(rf"^build {re.escape(own[0])}: \S+ (\S+)", graph, re.M)[1])[0])
    bridge = (obj / source).resolve(strict=True).parent
    text = (obj / "src/winemetal/unix/converter_id.h").read_text()
    require(text == header(bridge, [obj / p for p in converter], llvm),
            "The bridge was built with the name of another converter. Use a fresh build folder")
    # Whatever is not linked in must belong to macOS or to Wine.
    for line in subprocess.check_output(["/usr/bin/otool", "-L", obj / target], text=True).splitlines()[1:]:
        library = line.split()[0]
        require(library.startswith(("/usr/lib/", "/System/Library/")) or library in ("@rpath/winemetal.so", "@rpath/winemac.so", "@rpath/ntdll.so"),
                f"The bridge loads {library}, which has no name in the key")
    name = NAME.search(text)
    require(not name or name[1].encode() in (obj / target).read_bytes(), "The finished bridge does not carry the name of its converter")
    return name and name[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", type=Path, metavar="OBJ", help="Check the bridge in this finished build folder")
    parser.add_argument("--bridge", type=Path, help="Folder of winemetal_unix.c")
    parser.add_argument("--output", type=Path, help="Header to write")
    parser.add_argument("--converter", type=Path, nargs="+", help="Static libraries of the converter")
    parser.add_argument("--link", nargs=argparse.REMAINDER, help="Last. The other arguments of the link")
    args = parser.parse_args()
    if args.check:
        print("Shader converter", check(args.check.resolve(strict=True)) or "without a name")
    else:
        write(args.output, header(args.bridge.resolve(strict=True), args.converter, args.link))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error)) from None
