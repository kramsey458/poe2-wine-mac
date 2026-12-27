#!/usr/bin/env python3
"""Build Wine for the standalone client. No game or Apple graphics files are installed."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from assemble import VERSION, assemble, fetch, require
from receipt import GAME_APP, GAME_INFO, RELEASE, record

SYSTEM = "/usr/bin:/bin:/usr/sbin:/sbin"
LIBS = ("gnutls.30", "tasn1.6", "gmp.10", "hogweed.7", "nettle.9", "SDL2-2.0.0", "freetype.6")


def check_host():
    require(sys.platform == "darwin" and os.uname().machine == "arm64" and os.getuid() != 0,
            "Run as a regular user in a native Apple silicon terminal.")
    require(int(tool("/usr/bin/sw_vers", "-productVersion").split(".")[0]) >= 26, "Use macOS 26 or later.")
    require(subprocess.run(["/usr/bin/arch", "-x86_64", "/usr/bin/true"]).returncode == 0,
            "Install Apple's Rosetta before building Wine.")
    require(subprocess.run(["/usr/bin/xcrun", "--find", "swiftc"], stdout=subprocess.DEVNULL).returncode == 0,
            "Install the Xcode command line tools before building.")
    sdk = tool("/usr/bin/xcrun", "--sdk", "macosx", "--show-sdk-version")
    require(int(sdk.split(".")[0]) >= 26, "Select a macOS 26 or newer SDK.")


def downloads(cache, win64_only=False, offline=False):
    cache.mkdir(parents=True, exist_ok=True)
    def item(line):
        key, sha, url = line.split()
        return key, fetch(cache, url.rsplit("/", 1)[1], url, sha, offline)
    lines = (HERE / "sources.lock").read_text().splitlines()
    with ThreadPoolExecutor(max_workers=4) as pool:
        return dict(pool.map(item, (line for line in lines if line and not line.startswith("#")
                                    and not (win64_only and line.startswith("gecko32 ")))))


def tool(*cmd):
    return subprocess.check_output(cmd, env={"PATH": SYSTEM}, text=True).strip()


def bundle(install, deps, support):
    lib = install / "lib"
    for name in ("mono", "gecko"):
        shutil.copytree(support / "share/wine" / name, install / "share/wine" / name, symlinks=True)
    shutil.copy2(support / "lib/libMoltenVK.dylib", lib)
    for name in LIBS:
        target = lib / ("lib" + name + ".dylib")
        shutil.copy2(deps / "lib" / target.name, target)
        target.chmod(0o755)
        changes = ["-id", "@loader_path/" + target.name]
        for entry in tool("/usr/bin/otool", "-L", target).splitlines()[2:]:
            path = entry.strip().split(" (compatibility", 1)[0]
            if path.startswith(str(deps / "lib") + "/"):
                changes.extend(["-change", path, "@loader_path/" + Path(path).name])
            else:
                require(path.startswith(("/usr/lib/", "/System/Library/")), "Unexpected dependency " + path)
        subprocess.run(["/usr/bin/install_name_tool", *changes, target], check=True)
        subprocess.run(["/usr/bin/codesign", "-f", "-s", "-", target], check=True)
    for file in lib.glob("*.dylib"):
        for entry in tool("/usr/bin/otool", "-L", file).splitlines()[1:]:
            path = entry.strip().split(" (compatibility", 1)[0]
            if path.startswith("@loader_path/"):
                require((lib / Path(path).name).is_file(), "Unresolved runtime dependency " + path)
    require(tool(install / "bin/wine", "--version") == VERSION, "Unexpected Wine build")


def game_host(install, target, env):
    app = install / GAME_APP
    plist = app / "Contents/Info.plist"
    exe = app / "Contents/MacOS/wine"
    exe.parent.mkdir(parents=True)
    loader = target / "loader"
    info = plistlib.loads((loader / "wine_info.plist").read_bytes())
    info.update(GAME_INFO, CFBundleName="PoE 2 Wine Game", CFBundleDisplayName="PoE 2 Wine Game",
                CFBundleVersion="1", CFBundleShortVersionString=RELEASE, LSSupportsGameMode=True,
                NSHighResolutionCapable=True)
    info.pop("LSUIElement", None)
    info.pop("CFBundleSignature", None)
    plist.write_bytes(plistlib.dumps(info))
    # Relink Wine's loader with the same reserved address range and the nested
    # app's path back to lib. Pass the plist as one linker argument even with commas.
    subprocess.run(["/usr/bin/clang", "-arch", "x86_64", "-o", exe, loader / "main.o",
                    "-Wl,-segalign,0x1000,-pagezero_size,0x1000",
                    "-Wl,-sectcreate,__TEXT,__info_plist", "-Xlinker", plist,
                    "-Wl,-no_pie,-image_base,0x200000000,-no_huge,-no_fixup_chains",
                    "-Wl,-segalign,0x1000,-segaddr,WINE_RESERVE,0x1000",
                    "-Wl,-headerpad_max_install_names", "-Wl,-rpath,@loader_path/../../../../.."],
                   env=env, check=True)
    subprocess.run(["/usr/bin/codesign", "--sign", "-", app], env=env, check=True)


def build(work, cache, mirror, jobs, win64_only=False, offline=False, *, lab_grid=False):
    src, deps, native = work / "wine", work / "deps", work / "native"
    install, target = work / "engine", work / "target"
    work.mkdir(mode=0o700)
    for path in (target, deps / "lib", deps / "include", work / "support"):
        path.mkdir(parents=True)
    print("Assembling the Wine sources…", flush=True)
    assemble(src, cache, mirror, offline, lab_grid=lab_grid)
    print("Checking dependency downloads…", flush=True)
    archives = downloads(cache, win64_only, offline)

    env = dict(LC_ALL="C", PATH=f"{native}/bin:{SYSTEM}", MAKE="/usr/bin/make",
               HOME=str(Path.home()), SDKROOT=tool("/usr/bin/xcrun", "--sdk", "macosx", "--show-sdk-path"),
               MACOSX_DEPLOYMENT_TARGET="26.0")
    def run(folder, name, *args):
        log = work / (name + ".log")
        with log.open("ab") as out:
            result = subprocess.run(args, cwd=folder, env=env, stdout=out, stderr=subprocess.STDOUT)
        require(not result.returncode, "Build stopped. See " + str(log))

    def unpack(name):
        folder = work / name
        folder.mkdir()
        run(folder, name, "tar", "-xf", archives[name], "--strip-components", "1")
        return folder

    def package(name, *options, host=False):
        print("Building", name, flush=True)
        folder = unpack(name)
        args = [] if host else ["--build=x86_64-apple-darwin", "--host=x86_64-apple-darwin",
                                "--enable-shared", "--disable-static"]
        run(folder, name, "/bin/bash", "./configure", "--prefix=" + str(native if host else deps),
            *args, *options)
        run(folder, name, "make", f"-j{jobs}")
        run(folder, name, "make", "install")

    package("bison", "--disable-nls", host=True)
    package("pkgconf", host=True)
    link = native / "bin/pkg-config"
    if not link.exists():
        link.symlink_to("pkgconf")
    llvm = unpack("llvm")
    env.update(CC="clang -arch x86_64", CXX="clang++ -arch x86_64", OBJC="clang -arch x86_64",
               CFLAGS="-O3", CXXFLAGS="-O3", CPPFLAGS="-I" + str(deps / "include"),
               LDFLAGS=f"-L{deps}/lib -Wl,-headerpad_max_install_names",
               PKG_CONFIG_PATH=str(deps / "lib/pkgconfig"))
    package("gmp", "--enable-fat")
    package("nettle", "--disable-documentation", "--disable-openssl")
    package("libtasn1", "--disable-doc", "--disable-nls")
    package("gnutls", "--with-included-unistring", "--without-p11-kit", "--without-idn",
            "--without-zlib", "--without-zstd", "--without-brotli", "--disable-doc", "--disable-tools",
            "--disable-tests", "--disable-cxx", "--disable-nls")
    run(deps, "headers", "tar", "-xf", archives["vulkan-headers"], "--strip-components", "1",
        "Vulkan-Headers-vulkan-sdk-1.4.370.0/include")
    package("freetype", "--without-png", "--without-brotli", "--without-bzip2", "--without-harfbuzz",
            "--without-zlib")
    package("sdl2", "--disable-tests", "--disable-video-x11", "--disable-video-wayland")
    support = work / "support"
    for package_name in ("mono", "gecko64", "gecko32"):
        if package_name in archives:
            folder = support / "share/wine" / ("mono" if package_name == "mono" else "gecko")
            folder.mkdir(parents=True, exist_ok=True)
            run(folder, "support", "tar", "-xf", archives[package_name])
    (support / "lib").mkdir()
    run(support / "lib", "support", "tar", "-xf", archives["moltenvk"], "--strip-components", "5",
        "MoltenVK/MoltenVK/dynamic/dylib/macOS/libMoltenVK.dylib")
    shutil.copy2(support / "lib/libMoltenVK.dylib", deps / "lib")
    # The macOS 27 SDK exposes pipe2 even for the macOS 26 deployment target.
    # Use Wine's portable pipe implementation on both systems.
    env.update(PATH=env["PATH"] + ":" + str(llvm / "bin"), ac_cv_func_pipe2="no", CFLAGS="-O3 -gline-tables-only",
               OBJCFLAGS="-O3", CROSSCFLAGS="-O3", LDFLAGS=env["LDFLAGS"] + " -Wl,-rpath,@loader_path/../..",
               ac_cv_lib_soname_MoltenVK="libMoltenVK.dylib", ac_cv_lib_soname_gnutls="libgnutls.30.dylib",
               ac_cv_lib_soname_freetype="libfreetype.6.dylib", ac_cv_lib_soname_SDL2="libSDL2-2.0.0.dylib")
    print("Building", VERSION, "· This is the longest step. See", work / "wine.log", flush=True)
    run(target, "wine", src / "configure", "--prefix=" + str(install),
        "--build=x86_64-apple-darwin" + os.uname().release,
        "--enable-win64" if win64_only else "--enable-archs=i386,x86_64", "--with-mingw=llvm-mingw",
        "--disable-tests", "--without-x", "--without-wayland", "--without-alsa", "--without-usb",
        "--without-gstreamer", "--without-cups", "--without-ffmpeg", "--without-pcap", "--without-gphoto",
        "--without-dbus", "--without-sane", "--with-coreaudio", "--with-vulkan", "--with-sdl",
        "--with-freetype", "--with-gnutls")
    run(target, "wine", "make", f"-j{jobs}", "-s")
    run(target, "wine", "make", f"-j{jobs}", "-s", "install-lib")
    bundle(install, deps, support)
    game_host(install, target, env)
    record(install, src, lab_grid=lab_grid)
    print("Engine", install)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path, help="New build directory without spaces")
    parser.add_argument("--cache", type=Path, default=Path.home() / "Library/Caches/PoE Wine/Sources")
    parser.add_argument("--mirror", type=Path, help="Prior build's wine directory or a combined source mirror")
    parser.add_argument("--offline", action="store_true", help="Use only --mirror and the verified local cache")
    parser.add_argument("--lab-grid", action="store_true", help="Build the isolated DXMT display grid experiment")
    parser.add_argument("--win64-only", action="store_true", help="Smaller build for an installed 64-bit client")
    parser.add_argument("--jobs", type=int, default=min(os.cpu_count() or 4, 12))
    args = parser.parse_args()
    os.umask(0o077)
    check_host()
    require(not args.offline or (args.mirror and args.mirror.is_dir()), "Offline mode needs a local --mirror.")
    require(1 <= args.jobs <= 64, "Invalid job count")
    directory = args.work.resolve()
    require(all(c.isalnum() or c in "/._-" for c in str(directory)), "Use a simple path without spaces")
    build(directory, args.cache.resolve(), args.mirror.resolve().as_uri() if args.mirror else None,
          args.jobs, args.win64_only, args.offline, lab_grid=args.lab_grid)
