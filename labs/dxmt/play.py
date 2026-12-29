#!/usr/bin/env python3
"""Optional local source experiment. Keep this profile separate from Setup.command."""
import argparse
from contextlib import contextmanager
import ctypes
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import stat
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
STAMP = "dxmt-source.json"
CASES = ("draw", "companion", "dxil")
TEXTURES = ("off", "verify", "reuse")
STORES = ("off", "verify", "reuse")
PATHS = ("DXMT_LAB_PASSES", "DXMT_LAB_STALLS", "DXMT_LAB_STAGE_STORE_PATH")
SHADERS = ("off", "reuse", "verify", "parallel", "reuse-parallel")
FILTERS = ("original", "stable")
FIGHTS = ("on", "off")
# What a game launch on grid 76 also sets, unless --fights off. PlayCheck compares it with the options of session.py.
FIGHT_SETTINGS = ("NEAR_ZERO", "PACKED_COLOR", "ZERO_ALPHA", "EARLY_DISCARD", "VERTEX_WAITS", "EVEN_STARTS",
                  "NARROW_OUTPUTS", "QUAD_REUSE", "DEPTH_FIRST", "STEADY_HEADROOM", "FRESH_PACING")
SHA = re.compile("[a-f0-9]{64}")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def load(path):
    spec = importlib.util.spec_from_file_location("dxmt_lab_" + path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def bind(root):
    global REPO, HERE, probe, driver, wine, receipt, client, report
    REPO, HERE = root, root / "labs/dxmt"
    driver, probe, report = (load(HERE / name) for name in ("build.py", "run.py", "report.py"))
    wine = load(root / "engine/build.py")
    receipt = load(root / "engine/receipt.py")
    client = load(root / "setup/client.py")


def recipe():
    files = [HERE / name for name in ("run.py", "report.py", "build.py", "llvm.py",
                                      "wine-grid.patch", "present_lead.hpp", "shader_cache.hpp",
                                      "stage_store.h", "converter_id.py", "narrow_varyings.hpp", "quad_corners.hpp", "depth_first.hpp", "count_pixels.hpp")]
    # The draw probe includes the pattern and shader headers. The dxil case
    # extracts HLSL from filter-dxil.cpp and compiles it with the pinned DXC.
    fixtures = [probe.SOURCES[case] for case in CASES] + ["pattern.h", "shaders.h"]
    files += [HERE / "tests" / name for name in fixtures]
    files += [driver.PATCH_DIR / (name + ".patch") for name in driver.WINDOWS_PATCHES + driver.SOURCE_PATCHES]
    files += [REPO / "engine" / name for name in ("build.py", "assemble.py", "receipt.py", "sources.lock")]
    files += [REPO / "engine" / (name + ".patch") for name in (
        "poe2", "file-reserve", "lazy-dns", "game-space", "display-readers", "frame-queue", "activation",
        "query-tail", "read-tickets", "ready-batches")]
    files += [REPO / "setup/client.py", Path(__file__).resolve()]
    entries = [probe.digest(p) for p in files]
    return dict(format="local-dxmt-2", dxmt=driver.DXMT, directx=driver.DIRECTX,
                inputs=hashlib.sha256("".join(entries).encode("ascii")).hexdigest())


def clean_engine(engine):
    for item in ("lib/external", "lib/wine/x86_64-unix/winemetal.so",
                 "lib/wine/x86_64-windows/winemetal.dll", "lib/wine/x86_64-windows/nvapi64.dll",
                 "lib/wine/x86_64-windows/nvngx.dll", "Prefix", "drive_c", "system.reg"):
        require(not os.path.lexists(engine / item), "Use an untouched local Wine engine.")
    data = receipt.verify_build(engine, lab_grid=True)
    require(data["wow64"] is False and data["tree"] in receipt.LAB_GRID_TREES,
            "Build Wine with --lab-grid --win64-only.")
    return data


def outputs(package):
    out = package / "driver"
    files = {x + ".dll": out / "obj/src" / x / (x + ".dll") for x in (*probe.DLLS, "d3d11")}
    files["winemetal.so"] = out / "winemetal.so"
    return files


def digests(paths):
    hashes = {k: probe.digest(p) for k, p in paths.items()}
    require(hashes["winemetal.so"] != probe.BRIDGE, "Reference bridges are ineligible.")
    return hashes


def stamp(data, hashes):
    # A digest retained by the local builder binds the Wine receipt and every
    # output. No user, path, profile, test timing or client data goes in here.
    return dict(recipe(), wine=data, sha256=hashes, dxc=probe.DXC, cases=list(CASES))


def encode(data):
    return (json.dumps(data, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def verify_stamp(path, trusted):
    require(SHA.fullmatch(trusted), "Supply the digest printed by your own build.")
    require(probe.regular(path).stat().st_size < 16384, "Unexpected source receipt size.")
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == trusted, "Source receipt changed.")
    data = json.loads(raw)
    require(isinstance(data, dict) and isinstance(data.get("wine"), dict)
            and isinstance(data.get("sha256"), dict), "Missing source receipt.")
    hashes, engine = data["sha256"], data["wine"]
    require(set(hashes) == set(outputs(path.parent)) and
            all(isinstance(h, str) and SHA.fullmatch(h) for h in hashes.values())
            and hashes["winemetal.so"] != probe.BRIDGE and engine.get("wow64") is False
            and engine.get("tree") in receipt.LAB_GRID_TREES and engine.get("wine") == receipt.VERSION
            and raw == encode(stamp(engine, hashes)), "Use matching local source and grid builds.")
    return data


def check_results(folder, hashes, tree):
    require(tree in receipt.LAB_GRID_TREES, "Unrecognized grid build.")
    # Read only a fresh run that this process started, then re-evaluate its
    # transcripts. A results.json file on its own never authorizes a build.
    path = probe.regular(folder / "results.json")
    require(path.stat().st_size < 16384, "Unexpected probe output size.")
    verdicts = {case: probe.evaluate(case, probe.regular(folder / (case + ".out")), report)
                for case in CASES}
    require(json.loads(path.read_bytes()) == dict(tree=tree, sha256=hashes,
                                                 dxc=probe.DXC, results=verdicts),
            "Probe and driver outputs disagree.")


def fresh(path, sources):
    path = probe.local(path)
    require(path.parent.is_dir() and not os.path.lexists(path), "Choose a new local directory.")
    require(all(p not in path.parents for p in sources), "Keep the destination outside its inputs.")
    path.mkdir(mode=0o700)
    return path


def compiler_prefix(path):
    # llvm.py installs into a directory named prefix, which run.local normally
    # rejects to keep tests out of Wine. Only allow that leaf for this input.
    if path.name != "prefix":
        return probe.local(path)
    root = probe.local(path.parent) / "prefix"
    require(root.resolve(strict=True) == root and root.is_dir() and
            not any(os.path.lexists(root / x) for x in ("drive_c", "system.reg", "dosdevices")),
            "Expected the compiler prefix, not a Wine profile.")
    probe.regular(root / "include/llvm/Config/llvm-config.h")
    probe.regular(root / "lib/libLLVMCore.a")
    return root


def build(args):
    engine, upstream, dxc = map(probe.local, (args.engine, args.upstream, args.dxc))
    llvm = compiler_prefix(args.llvm)
    data = clean_engine(engine)
    require(probe.digest(dxc) == probe.DXC, "Use the pinned DXC ZIP.")
    folder = fresh(args.output, (engine.parent, upstream, llvm))
    initial_recipe = recipe()
    home = folder / "build-home"
    (home / "Temp").mkdir(parents=True)
    env = dict(HOME=str(home), CFFIXED_USER_HOME=str(home), LC_ALL="C", TMPDIR=str(home / "Temp") + "/",
               MACOSX_DEPLOYMENT_TARGET="26.0", PATH=str(engine.parent / "llvm/bin") + ":" + os.environ["PATH"])
    py = [sys.executable, "-IB"]
    subprocess.run([*py, HERE / "build.py", "--upstream", upstream, "--llvm", llvm,
                    "--wine-build", engine.parent / "target", "--output", folder / "driver",
                    "--companion"], env=env, check=True)
    hashes = digests(outputs(folder))
    probe_dir = folder / "probes"
    subprocess.run([*py, HERE / "run.py", "--lab-grid", "--engine", engine,
                    "--build", folder / "driver", "--bridge-sha256", hashes["winemetal.so"],
                    "--scratch", probe_dir, "--dxc", dxc,
                    *[s for name in CASES for s in ("--case", name)]], env=env, check=True)
    check_results(probe_dir, hashes, data["tree"])
    require(recipe() == initial_recipe and clean_engine(engine) == data and digests(outputs(folder)) == hashes,
            "The local build changed while testing.")
    with (folder / STAMP).open("xb") as stream:
        stream.write(encode(stamp(data, hashes)))
    print("Retain this local build digest separately.")
    print("--source-sha256", probe.digest(folder / STAMP))


def display_ok():
    # Only query display metadata for the optional fractional grid.
    cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    screen, count = ctypes.c_uint32(), ctypes.c_uint32()
    require(cg.CGGetOnlineDisplayList(0, None, ctypes.byref(count)) == 0 and count.value == 1
            and cg.CGGetOnlineDisplayList(1, ctypes.byref(screen), ctypes.byref(count)) == 0
            and count.value == 1 and cg.CGDisplayIsBuiltin(screen)
            and not cg.CGDisplayIsInMirrorSet(screen), "Grid 76 requires one unmirrored built-in display.")
    cg.CGDisplayCopyDisplayMode.restype = ctypes.c_void_p
    cg.CGDisplayModeRelease.restype = None
    mode = ctypes.c_void_p(cg.CGDisplayCopyDisplayMode(screen))
    require(mode.value, "Cannot determine the built-in display mode.")
    try:
        def get(k):
            fn = getattr(cg, "CGDisplayModeGet" + k)
            fn.restype = ctypes.c_size_t
            return fn(mode)
        dimensions = tuple(get(k) for k in ("Width", "Height", "PixelWidth", "PixelHeight"))
        require(dimensions == (1512, 982, 3024, 1964), "Use the tested 1512 by 982, 2x display for grid 76.")
    finally:
        cg.CGDisplayModeRelease(mode)


def environment(root, account, scaled, *, game=False, timing="standard", shaders="off",
                image_filter="original", hitches=False, textures="off", read_tickets=False, ready_batches=False,
                passes=None, early_handoff=False, stage_store=None, fights="on"):
    require(passes is None or (game and isinstance(passes, Path) and passes.is_absolute()),
            "Pass capture requires a game launch and a local file.")
    require(isinstance(early_handoff, bool) and (game or not early_handoff), "Early handoff requires a game launch.")
    require(isinstance(ready_batches, bool) and (game or not ready_batches),
            "Completion batches require a game launch.")
    require(isinstance(read_tickets, bool) and (game or not read_tickets), "Read tickets require a game launch.")
    require(isinstance(hitches, bool) and (game or not hitches), "Frame diagnostics require a game launch.")
    require(image_filter in FILTERS and (image_filter == "original" or (game and scaled)),
            "Use grid 76 for the Stable picture filter.")
    require(textures in TEXTURES and (game or textures == "off"), "Invalid texture mode or context.")
    require(stage_store in (None, *STORES) and (game or stage_store in (None, "off")),
            "Invalid stage store mode or context.")
    require(fights in FIGHTS, "Unknown choice for the fight settings.")
    fighting = game and scaled and fights == "on"  # They rely on the other options of grid 76.
    if stage_store is None:
        # Nobody chose. Verify compares with fresh translations, and those must not come from the store.
        stage_store = "reuse" if fighting and shaders != "verify" else "off"
    require(shaders in SHADERS and (game or shaders == "off"), "Unknown shader mode or invalid context.")
    require(timing in ("standard", "responsive", "smooth"), "Unknown frame timing.")
    require(timing == "standard" or (game and scaled), "Use grid 76 for optional frame timing.")
    home, prefix, engine = root / "Home", root / "Prefix", root / "Wine"
    env = dict(USER=account, LOGNAME=account, LANG="en_US.UTF-8", HOME=str(home),
               CFFIXED_USER_HOME=str(home), TMPDIR=str(home / "Temp") + "/",
               PATH=str(engine / "bin") + ":" + probe.SYSTEM,
               XDG_CONFIG_HOME=str(home / ".config"), XDG_CACHE_HOME=str(home / ".cache"),
               WINEPREFIX=str(prefix), WINELOADER=str(engine / "bin/wine"),
               WINESERVER=str(engine / "bin/wineserver"), WINEDEBUG="-all,err+all", WINEMSYNC="1",
               WINEDLLOVERRIDES="winemenubuilder.exe,mscoree,mshtml=d;dxgi,d3d12,winemetal=b",
               DYLD_FALLBACK_LIBRARY_PATH=str(engine / "lib") + ":/usr/lib",
               DXMT_SHADER_CACHE_PATH=str(home / "Shaders"), DXMT_LOG_PATH="C:/logs",
               DXMT_LOG_LEVEL="info", POE_WINE_WAITS="1", POE_WINE_SURFACE="1",
               POE_WINE_FILE_RESERVE="1")
    if game:
        # Keep the boot policy identical to the probes. Restrict the game and
        # its patcher only. The separate D3D11 device probe keeps its own DLL.
        env["WINEDLLOVERRIDES"] += ";nvapi64,nvngx,d3d11,d3d10core=d"
        if shaders in ("reuse", "reuse-parallel", "verify"):
            env["DXMT_LAB_STAGE_CACHE"] = "verify" if shaders == "verify" else "reuse"
        if shaders in ("parallel", "reuse-parallel"):
            env["DXMT_LAB_PARALLEL_STAGES"] = "1"
        if textures != "off":
            env.update(DXMT_LAB_LAYOUT=textures, DXMT_LAB_MIP_TRACKERS=textures)
        if early_handoff:
            # QuartzCore reads this while AppKit starts, before winemetal loads. A
            # translated process otherwise gives the compositor each frame only after
            # its GPU work ends, unless the window has the display to itself.
            env["CA_DISABLE_PRESENT_ON_FINISH"] = "1"
        if stage_store != "off":
            env.update(DXMT_LAB_STAGE_STORE=stage_store, DXMT_LAB_STAGE_STORE_PATH=str(home / "Shaders/stages"))
            if fighting:
                # Entries outlive a renderer build. A small limit would drop shaders that were just in use.
                env.update(DXMT_LAB_STAGE_STORE_KEY="converter", DXMT_LAB_STAGE_STORE_MB="4096")
        if ready_batches:
            env["POE_WINE_READY_BATCHES"] = "1"
        if read_tickets:
            env["POE_WINE_READ_TICKETS"] = "1"
        if hitches:
            env["DXMT_LAB_HITCHES"] = "1"
        if passes:
            # Every displayed frame and its passes share one present ticket.
            env.update(DXMT_LAB_HITCHES="all", DXMT_LAB_PASSES=str(passes),
                       DXMT_LAB_STALLS=str(stall_file(passes)))
        if scaled:
            # The two-slot queue and renderer options have been exercised together
            # only on this display grid. Keep profile setup and normal Retina separate.
            env.update(POE_WINE_TWO="1", DXMT_LAB_DISTRIBUTE="wide")
            if image_filter == "stable":
                env["DXMT_LAB_STABLE"] = "1"
            if timing in ("responsive", "smooth"):
                env["DXMT_LAB_INPUT_PACING"] = "1"
            if timing == "smooth":
                env["DXMT_LAB_DIRECT_PRESENT"] = "adaptive"
            for option in ("COMPUTE", "TILES", "COLOR", "LEAD", "HEAP_LEAD", "TEXTURE_LEAD",
                           "BUFFER_GROUPS", "PIXEL_LOOPS", "QUAD_EXIT"):
                env["DXMT_LAB_" + option] = "1"
            if fighting:
                for option in FIGHT_SETTINGS:
                    # Fresh pacing would replace the timing that somebody picked.
                    if option != "FRESH_PACING" or timing == "standard":
                        env["DXMT_LAB_" + option] = "1"
    if scaled:
        env.update(POE_WINE_PIXEL_GRID="76/47", DXMT_LAB_EDGE="1")
    return env


def options(env):
    """Every experiment switch of one launch, names and values only. Paths stay out."""
    names = sorted(k for k in env if k.startswith(("CA_", "DXMT_LAB_", "POE_WINE_")) and k not in PATHS)
    require(all(re.fullmatch(r"[\w./-]{1,16}", env[k]) for k in names), "Unexpected option value.")
    return " ".join(f"{k}={env[k]}" for k in names)


def directory(path):
    require(path.resolve(strict=True) == path and path.is_dir() and path.stat().st_uid == os.getuid(),
            "Missing, linked or unowned profile directory.")
    return path


def profile_files(root, data, account, ready):
    home, prefix, engine = (directory(root / name) for name in ("Home", "Prefix", "Wine"))
    drive = directory(prefix / "drive_c")
    for path in (home / "Temp", home / "Documents", home / "Shaders", root / "Logs",
                 prefix / "dosdevices", drive / "logs"):
        directory(path)
    for link, target in ((prefix / "dosdevices/c:", drive), (prefix / "dosdevices/z:", home),
                         (drive / "users" / account / "Documents", home / "Documents")):
        require(link.is_symlink() and link.resolve(strict=True) == target, "Profile mappings changed.")
    require(not os.path.lexists(engine / "lib/external") and
            receipt.grid_manifest(engine, data["wine"]["tree"]) == data["wine"], "Unexpected Wine runtime.")
    for name, expected in data["sha256"].items():
        if name == "d3d11.dll":  # Companion device probe only. No companion is staged.
            continue
        suffix = "unix" if name.endswith(".so") else "windows"
        require(probe.digest(engine / ("lib/wine/x86_64-" + suffix) / name) == expected,
                "Changed graphics module " + name)
        if ready and suffix == "windows":
            require(probe.digest(drive / "windows/system32" / name) == expected,
                    "Unexpected prefix DLL " + name)
    if ready:
        probe.regular(prefix / "system.reg")
    return drive


def distrusted(root):
    # The renderer leaves this marker after a stored stage disagreed with a fresh conversion.
    if any((root / "Home/Shaders/stages").glob("distrust-*")):
        print("The stage store held a wrong entry and stays off for that renderer build. "
              "Delete Home/Shaders/stages in this profile to start again.")


def wait_idle(root, env, timeout):
    # Never terminate a game or an update. A subsequent launch checks again.
    subprocess.run([env["WINESERVER"], "-w"], env=env, cwd=root, timeout=timeout, check=True)


def prepare(args, account):
    engine, package = map(probe.local, (args.engine, args.build))
    data = verify_stamp(package / STAMP, args.source_sha256)
    paths = outputs(package)
    require(clean_engine(engine) == data["wine"] and digests(paths) == data["sha256"],
            "Use the exact verified Wine and DXMT build together.")
    source = Path(os.path.abspath(args.game))
    require(source.resolve(strict=True) == source and source.is_dir()
            and client.identify(source) == "import", "Choose your standalone Windows x64 directory.")
    if args.grid_76:
        display_ok()
    profile = probe.local(args.profile)
    require(profile.parent.stat().st_dev == source.stat().st_dev == engine.stat().st_dev,
            "Choose a fresh folder on the same APFS volume as Wine and the client.")
    root = fresh(profile, (engine.parent, package, source, REPO))
    size = (2432, 1368) if args.grid_76 else (2560, 1440)
    client.profile(root, account, *size, reconstructed=args.grid_76)
    prefix, home = root / "Prefix", root / "Home"
    for folder in (home / "Shaders", home / ".cache", home / ".config",
                   prefix / "drive_c/logs", prefix / "dosdevices"):
        folder.mkdir()
    (prefix / "dosdevices/c:").symlink_to("../drive_c")
    (prefix / "dosdevices/z:").symlink_to("../../Home")
    env = environment(root, account, args.grid_76)
    host = {k: env[k] for k in ("USER", "LOGNAME", "HOME", "CFFIXED_USER_HOME", "TMPDIR", "LANG")}
    host["PATH"] = probe.SYSTEM
    # Use the public probe's verification and clone procedure, never its profile
    # or server shutdown policy. Only the DX12 driver goes into the game clone.
    del paths["d3d11.dll"]
    tree = probe.clone(engine, root, host, paths, data["sha256"], lab_grid=True)
    require(tree == data["wine"]["tree"], "Wrong cloned Wine tree.")
    drive = profile_files(root, data, account, ready=False)
    for name, cmd in (("FirstBoot", ["wineboot.exe", "-i"]),
                      ("Display", ["reg.exe", "add", r"HKCU\Software\Wine\Mac Driver",
                                   "/v", "RetinaMode", "/t", "REG_SZ", "/d", "y", "/f"])):
        probe.command([env["WINELOADER"], *cmd], drive, env, root / "Logs" / (name + ".log"), 180)
    wait_idle(root, env, 60)
    profile_files(root, data, account, ready=True)
    client.import_client(source, drive)
    require(client.identify(directory(drive / client.GAME)) == "import", "Local import incomplete.")
    with (root / "display").open("x") as mode:
        mode.write("76/47\n" if args.grid_76 else "retina\n")
    with (root / "session.lock").open("xb"):
        pass
    # Publish only after both the Wine initialization and independent import.
    with (root / STAMP).open("xb") as stream:
        stream.write(encode(data))
    print("Prepared an isolated DX12 profile. No game was started.")


@contextmanager
def locked(root):
    require(directory(root).stat().st_mode & 0o077 == 0, "Expected a private lab folder.")
    probe.regular(root / STAMP)
    flags = os.O_RDWR | os.O_NONBLOCK | os.O_NOFOLLOW
    with os.fdopen(os.open(root / "session.lock", flags), "r+b", buffering=0) as lock:
        info = os.fstat(lock.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1,
                "Unsafe lock.")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def capture_file(root):
    # A new name for each launch. The recorder refuses to replace a file.
    logs = directory(root / "Logs")
    require(shutil.disk_usage(logs).free >= 4 << 30, "Free at least 4 GiB for a pass capture.")
    path = logs / time.strftime("Passes-%Y%m%d-%H%M%S.bin")
    require(not os.path.lexists(path), "Wait a second before recording again.")
    return path


def stall_file(passes):
    """What each long gap waited for, next to the passes of the same launch."""
    return passes.with_name("Stalls-" + passes.name.removeprefix("Passes-"))


def launch(args, account):
    root = probe.local(args.profile)
    with locked(root):
        data = verify_stamp(root / STAMP, args.source_sha256)
        drive = profile_files(root, data, account, ready=True)
        game = directory(drive / client.GAME)
        require(client.identify(game) == "import", "Missing standalone x64 client.")
        path = probe.regular(root / "display")
        require(path.stat().st_size <= 8, "Invalid display selection.")
        mode = path.read_text()
        require(mode in ("76/47\n", "retina\n"), "Unknown display selection.")
        scaled = mode == "76/47\n"
        if scaled:
            display_ok()
        timing = getattr(args, "timing", "standard")
        shaders = getattr(args, "shaders", "off")
        image_filter = getattr(args, "image_filter", "original")
        textures = getattr(args, "textures", "off")
        fights = getattr(args, "fights", "on")
        hitches = getattr(args, "hitches", False)
        read_tickets = getattr(args, "read_tickets", False)
        ready_batches = getattr(args, "ready_batches", False)
        early_handoff = getattr(args, "early_handoff", False)
        passes = capture_file(root) if getattr(args, "passes", False) else None
        require(not ready_batches or data["wine"]["tree"] == receipt.LAB_GRID_TREE,
                "Completion batches require a new grid Wine build and a separate profile.")
        require(not read_tickets or data["wine"]["tree"] in receipt.TICKET_TREES,
                "Read tickets require a new grid Wine build and a separate profile.")
        env = environment(root, account, scaled, game=True, timing=timing,
                          shaders=shaders, image_filter=image_filter, hitches=hitches,
                          textures=textures, read_tickets=read_tickets, ready_batches=ready_batches,
                          passes=passes, early_handoff=early_handoff, stage_store=getattr(args, "stage_store", None),
                          fights=fights)
        stage_store = env.get("DXMT_LAB_STAGE_STORE", "off")
        if args.action == "check":
            print(f"Verified the local lab runtime and staged client layout. Timing {timing}. "
                  f"Fight settings {fights if scaled else 'off, they need grid 76'}. "
                  f"Shader mode {shaders}. Stage store {stage_store}. Texture mode {textures}. Picture filter {image_filter}. "
                  f"Completion batches {'on' if ready_batches else 'off'}. "
                  f"Early handoff {'on' if early_handoff else 'off'}. "
                  f"Read tickets {'on' if read_tickets else 'off'}. Frame diagnostics {'on' if hitches else 'off'}. "
                  f"Pass capture {'on' if passes else 'off'}. No launch.")
            if stage_store != "off":
                distrusted(root)
            return
        wait_idle(root, env, 10)
        exe = "C:\\" + str(client.GAME / "PathOfExile.exe").replace("/", "\\")
        log = root / "Logs/Game.log"
        fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        with os.fdopen(fd, "ab") as output:
            info = os.fstat(fd)
            require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1,
                    "Unsafe log file.")
            if passes:
                # The log keeps every launch. This line ties one of them to its capture.
                run = f"driver={args.source_sha256[:12]} {options(env)}"
                output.write(f"\nLABRUN {passes.name} {run}\n".encode("ascii"))
                output.flush()
            child = subprocess.run([env["WINELOADER"], exe], cwd=game, env=env,
                                   stdout=output, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        wait_idle(root, env, None)  # Include a patcher handoff under this prefix.
        if passes:
            # The patcher and the game each write a file if both opened the renderer.
            files = sorted(p for p in passes.parent.glob(passes.name + "*") if p.is_file())
            for path in files or ["was not written. See Logs/Game.log."]:
                print("Pass capture", path)
            for path in sorted(p for p in passes.parent.glob(stall_file(passes).name + "*") if p.is_file()):
                print("Stall record", path)
            print("Recorded with", run, flush=True)
        if stage_store != "off":
            distrusted(root)
        require(child.returncode == 0, "Client exited with an error. Inspect the private Logs/Game.log.")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    steps = parser.add_subparsers(dest="action", required=True)
    for action in ("build", "prepare", "check", "play"):
        p = steps.add_parser(action, allow_abbrev=False)
        if action in ("build", "prepare"):
            p.add_argument("--engine", type=Path, required=True, help="Clean x64 --lab-grid Wine engine")
        if action == "build":
            for key in ("upstream", "llvm", "dxc", "output"):
                p.add_argument("--" + key, type=Path, required=True)
        else:
            p.add_argument("--source-sha256", required=True, help="Digest from your own trusted build")
            p.add_argument("--profile", type=Path, required=True, help="Separate private lab directory")
        if action in ("play", "check"):
            p.add_argument("--fights", choices=FIGHTS, default="on",
                           help="Settings for smoother fights on grid 76, on unless you turn them off")
            p.add_argument("--stage-store", choices=STORES,
                           help="Keep converted shader stages across launches. The fight settings reuse them by default")
            p.add_argument("--textures", choices=TEXTURES, default="off",
                           help="Compare or reuse repeated texture allocation metadata")
            p.add_argument("--early-handoff", action="store_true",
                           help="Give macOS each frame before its GPU work ends, for games under other windows")
            p.add_argument("--ready-batches", action="store_true",
                           help="Collect queued completion packets together on the new grid engine")
            p.add_argument("--read-tickets", action="store_true",
                           help="Skip empty read notifications on the new grid engine")
            p.add_argument("--hitches", action="store_true",
                           help="Record sparse frame timing counters in the private game log")
            p.add_argument("--passes", action="store_true",
                           help="Record every frame interval, sampled GPU pass costs and the cause of long gaps for this launch")
            p.add_argument("--filter", dest="image_filter", choices=FILTERS, default="original",
                           help="Optional grid 76 picture filter")
            p.add_argument("--shaders", choices=SHADERS, default="off",
                           help="Choose exact stage reuse, cache verification or parallel DXIL translation")
            p.add_argument("--timing", choices=("standard", "responsive", "smooth"), default="standard",
                           help="Optional grid 76 frame delivery policy")
        if action == "prepare":
            p.add_argument("--build", type=Path, required=True, help="Output of this script's build step")
            p.add_argument("--game", type=Path, required=True, help="Your standalone Windows x64 game directory")
            p.add_argument("--grid-76", action="store_true", help="Optional grid for a 1512x982 point 2x built-in panel")
    args = parser.parse_args()
    bind(REPO)
    wine.check_host()
    account = pwd.getpwuid(os.getuid()).pw_name
    require(re.fullmatch(r"[\w-][\w.-]*", account), "Unsupported account name.")
    if args.action == "build":
        build(args)
    elif args.action == "prepare":
        prepare(args, account)
    else:
        launch(args, account)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise SystemExit("Lab stopped. " + str(exc)) from None
