#!/usr/bin/env python3
"""Build a private LLVM 15.0.7 prefix for DXMT on macOS 14 or newer."""

import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


SOURCE = "llvm-project-15.0.7.src"
SHA256 = "8b5fcb24b4128cf04df1b0b9410ce8b1a729cb3c544e6da885d234280dedeac6"
TARGET = "14.0"
# Keep the link order from the pinned DXMT src/airconv/meson.build.
COMPONENTS = """
LLVMPasses LLVMTarget LLVMObjCARCOpts LLVMCoroutines LLVMipo LLVMInstrumentation
LLVMVectorize LLVMLinker LLVMIRReader LLVMAsmParser LLVMFrontendOpenMP
LLVMScalarOpts LLVMInstCombine LLVMAggressiveInstCombine LLVMTransformUtils
LLVMBitWriter LLVMAnalysis LLVMProfileData LLVMSymbolize LLVMDebugInfoPDB
LLVMDebugInfoMSF LLVMDebugInfoDWARF LLVMObject LLVMTextAPI LLVMMCParser LLVMMC
LLVMDebugInfoCodeView LLVMBitReader LLVMCore LLVMRemarks LLVMBitstreamReader
LLVMBinaryFormat LLVMSupport LLVMDemangle
""".split()
DISABLED = """
LLVM_ENABLE_ZSTD LLVM_INCLUDE_TESTS LLVM_INCLUDE_EXAMPLES LLVM_INCLUDE_BENCHMARKS
LLVM_INCLUDE_DOCS LLVM_INCLUDE_UTILS LLVM_BUILD_TOOLS LLVM_ENABLE_BINDINGS
LLVM_ENABLE_LIBEDIT LLVM_ENABLE_LIBXML2 LLVM_ENABLE_TERMINFO LLVM_ENABLE_FFI
LLVM_ENABLE_LIBPFM LLVM_ENABLE_Z3_SOLVER LLVM_ENABLE_RTTI LLVM_ENABLE_EH
LLVM_BUILD_LLVM_DYLIB BUILD_SHARED_LIBS LLVM_VERSION_PRINTER_SHOW_HOST_TARGET_INFO
""".split()
# LLVM names some values differently in a build without assertions. Names are part of the
# bitcode, so keep the ones of a build with them. The code is the same either way.
NAMES = ("llvm/lib/Transforms/Scalar/SROA.cpp", "#ifndef NDEBUG\n    StringRef OldName", "#if 1\n    StringRef OldName",
         "#ifndef NDEBUG\n                          Twine(OldName)", "#if 1\n                          Twine(OldName)")
PROBE = """\
#include <llvm/IR/LLVMContext.h>
#include <llvm/IR/Module.h>
int main() {
    llvm::LLVMContext context;
    llvm::Module module("dxmt", context);
    return !module.empty();
}
"""


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def sha256(stream, copy=None):
    digest = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(chunk)
        if copy is not None:
            copy.write(chunk)
    return digest.hexdigest()


def tool(name):
    path = shutil.which(name)
    require(path, f"Expected {name} on PATH")
    return Path(path).absolute()


def keep_names(src):
    path, *changes = NAMES
    text = (src / path).read_text(encoding="utf-8")
    for old, new in zip(changes[::2], changes[1::2]):
        require(text.count(old) == 1, f"Unexpected source of {path}")
        text = text.replace(old, new)
    (src / path).write_text(text, encoding="utf-8")


def verify(out, env, target):
    prefix, checks = out / "prefix", out / "checks"
    checks.mkdir()
    config = prefix / "include/llvm/Config/llvm-config.h"
    require('#define LLVM_VERSION_STRING "15.0.7"' in config.read_text().splitlines(),
            "Expected LLVM 15.0.7")
    checked = (config.parent / "abi-breaking.h").read_text().splitlines()
    require("#define LLVM_ENABLE_ABI_BREAKING_CHECKS 0" in checked, "Expected LLVM without assertions")

    def check_arch(path):
        arch = subprocess.check_output(["/usr/bin/lipo", "-archs", path], env=env, text=True)
        require(arch.strip() == target, f"Expected {target} at {path}, got {arch.strip()}")

    archives = [prefix / "lib" / f"lib{name}.a" for name in COMPONENTS]
    with (checks / "archives.sha256").open("w") as manifest:
        for archive in archives:
            check_arch(archive)
            with archive.open("rb") as stream:
                print(sha256(stream), archive.relative_to(out), sep="  ", file=manifest)

    probe = checks / "probe"
    subprocess.run(["/usr/bin/clang++", "-arch", target, "-std=c++20", "-O2",
                    "-fno-exceptions", "-funwind-tables", "-fno-rtti", "-I", prefix / "include",
                    "-x", "c++", "-", "-x", "none", "-o", probe, *archives,
                    "-lm", "-lz", "-lcurses", "-lxml2"], input=PROBE, text=True, check=True,
                   cwd=out, env=env)
    check_arch(probe)
    deps = subprocess.check_output(["/usr/bin/otool", "-L", probe], env=env, text=True)
    (checks / "probe.dependencies").write_text(deps)
    for entry in deps.splitlines()[1:]:
        require(entry.strip().startswith(("/usr/lib/", "/System/Library/")),
                f"Unexpected runtime dependency {entry.strip()}")
    subprocess.run(["/usr/bin/arch", "-" + target, probe], check=True, cwd=out, env=env)


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog=(
        "Requires the macOS command line tools, cmake and ninja on PATH. The x86_64 link "
        "probe on Apple silicon requires Rosetta. Uses local inputs only."))
    parser.add_argument("--arch", choices=("x86_64", "arm64"), default="x86_64",
                        help="Use x86_64 for Wine or arm64 for the native Metal lab")
    parser.add_argument("--archive", type=Path, required=True, help=f"Local {SOURCE}.tar.xz")
    parser.add_argument("--output", type=Path, required=True, help="New directory for sources, build and prefix")
    parser.add_argument("--jobs", type=int, default=5, help="Parallel Ninja jobs (default 5)")
    args = parser.parse_args()
    require(args.jobs > 0, "Use a positive job count")
    require(not args.output.is_symlink() and not args.output.exists(), "Use a new output directory")
    require(args.archive.is_file() and not args.archive.is_symlink(), f"Expected a regular file at {args.archive}")
    out = args.output.resolve()
    cmake, ninja = tool("cmake"), tool("ninja")
    src, obj, prefix = out / "src", out / "build", out / "prefix"
    env = dict(PATH="/usr/bin:/bin:/usr/sbin:/sbin", HOME=str(out), TMPDIR=str(out / "tmp"),
               XDG_CACHE_HOME=str(out / "cache"), PYTHONPYCACHEPREFIX=str(out / "cache/python"),
               CLANG_MODULE_CACHE_PATH=str(out / "cache/clang"), MACOSX_DEPLOYMENT_TARGET=TARGET)

    # Extract the exact bytes checked, even if the original file changes during the build.
    with tempfile.TemporaryFile() as snapshot:
        with args.archive.open("rb") as stream:
            require(sha256(stream, snapshot) == SHA256, f"Bad SHA-256 for {SOURCE}.tar.xz")
        snapshot.seek(0)
        out.mkdir(mode=0o700, parents=True)
        for directory in (src, out / "tmp", out / "cache"):
            directory.mkdir()
        env["SDKROOT"] = subprocess.check_output(
            ["/usr/bin/xcrun", "--sdk", "macosx", "--show-sdk-path"], text=True, env=env).strip()
        subprocess.run(["/usr/bin/tar", "-xf", "-", "-C", src, "--strip-components=1",
                        f"{SOURCE}/llvm", f"{SOURCE}/cmake"], stdin=snapshot, check=True, env=env)
    keep_names(src)

    subprocess.run([cmake, "-G", "Ninja", "-S", src / "llvm", "-B", obj,
                    f"-DCMAKE_MAKE_PROGRAM={ninja}", "-DCMAKE_POLICY_VERSION_MINIMUM=3.5",
                    f"-DCMAKE_INSTALL_PREFIX={prefix}", "-DCMAKE_BUILD_TYPE=Release",
                    "-DCMAKE_C_COMPILER=/usr/bin/clang", "-DCMAKE_CXX_COMPILER=/usr/bin/clang++",
                    f"-DCMAKE_OSX_ARCHITECTURES={args.arch}", f"-DCMAKE_OSX_DEPLOYMENT_TARGET={TARGET}",
                    f"-DCMAKE_OSX_SYSROOT={env['SDKROOT']}", f"-DLLVM_HOST_TRIPLE={args.arch}-apple-darwin",
                    "-DLLVM_ENABLE_ASSERTIONS=OFF", "-DLLVM_TARGETS_TO_BUILD=", "-DLLVM_ENABLE_ZLIB=ON",
                    "-DBUG_REPORT_URL=https://github.com/3Shain/dxmt", "-DPACKAGE_VENDOR=DXMT",
                    *(f"-D{key}=OFF" for key in DISABLED)], check=True, cwd=out, env=env)
    subprocess.run([ninja, "-C", obj, "-j", str(args.jobs), "install-llvm-headers",
                    *(f"install-{name}" for name in COMPONENTS)], check=True, cwd=out, env=env)
    licenses = prefix / "share/licenses/llvm"
    licenses.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src / "llvm/LICENSE.TXT", licenses / "LICENSE.TXT")
    verify(out, env, args.arch)
    print(f"Verified {len(COMPONENTS)} {args.arch} static libraries and link probe in {out}")
    script = "native.py" if args.arch == "arm64" else "build.py"
    print(f"LLVM prefix for {script} --llvm", prefix)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error)) from None
