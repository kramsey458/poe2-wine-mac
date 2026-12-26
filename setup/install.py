#!/usr/bin/env python3
"""Build the local evaluation launcher from owner-supplied inputs."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path
import plistlib
import pwd
import re
import shutil
import stat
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
from assemble import POE_TREE, require

VERSION = receipt.RELEASE
HOME = Path(pwd.getpwuid(os.getuid()).pw_dir)
BASE = HOME / "Library/Application Support/PoE Wine"
RELEASES = BASE / "Releases"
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


def runtime(engine, *, installed=False):
    files = receipt.verify_build(engine, installed=installed)["files"].copy()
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
    info = dict(CFBundleName="PoE 2 Wine", CFBundleDisplayName="PoE 2 Wine", PoEWineEngine=engine.name,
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


def active(app):
    verify_app(app)
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    name = info.get("PoEWineEngine", "Engine")  # First release used a fixed name.
    version = info.get("CFBundleShortVersionString", "")
    require(info.get("CFBundleIdentifier") == "org.poe2-wine-mac.launcher" and
            re.fullmatch(r"Engine(-[0-9a-f]{16})?", name) and re.fullmatch(r"\d+\.\d+\.\d+", version),
            "Unexpected launcher or engine name.")
    engine = BASE / name
    require(engine.resolve() == engine, "Use the original engine folder.")
    expected = json.loads((app / "Contents/Resources/Runtime.json").read_bytes())
    require(runtime(engine, installed=True) == expected, "This engine does not match its signed launcher.")
    return engine, version


def build_engine(source, *, upgrade=False, wow64=True):
    if source:
        engine = source.resolve()
    else:
        key = "poe-wine-build"
        default = HOME / key / "engine"
        # A finished 0.1/0.2 build belongs to the earlier checkout. Leave it
        # intact and use the same versioned work folder as an engine upgrade.
        if not upgrade and (default / receipt.NAME).is_file():
            upgrade = receipt.verify_build(default, installed=True)["tree"] != POE_TREE
        if upgrade:
            key += "-" + POE_TREE[:12] + ("" if wow64 else "-x64")
        work = HOME / key
        engine = work / "engine"
        if not work.exists():
            args = [] if wow64 else ["--win64-only"]
            subprocess.run(["/usr/bin/python3", "-IB", SOURCE / "engine/build.py", work, *args], check=True)
        else:
            require((engine / receipt.NAME).is_file(),
                    "A build folder already exists. Supply --wine with a completed build or move the unfinished build aside.")
            print("Using the local build in", work, flush=True)
    require(engine.resolve() == engine and not (engine / "lib/external").exists(),
            "Use a local Wine build before adding graphics files.")
    return engine, receipt.verify_build(engine)


def copy_engine(engine, dest):
    if engine.stat().st_dev == dest.parent.stat().st_dev:
        subprocess.run(["/bin/cp", "-cR", engine, dest], check=True)
    else:
        shutil.copytree(engine, dest, symlinks=True)


@contextmanager
def idle(current):
    """Share the app's lock, both before a build and at activation."""
    fd = os.open(BASE / "launch.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "r+b", buffering=0) as lock:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid(), "Expected a local session lock.")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Close the launcher, game and companion settings before updating.") from None
        require(current == active(APP), "The launcher changed during setup. Check the current version.")
        # Never stop a Wine process or a script that has unsaved work.
        engine = current[0]
        lib = engine / "lib"
        env = dict(HOME=str(BASE / "Home"), PATH="/usr/bin:/bin", WINEPREFIX=str(BASE / "Prefix"),
                   TMPDIR=str(BASE / "Home/Temp") + "/", WINEMSYNC="1",
                   DYLD_FALLBACK_LIBRARY_PATH=f"{lib}:{lib}/external:/usr/lib")
        try:
            subprocess.run([engine / "bin/wineserver", "-w"], cwd=BASE, check=True, timeout=10, env=env)
        except subprocess.TimeoutExpired:
            raise SystemExit("Close the remaining Wine applications before updating.") from None
        yield


def previous_app(current, app):
    record = RELEASES / (current[0].name + ".rollback")
    require(record.is_file() and record.resolve() == record and record.stat().st_size < 512,
            "No previous app and engine pair is available for this installation.")
    entry = record.read_text().strip().split()
    require(len(entry) == 2 and re.fullmatch(r"PoE-Wine-\d+\.\d+\.\d+-[0-9a-f]{10}\.zip", entry[0]),
            "Invalid rollback record.")
    archive = RELEASES / entry[0]
    require(archive.resolve() == archive and archive.is_file() and archive.stat().st_size <= 32 << 20 and
            hashlib.sha256(archive.read_bytes()).hexdigest() == entry[1], "The saved launcher changed.")
    subprocess.run(["/usr/bin/ditto", "-x", "-k", archive, app.parent], check=True)
    require(active(app)[0] != current[0], "The previous app uses the current engine.")


def activate(candidate, current):
    target = active(candidate)
    subprocess.run([candidate / BINARY, "--check"], check=True)
    with idle(current), tempfile.TemporaryDirectory(dir=RELEASES) as folder:
        require(target == active(candidate), "The candidate changed during setup.")
        backup = RELEASES / f"PoE-Wine-{current[1]}-{uuid.uuid4().hex[:10]}.zip"
        staged = Path(folder) / backup.name
        subprocess.run(["/usr/bin/ditto", "-c", "-k", "--keepParent", APP, staged], check=True)
        subprocess.run(["/usr/bin/unzip", "-tq", staged], check=True)
        publish(staged, backup)
        original = APP.stat()
        if target[0] != current[0]:
            # Prepare the reverse link for the incoming engine before the single
            # commit point. App-only refreshes keep the last engine rollback.
            record = Path(folder) / "rollback"
            record.write_text(f"{backup.name} {hashlib.sha256(backup.read_bytes()).hexdigest()}\n")
            link = RELEASES / (target[0].name + ".rollback")
            previous = os.path.lexists(link)
            require(not previous or (link.is_file() and link.resolve() == link), "Invalid rollback record.")
            # Exchange an existing record into the staging directory until
            # the app check passes. Never discard the old link on a failed swap.
            replacement = record.stat()
        try:
            if target[0] != current[0]:
                publish(record, link, swap=previous)
            publish(candidate, APP, swap=True)
            require(active(APP) == target, "Activation check failed.")
        except BaseException:
            # A signal can arrive just after renamex_np succeeds. If reverting
            # the app fails, keep its new reverse link and the archived launcher.
            if not os.path.samestat(APP.stat(), original):
                require(os.path.samestat(candidate.stat(), original), "The launcher changed during activation.")
                publish(candidate, APP, swap=True)
            if target[0] != current[0] and link.exists() and os.path.samestat(link.stat(), replacement):
                if previous:
                    publish(record, link, swap=True)
                else:
                    link.unlink()
            raise
        print("Previous launcher saved in", backup)
    print("Installed launcher", target[1], "with", target[0].name)


def update(args):
    # Upgrade only this profile. Unlike a fresh import, the updater neither
    # reads nor copies a game installation. The app lock and Wine server wait
    # above protect the entire prefix, even when a script outlives the launcher.
    require(BASE.is_dir() and BASE.stat().st_uid == os.getuid() and not BASE.stat().st_mode & 0o022,
            "Expected a local profile owned by you.")
    current = active(APP)
    engine, _ = current
    require(RELEASES.resolve() == RELEASES, "Expected a local releases folder.")
    RELEASES.mkdir(exist_ok=True)
    old = receipt.verify_build(engine, installed=True)
    if args.refresh_launcher:
        require(old["tree"] == POE_TREE, "This launcher needs the new Wine engine. Use Update.command.")
    if args.update_engine and old["tree"] == POE_TREE and current[1] == VERSION:
        print("Already installed", VERSION, "with", engine.name)
        return
    with idle(current):
        pass  # Release the lock during the build. Activation rechecks it.
    with tempfile.TemporaryDirectory(dir=APP.parent, prefix=".poe-") as folder, \
         tempfile.TemporaryDirectory(dir=BASE, prefix=".engine-") as temp:
        app = Path(folder) / APP.name
        if args.rollback:
            previous_app(current, app)
            activate(app, current)
            return
        if args.update_engine and old["tree"] != POE_TREE:
            engine_name = "Engine-" + uuid.uuid4().hex[:16]
            staged = Path(temp) / engine_name
            source, build = build_engine(args.wine, upgrade=True, wow64=old["wow64"])
            require(build["wow64"] == old["wow64"], "Keep the original Wine architecture for this profile.")
            copy_engine(source, staged)
            graphics.stage(engine / "lib", staged, original=False)
            # Wine compares the whole-second wine.inf time across upgrades.
            inf = staged / "share/wine/wine.inf"
            require(inf.resolve() == inf and inf.is_file(), "Missing Wine setup file.")
            used = {int(f.stat().st_mtime) for f in BASE.glob("Engine*/share/wine/wine.inf") if f.is_file()}
            stamp = BASE / "Prefix/.update-timestamp"
            if stamp.is_file() and stamp.resolve() == stamp and stamp.stat().st_size < 64:
                value = stamp.read_bytes().strip()
                if value.isdigit():
                    used.add(int(value))
            if int(inf.stat().st_mtime) in used:
                newer = max(used) + 1
                os.utime(inf, (newer, newer))
            engine = BASE / engine_name
        else:
            require(not args.wine, "That Wine revision is already installed. Use --refresh-launcher for app changes.")
            staged = engine
        # The signed bundle records only the engine's basename. Build it
        # before publishing so compiler failures leave no installed engine.
        application(app, staged)
        try:
            if engine != current[0]:
                publish(staged, engine)
            activate(app, current)
        except BaseException:
            # A racing update or an interruption after commit must never
            # delete an engine selected by an installed or archived app.
            try:
                if engine != current[0] and not staged.exists() and \
                        not os.path.lexists(RELEASES / (engine.name + ".rollback")) and active(APP) == current:
                    publish(engine, staged)
            except (Exception, SystemExit) as error:
                print("Could not safely remove", engine, error, file=sys.stderr)
            raise


def install(args):
    apple, game, size = inputs(args)
    require(size in SIZES, "Unsupported initial window size.")
    print("Verifying the local Apple environment and Windows client…", flush=True)
    mode = client.identify(game)
    if mode == "import":
        require((game / "Content.ggpk").stat().st_dev == BASE.parent.stat().st_dev,
                "Choose a game on the same APFS volume as your home folder or use the Windows installer.")
    graphics.verify(apple, original=True)
    engine, build = build_engine(args.wine)
    require(build["wow64"] or mode == "import", "The standalone installer requires the standard dual-architecture build.")
    require(not running_game(), "Close the game and its patcher before importing files.")
    width, height = map(int, size.split("x"))
    print("Staging a new local profile…", flush=True)
    with tempfile.TemporaryDirectory(dir=BASE.parent, prefix=".poe-") as staging:
        profile = Path(staging) / "Profile"
        profile.mkdir()
        client.profile(profile, pwd.getpwuid(os.getuid()).pw_name, width, height)
        client.import_client(game, profile / "Prefix/drive_c")
        copied = profile / "Engine"
        copy_engine(engine, copied)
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
                b"pathofexile.tmp", b"pathofexile_x64.tmp", b"client.exe",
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
    mode.add_argument("--update-engine", action="store_true", help="Upgrade the app and Wine together")
    mode.add_argument("--rollback", action="store_true", help="Restore the previous local app and Wine pair")
    args = parser.parse_args()
    os.umask(0o077)
    check_host()
    for dest in (BASE, APP):
        require(dest.resolve() == dest, "Expected a local, unlinked destination.")
    if args.check or args.refresh_launcher or args.rollback or args.update_engine:
        require(not any((args.apple_lib, args.game, args.size)) and (args.update_engine or not args.wine),
                "Do not mix setup inputs with a check or update.")
        if args.check:
            active(APP)
        else:
            update(args)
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
                # Recover a missing bundle only from an unambiguous supported build.
                builds = []
                for engine in BASE.glob("Engine*"):
                    if re.fullmatch(r"Engine(-[0-9a-f]{16})?", engine.name) and engine.resolve() == engine:
                        try:
                            receipt.verify_build(engine)
                            builds.append(engine)
                        except (OSError, ValueError, SystemExit):
                            continue
                require(len(builds) == 1, "Restore the matching app from Releases before continuing.")
                application(app, builds[0])
                publish(app, APP)
    if active(APP)[1] != VERSION:
        print("A different version is installed. Use Update.command to upgrade.")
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
