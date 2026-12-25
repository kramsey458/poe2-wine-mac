#!/usr/bin/env python3
"""Build the local evaluation launcher from owner-supplied inputs."""
from __future__ import annotations

import argparse
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import plistlib
import pwd
import shutil
import subprocess
import sys
import tempfile
import uuid

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent
sys.path[:0] = [str(HERE), str(SOURCE / "engine")]
import client
import graphics
import receipt
from build import check_host
from assemble import require

VERSION = "0.1.0"
HOME = Path(pwd.getpwuid(os.getuid()).pw_dir)
BASE = HOME / "Library/Application Support/PoE Wine"
APP = HOME / "Applications/PoE 2 Wine.app"
BINARY = Path("Contents/MacOS/PoEWine")
TOOLCHAIN = ["/usr/bin/xcrun", "swiftc", "-swift-version", "6", "-target",
             "arm64-apple-macosx26.0", "-warnings-as-errors"]
SIZES = ("2560x1440", "2304x1296", "1920x1080", "1600x900", "1280x720")


def inputs(args):
    if args.apple_lib and args.game:
        return args.apple_lib.resolve(), args.game.resolve(), args.size or SIZES[0]
    require(not (args.apple_lib or args.game), "Specify both --apple-lib and --game or choose them in Finder.")
    with tempfile.TemporaryDirectory() as folder:
        exe = Path(folder) / "Select"
        subprocess.run([*TOOLCHAIN, HERE / "Select.swift", "-o", exe], check=True)
        result = subprocess.run([exe], stdout=subprocess.PIPE)
        if result.returncode == 2:
            raise SystemExit(0)
        result.check_returncode()
        info = json.loads(result.stdout)
    volume = Path(info["apple"]).resolve()
    lib = next((p for p in (volume / "redist/lib", volume / "lib", volume)
                if (p / "external/D3DMetal.framework").is_dir()), None)
    require(lib, "Choose the mounted evaluation environment with its redist folder.")
    return lib, Path(info["game"]).resolve(), args.size or info["size"]


def runtime(engine):
    files = receipt.verify_build(engine)["files"].copy()
    lib = engine / "lib"
    graphics.verify(lib, original=False)
    for name, digest in graphics.BRIDGES.items():
        files[f"lib/wine/x86_64-windows/{name}.dll"] = digest
    for name, (_, digest) in graphics.SIGNED.items():
        suffix = "/Versions/A/D3DMetal" if name.endswith(".framework") else ""
        files["lib/external/" + name + suffix] = digest
    for dep in sorted(lib.glob("*.dylib")):
        require(dep.resolve() == dep and dep.is_file(), "Unexpected Wine library.")
        files["lib/" + dep.name] = hashlib.sha256(dep.read_bytes()).hexdigest()
    return files


def application(app, engine):
    binary = app / BINARY
    binary.parent.mkdir(parents=True)
    resources = app / "Contents/Resources"
    resources.mkdir()
    (resources / "Runtime.json").write_text(json.dumps(runtime(engine), sort_keys=True, indent=2) + "\n")
    for name in ("LICENSE", "NOTICE.md", "README.md"):
        shutil.copyfile(SOURCE / name, resources / name)
    subprocess.run([*TOOLCHAIN, "-O", *sorted((SOURCE / "launcher").glob("*.swift")), "-o", binary], check=True)
    info = dict(CFBundleName="PoE 2 Wine", CFBundleDisplayName="PoE 2 Wine",
                CFBundleExecutable=binary.name, CFBundleIdentifier="org.poe2-wine-mac.launcher",
                CFBundlePackageType="APPL", LSMinimumSystemVersion="26.0", LSUIElement=True,
                CFBundleVersion=VERSION, CFBundleShortVersionString=VERSION, NSHighResolutionCapable=True)
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps(info))
    subprocess.run(["/usr/bin/codesign", "--sign", "-", app], check=True)
    verify_app(app)


def verify_app(app):
    require(app.resolve() == app and (app / BINARY).is_file(), "The local launcher is missing.")
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", "--deep", app], check=True)
    supplied = json.loads((app / "Contents/Resources/Runtime.json").read_bytes())
    require(isinstance(supplied, dict) and supplied.get("bin/wine"), "Missing runtime receipt.")


def publish(source, dest, swap=False):
    # Use RENAME_EXCL for a fresh install and RENAME_SWAP for a checked update.
    rename = ctypes.CDLL(None, use_errno=True).renamex_np
    rename.argtypes = ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32
    rename.restype = ctypes.c_int
    if rename(os.fsencode(source), os.fsencode(dest), 0x02 if swap else 0x04) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(dest))


def refresh():
    """A launcher-only update must leave the Windows drive and engine untouched."""
    require(BASE.is_dir() and not running_game(), "Close the game before updating the launcher.")
    verify_app(APP)
    with tempfile.TemporaryDirectory(dir=APP.parent, prefix=".poe-") as bundle:
        candidate = Path(bundle) / APP.name
        application(candidate, BASE / "Engine")
        manifest = Path("Contents/Resources/Runtime.json")
        require((candidate / manifest).read_bytes() == (APP / manifest).read_bytes(),
                "This update requires the same engine. No files were replaced.")
        subprocess.run([candidate / BINARY, "--check"], check=True)
        with (BASE / "launch.lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            archive = BASE / "Releases"
            require(archive.resolve() == archive, "Expected a local releases folder.")
            archive.mkdir(exist_ok=True)
            info = plistlib.loads((APP / "Contents/Info.plist").read_bytes())
            version = info["CFBundleShortVersionString"]
            require(version and all(c.isdigit() or c == "." for c in version), "Unexpected launcher version.")
            backup = archive / f"PoE-Wine-{version}-{uuid.uuid4().hex[:10]}.zip"
            subprocess.run(["/usr/bin/ditto", "-c", "-k", "--keepParent", APP, backup], check=True)
            subprocess.run(["/usr/bin/unzip", "-tq", backup], check=True)
            publish(candidate, APP, swap=True)
            try:
                verify_app(APP)
            except BaseException:
                publish(candidate, APP, swap=True)
                raise
            print("Previous launcher saved in", backup)
    print("Installed launcher", VERSION)


def install(args):
    apple, game, size = inputs(args)
    require(size in SIZES, "Unsupported initial window size.")
    print("Verifying the local Apple environment and Windows client…", flush=True)
    mode = client.identify(game)
    if mode == "import":
        require((game / "Content.ggpk").stat().st_dev == BASE.parent.stat().st_dev,
                "Choose a game on the same APFS volume as your home folder or use the Windows installer.")
    graphics.verify(apple, original=True)
    if args.wine:
        engine = args.wine.resolve()
    else:
        work = HOME / "poe-wine-build"
        engine = work / "engine"
        if not work.exists():
            subprocess.run(["/usr/bin/python3", "-IB", SOURCE / "engine/build.py", work], check=True)
        else:
            require((engine / receipt.NAME).is_file(),
                    "A previous build folder exists. Supply --wine with a completed build or move the unfinished build aside.")
            print("Using the existing local build in", work, flush=True)
    build = receipt.verify_build(engine)
    require(build["wow64"] or mode == "import", "The standalone installer requires the standard dual-architecture build.")
    require(not (engine / "lib/external").exists(), "Use an original build before adding graphics files.")
    require(not running_game(), "Close the game and its patcher before importing files.")
    width, height = map(int, size.split("x"))
    print("Staging a new local profile…", flush=True)
    with tempfile.TemporaryDirectory(dir=BASE.parent, prefix=".poe-") as staging:
        profile = Path(staging) / "Profile"
        profile.mkdir()
        client.profile(profile, pwd.getpwuid(os.getuid()).pw_name, width, height)
        client.import_client(game, profile / "Prefix/drive_c")
        copied = profile / "Engine"
        if engine.stat().st_dev == profile.stat().st_dev:
            subprocess.run(["/bin/cp", "-cR", engine, copied], check=True)
        else:
            shutil.copytree(engine, copied, symlinks=True)
        graphics.stage(apple, copied)
        with tempfile.TemporaryDirectory(dir=APP.parent, prefix=".poe-") as bundle:
            app = Path(bundle) / APP.name
            print("Compiling the Mac launcher…", flush=True)
            application(app, copied)
            publish(profile, BASE)
            publish(app, APP)


def running_game():
    names = subprocess.check_output(["/bin/ps", "-xww", "-o", "comm="])
    return any(line.replace(b"\\", b"/").strip().rsplit(b"/", 1)[-1].lower() in
               {b"pathofexile.exe", b"pathofexile_x64.exe", b"pathofexile2installer.exe", b"pathofexile2.exe",
                b"pathofexile.tmp", b"pathofexile_x64.tmp",
                b"pathofexilesteam.exe", b"pathofexile_x64steam.exe"} for line in names.splitlines())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wine", type=Path, help="An unmodified local engine produced by engine/build.py")
    parser.add_argument("--apple-lib", type=Path, help="Mounted Apple evaluation environment redist/lib folder")
    parser.add_argument("--game", type=Path, help="Official Windows installer or existing standalone game directory")
    parser.add_argument("--size", choices=SIZES, help="Initial window size in pixels for a new profile")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Verify the current installation without running Wine")
    mode.add_argument("--refresh-launcher", action="store_true", help="Update only the app, preserving the previous build")
    args = parser.parse_args()
    os.umask(0o077)
    check_host()
    for dest in (BASE, APP):
        require(dest.resolve() == dest, "Expected a local, unlinked destination.")
    if args.check or args.refresh_launcher:
        require(not any((args.wine, args.apple_lib, args.game, args.size)), "Do not mix install and verification options.")
    if args.refresh_launcher:
        refresh()
        return
    if args.check:
        verify_app(APP)
        runtime(BASE / "Engine")
        subprocess.run([APP / BINARY, "--check"], check=True)
        return
    for dest in (BASE.parent, APP.parent):
        dest.mkdir(parents=True, exist_ok=True)
    require(not running_game(), "Close any running game before setup.")
    fresh = not BASE.exists() and not APP.exists()
    if fresh:
        install(args)
    else:
        require(not any((args.wine, args.apple_lib, args.game, args.size)),
                "The local profile already exists. Nothing was replaced. Use --check to verify it.")
        require(BASE.is_dir(), "Move the unrelated PoE 2 Wine.app aside before setup.")
        if not APP.exists():
            with tempfile.TemporaryDirectory(dir=APP.parent, prefix=".poe-") as stage:
                app = Path(stage) / APP.name
                application(app, BASE / "Engine")
                publish(app, APP)
    verify_app(APP)
    if not (BASE / "prepared").is_file():
        print("Initializing Wine and the local Windows drive…", flush=True)
        subprocess.run([APP / BINARY, "--prepare"], check=True)
    subprocess.run([APP / BINARY, "--check"], check=True)
    if fresh and (BASE / "Prefix/drive_c" / client.INSTALLER).exists():
        print("On first launch choose the default game folder. The app follows the installer into the game.")
    print("Launcher:", APP)
    if not (args.apple_lib or args.game):
        subprocess.run(["/usr/bin/open", "-R", APP], check=True)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(f"Setup stopped. {error}")
