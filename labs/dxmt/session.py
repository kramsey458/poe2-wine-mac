#!/usr/bin/env python3
"""Record a few supervised launches from a throwaway copy of the DXMT Preview profile. See Capture.md.

The installed profile, engine and app are only read. Game files are APFS clones,
so they use no extra space until the copy changes them. Sign-in data stays behind.
"""
import argparse
import contextlib
import ctypes
import errno
import fcntl
import hashlib
import itertools
import json
import os
from pathlib import Path
import plistlib
import pwd
import re
import secrets
import shutil
import stat
import subprocess
import sys
import time
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
if __name__ == "__main__":
    sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))
import memory  # noqa: E402
import network  # noqa: E402
import play  # noqa: E402

# The one launcher release whose source was compared with this file. Another
# version may use other options, so prepare refuses it.
APP = "Applications/Launch PoE 2 + Kestrel (DXMT Preview).app"
APP_INFO = dict(CFBundleIdentifier="local.poe2.kestrel.dxmt-preview", CFBundleShortVersionString="20.22.0",
                KestrelWineEngine="dxmt-preview-0.15.0")
PROFILE = "Library/Application Support/Kestrel Graphics Test 26"
GAME = "Program Files (x86)/Grinding Gear Games/Path of Exile 2 - poe2_production"
CONFIG = "Home/Documents/My Games/Path of Exile 2/poe2_production_Config.ini"
LOCAL = "AppData/Local/Path of Exile 2"
CACHES = ("ShaderCacheD3D12", "Shaders", "Pipelines")
CACHE_VERSION = "engine.version"

FORMAT, MARKER = "poe2-session-1", ".poe2-session"
PARTS = ("Wine", "Prefix", "Home", "Logs")
STATES = ("incomplete", "ready", "switching", "removing")
STAGE = ".switch"  # In the copy's Wine folder: the modules of the next build, until switch moves them into place.
WINDOWS = ("dxgi", "d3d12", "d3d11", "winemetal")
MODULES = {**{f"obj/src/{n}/{n}.dll": f"lib/wine/x86_64-windows/{n}.dll" for n in WINDOWS},
           "winemetal.so": "lib/wine/x86_64-unix/winemetal.so"}
HEX = re.compile(r"[0-9a-f]{64}")
KEPT = re.compile(r"(Passes|Stalls)-[a-z0-9-]{1,40}\.bin(\.[1-9])?|(Memory|Network)-[a-z0-9-]{1,40}\.txt|Game\.log")
SHOTS = ("Home/Documents/My Games/Path of Exile 2/Screenshots", f"Prefix/drive_c/{GAME}/Screenshots")
SHOT = re.compile(r"[\w][\w .()-]{0,120}\.(png|jpg|jpeg|bmp)", re.I)
# macOS keeps preferences by app name in the real home folder, whatever HOME says. The first name
# is the app that shows the game, the second is Wine's other programs. The installed launcher's Wine uses both too.
PREFERENCES = ("Library/Preferences/org.poe2-wine-mac.game.plist", "Library/Preferences/org.winehq.wine.plist")
# What Wine itself keeps running. Any other program of the copy counts as the game, its patcher or a crash report.
SERVICES = {"wineserver", "services.exe", "explorer.exe", "winedevice.exe", "plugplay.exe", "svchost.exe", "rpcss.exe",
            "lsass.exe", "conhost.exe", "wineboot.exe"}
# Seconds: how often to look, how long without a game before its Wine session is ended (a patcher restarts the
# game well within it), and how long that session may take to close. The launcher waits as long.
LOOK, QUIET, CLOSING = 1, 30, 45
GIB = 1 << 30
WIDTH, HEIGHT = 2432, 1368
# The only lines of Config.ini that reach the copy: exact section, known kind of name, plain value.
# Names and formats come from a public PoE 2 file, https://github.com/doitsujin/dxvk/issues/4530.
BINDING = (re.compile("(move|use|attack|weapon|direct|detonate|highlight|chat|open|generic|close|take|zoom|performance|enable|"
                      "toggle|show|compare|skip|ritual|ultimatum|expedition|scourge|sanctum|gamepad)(_[a-z0-9]{1,16}){0,5}"),
           re.compile("[0-9]{1,3}( [0-9]{1,3}){0,2}"))
CARRIED = {
    "DISPLAY": (re.compile("(?!.*(adapter|name|user|account|mail|login|pass|token))[a-z][a-z0-9_]{1,63}"), re.compile("[A-Za-z0-9.+-]{1,24}")),
    "ACTION_KEYS": BINDING, "WASD_ACTION_KEYS": BINDING,
    "SOUND": (re.compile("([a-z]{1,16}_){1,4}volume2?"), re.compile("[0-9]{1,3}")),
}
WASD = "use_wasd_to_move"  # In [UI]. It selects one of the two key sets. Nothing else in [UI] is used.

LAUNCHER = dict(
    WINEDLLOVERRIDES="winemenubuilder.exe,mshtml,mscoree=d;dxgi,d3d12,winemetal=b;d3d11,d3d10core,nvapi64,nvngx=",
    POE_WINE_TWO="1", POE_WINE_FILE_RESERVE="1", POE_WINE_SURFACE="1", POE_WINE_WAITS="1", POE_WINE_TRACE="0",
    POE_WINE_PIXEL_GRID="76/47", POE_WINE_GAME_SPACE="1", DXMT_LAB_DISTRIBUTE="wide", DXMT_LAB_EDGE="1",
    **{"DXMT_LAB_" + n: "1" for n in ("COMPUTE", "TILES", "COLOR", "LEAD", "HEAP_LEAD", "TEXTURE_LEAD",
                                     "BUFFER_GROUPS", "PIXEL_LOOPS", "QUAD_EXIT")})
RECORDER = dict(DXMT_LAB_HITCHES="all", DXMT_LAB_PASSES="{logs}/Passes-{run}.bin")
OVERLAY, NETWORK = "overlay", "network"
OURS = {OVERLAY: "a small clock above the game", NETWORK: "the round trip to your router, five times a second, and the packets of this Mac"}
# Extra settings for one launch, by name only. {logs}/…{run} is a new file for
# this launch, {home}/… a folder inside the copy. A build without the setting is refused.
# The shader store needs patch 59, stalls patch 61 and pauses patch 65. The reads need patches 53 and 57, the colors patch 56, the pixels patch 68. The effect tiles need patches 68 and 73. The zero alpha needs patch 75, the narrow outputs patch 79, the depth first patch 78, the quads patch 84. The depth count needs patches 68 and 83.
# The first two also need DXMT_LAB_BUFFER_GROUPS, which the launcher always sets. With read-log the translator reports the reads it changed.
VERIFY, REUSE, LASTING = "stage-store-verify", "stage-store-reuse", "stage-store-lasting"
RECORDS, NEAR = "record-reads", "near-zero-reads"
PACKED = "packed-color"
SPRITES = ("effect-tiles", "effect-tiles-abba", "effect-tiles-dry")
WAITS = ("vertex-waits", "vertex-waits-abba")
PACED = ("fresh-pacing", "fresh-pacing-abba")
EVEN = ("even-starts", "even-starts-abba", "even-starts-full", "even-starts-tail")
# Patch 82. Behind a colon the first three can name the pixel shaders it is for: shader-abba=narrow-outputs:0123abcd,4567cdef
VERSIONS = tuple("shader-abba=" + name for name in ("zero-alpha", "early-discard", "narrow-outputs", "depth-first"))
QUADS = ("quad-reuse", "quad-reuse-abba")
COMMITS = ("commit-hold", "commit-aim")
CLEARS = ("drawn-clears", "drawn-clears-abba")
OPTIONS = {
    "early-handoff": dict(CA_DISABLE_PRESENT_ON_FINISH="1"),
    OVERLAY: {},  # A window of ours, see overlay.m. The game gets no setting.
    NETWORK: {},  # A log of ours, see network.py. The game gets no setting here either.
    # Each build and each choice of shader options keeps its own set. The driver's own limit of 512 MB would drop those of older builds too early.
    **{name: dict(DXMT_LAB_STAGE_STORE=mode, DXMT_LAB_STAGE_STORE_PATH="{home}/Stages", DXMT_LAB_STAGE_STORE_MB="1024") for name, mode in ((VERIFY, "verify"), (REUSE, "reuse"))},
    LASTING: dict(DXMT_LAB_STAGE_STORE_KEY="converter"),  # Patch 90, beside one of the two above.
    "stalls": dict(DXMT_LAB_STALLS="{logs}/Stalls-{run}.bin"),
    "pauses": dict(DXMT_LAB_STALLS="{logs}/Stalls-{run}.bin", DXMT_LAB_PAUSES="1"),
    RECORDS: dict(DXMT_LAB_RECORDS="1"),
    NEAR: dict(DXMT_LAB_NEAR_ZERO="1"),
    "early-discard": dict(DXMT_LAB_EARLY_DISCARD="1"),  # Patch 77.
    "read-log": dict(DXMT_LAB_GROUP_LOG="1"),
    PACKED: dict(DXMT_LAB_PACKED_COLOR="1"),
    "pixels": dict(DXMT_LAB_PASSES_PIXELS="1"),
    "depth-count": dict(DXMT_LAB_PASSES_PIXELS="1", DXMT_LAB_DEPTH_COUNT="1"),  # Patch 83.
    "zero-alpha": dict(DXMT_LAB_ZERO_ALPHA="1"),
    # Without tested, patch 73 keeps the default tiles in every pass that stores depth, and that is nearly all of them.
    **{name: dict(DXMT_LAB_EFFECT_TILES=value, DXMT_LAB_TILE_LAYOUTS="tested") for name, value in zip(SPRITES, ("1", "abba", "dry"))},
    # Patch 76. Both need the three LEAD settings that the launcher always sets.
    **{name: dict(DXMT_LAB_VERTEX_WAITS=value) for name, value in zip(WAITS, ("1", "abba"))},
    "wait-log": dict(DXMT_LAB_LEAD_LOG="1"),
    "color-log": dict(DXMT_LAB_COLOR_LOG="1"),
    **{name: dict(DXMT_LAB_FRESH_PACING=value) for name, value in zip(PACED, ("1", "abba"))},
    # Patch 81. All need DXMT_LAB_LEAD, which the launcher always sets.
    **{name: dict(DXMT_LAB_EVEN_STARTS=value) for name, value in zip(EVEN, ("1", "abba", "full", "tail"))},
    "narrow-outputs": dict(DXMT_LAB_NARROW_OUTPUTS="1"),
    **{name: dict(DXMT_LAB_SHADER_ABBA=name.partition("=")[2]) for name in VERSIONS[:3]},
    VERSIONS[3]: dict(DXMT_LAB_SHADER_ABBA="depth-first", DXMT_LAB_DEPTH_FIRST="1"),  # Patch 78 has both forms ready, and its own list of shaders.
    "depth-first": dict(DXMT_LAB_DEPTH_FIRST="1"),
    **{name: dict(DXMT_LAB_QUAD_REUSE=value) for name, value in zip(QUADS, ("1", "abba"))},
    "steady-headroom": dict(DXMT_LAB_STEADY_HEADROOM="1"),  # Patch 85.
    **{name: dict(DXMT_LAB_COMMIT_WINDOW=value) for name, value in zip(COMMITS, ("hold", "aim"))},  # Patch 91.
    **{name: dict(DXMT_LAB_DRAWN_CLEARS=value) for name, value in zip(CLEARS, ("1", "abba"))},  # Patch 92, beside patches 76 and 81.
    "lead-abba": dict(DXMT_LAB_LEAD="abba"),  # Replaces the launcher's 1. The other two LEAD settings follow it.
}
# The patches for heavy fights at once. An option beside it replaces the same setting of the set, in either order.
FIGHTS = {"fights2": (NEAR, PACKED, "zero-alpha", "early-discard", "vertex-waits")}
FIGHTS["fights3"] = (*FIGHTS["fights2"], "even-starts", "narrow-outputs", "quad-reuse", "depth-first")
OPTIONS.update({name: {k: v for part in parts for k, v in OPTIONS[part].items()} for name, parts in FIGHTS.items()})
# With both reads on, patch 57 replaces patch 53, and the recording would claim both.
# Small tiles change nothing on targets that packed-color compresses, so use one of the two.
# All that take turns would switch in the same frames, so that a recording could not tell them apart.
TURNS = (*(pair[1] for pair in (SPRITES, WAITS, PACED, EVEN, QUADS, CLEARS)), *VERSIONS)
APART = ((VERIFY, REUSE), (RECORDS, NEAR), *((RECORDS, name) for name in FIGHTS), *itertools.product((PACKED, *FIGHTS), SPRITES), *itertools.combinations(SPRITES, 2), WAITS, PACED, QUADS, CLEARS, *itertools.product(CLEARS, EVEN[2:]), *itertools.combinations(EVEN, 2), *itertools.combinations(TURNS, 2),
         COMMITS, ("lead-abba", PACED[1]), ("lead-abba", EVEN[1]))  # They take the same turns of 240 frames.


def option(text):
    """An option as it was typed, if it is one."""
    name, colon, shaders = text.partition(":")
    # The renderer cannot read a setting of 260 characters or more. It would then compare every pipeline.
    if name not in OPTIONS or colon and not (name in VERSIONS[:3] and re.fullmatch("[0-9a-f]{8}(,[0-9a-f]{8}){0,27}", shaders)):
        raise argparse.ArgumentTypeError(f"{text!r} is not an option. Choose from {', '.join(sorted(OPTIONS))}. Behind {', '.join(VERSIONS[:3])} "
                                         "you can list up to 28 pixel shaders after a colon, by the 8 digits that a recording shows, with commas between them.")
    return text


def settings(chosen):
    """What one option sets."""
    name, _, shaders = chosen.partition(":")
    return {**OPTIONS[name], **(dict(DXMT_LAB_SHADER_ABBA_ONLY=shaders) if shaders else {})}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def places(home):
    source, root = home / PROFILE, home / "PoE2Session"
    user = "Prefix/drive_c/users/" + account()
    return SimpleNamespace(
        home=home, source=source, app=home / APP, root=root, marker=root / MARKER, kept=home / "PoE2Recordings",
        engine=source / "Engines" / APP_INFO["KestrelWineEngine"], game=source / "Prefix/drive_c" / GAME,
        config=source / CONFIG, local=source / user / LOCAL, lock=source / "session.lock",
        wine=root / "Wine", drive=root / "Prefix/drive_c", client=root / "Prefix/drive_c" / GAME,
        logs=root / "Logs", new_local=root / user / LOCAL, new_config=root / CONFIG)


def account():
    name = pwd.getpwuid(os.getuid()).pw_name
    require(re.fullmatch(r"[\w-][\w.-]*", name), "Unsupported account name.")
    return name


# ---- What the system does for this tool. The tests replace these. ----

def clone(source, target):
    """One APFS clone. There is no fallback to a normal copy."""
    call = ctypes.CDLL(None, use_errno=True).clonefile
    call.argtypes, call.restype = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32), ctypes.c_int
    # CLONE_NOFOLLOW_ANY alone fails on any symlink in either path. With CLONE_NOFOLLOW it would clone a last one as a link.
    if call(os.fsencode(source), os.fsencode(target), 8):
        raise OSError(ctypes.get_errno(), "Cannot clone it, and a normal copy is not allowed: "
                      + os.strerror(ctypes.get_errno()), str(source))


def processes():
    return subprocess.run(["/bin/ps", "-axww", "-o", "comm="], check=True, stdout=subprocess.PIPE,
                          env={}).stdout.decode("utf-8", "replace").splitlines()


def programs():
    """[(name, executable)] of this user's processes. The launcher finds its game the same way."""
    path, found = ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidpath, []
    for line in subprocess.run(["/bin/ps", "-xww", "-o", "pid=,comm="], check=True, stdout=subprocess.PIPE,
                               env={}).stdout.decode("utf-8", "replace").splitlines():
        pid, _, name = line.strip().partition(" ")
        buffer = ctypes.create_string_buffer(4096)
        if path(int(pid), buffer, len(buffer)) > 0:
            found.append((re.split(r"[/\\]", name.strip())[-1].lower(), os.fsdecode(buffer.value)))
    return found


def tool(*args, env=None):
    subprocess.run([str(a) for a in args], env=env or {"PATH": play.probe.SYSTEM}, check=True,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)


@contextlib.contextmanager
def overlay(p, run):
    """A small click-through window above the game. What it saw is in the list once it has ended."""
    program, said = p.root / "Home/Temp" / f"overlay-{run}", []
    tool("/usr/bin/clang", "-fobjc-arc", "-O2", "-Wall", "-Wextra", "-Werror", HERE / "overlay.m", "-framework", "AppKit", "-o", program)
    child = subprocess.Popen([program, p.wine], env={}, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        require(child.stdout.readline() == b"READY\n", "The overlay did not start.")
        yield said
    finally:
        try:  # It ends when its input closes, and would do so without this tool too.
            said += re.findall(r"^LABOVERLAY [ -~]+$", child.communicate(timeout=10)[0].decode("ascii", "replace"), re.M)
        except subprocess.TimeoutExpired:
            child.kill()
            child.communicate()


def user_cache():
    path = subprocess.run(["/usr/bin/getconf", "DARWIN_USER_CACHE_DIR"], check=True, stdout=subprocess.PIPE,
                          env={}).stdout.decode().strip()
    return Path(path).resolve(strict=True)


# ---- Checks ----

def running():
    names = []
    for line in processes():
        name = re.split(r"[/\\]", line.strip())[-1].lower()
        if (name.startswith(("pathofexile", "wineserver", "client.exe", "packcheck"))
                or "/PoE2Wine.app/" in line or "/Launch PoE 2" in line):
            names.append(name)
    return sorted(set(names))


def idle():
    found = running()
    require(not found, "Close the game, its launcher and Wine first. Still running: " + ", ".join(found))


def alive(p):
    """Programs in the copy's own Wine, never those of another one."""
    return sorted({name for name, path in programs() if Path(path).is_relative_to(p.wine)})


def nothing_runs(p):
    """No program of the copy, not even a service, and no other Wine."""
    idle()
    found = {name for name, path in programs() if Path(path).is_relative_to(p.wine) or name.endswith(".exe")
             or re.fullmatch("wine(64)?(server|-preloader)?", Path(path).name)}
    require(not found, "Close every Wine program first. Still running: " + ", ".join(sorted(found)))


def settle(p, env):
    """Wait for the copy's Wine to end. A game killed during startup leaves its services running forever."""
    quiet_output = dict(env=env, cwd=p.root, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    waiter = subprocess.Popen([env["WINESERVER"], "-w"], **quiet_output)

    def ended(seconds):
        try:
            require(waiter.wait(seconds) == 0, "Wine's server could not be watched.")
        except subprocess.TimeoutExpired:
            return False
        return True

    try:
        last = time.monotonic()
        while not ended(LOOK):
            if set(alive(p)) - SERVICES:
                last = time.monotonic()
            elif time.monotonic() - last >= QUIET:
                break
        else:
            return
        print(f"No game has run in the copy for {QUIET} seconds, but its Wine services are still there. Ending them.", flush=True)
        # WINEPREFIX selects the server, so these reach the copy only.
        with contextlib.suppress(subprocess.TimeoutExpired):
            subprocess.run([env["WINELOADER"], "wineboot.exe", "-e", "-s"], timeout=15, **quiet_output)
        if ended(CLOSING):
            return
        found = set(alive(p)) - SERVICES
        require(not found, "Still running in the copy: " + ", ".join(sorted(found)))
        subprocess.run([env["WINESERVER"], "-k"], timeout=15, **quiet_output)
        require(ended(15), "Wine in the copy does not close. Restart the Mac before you go on.")
    finally:
        if waiter.poll() is None:  # Only the waiting command.
            waiter.terminate()
            waiter.wait()


def leftover(p, mark):
    """After Ctrl-C, the copy's Wine services can be all that is left. End those, and refuse anything else."""
    names = alive(p)
    if names and not set(names) - SERVICES and mark["state"] == "ready":
        folder(p.root / "Prefix")  # A link here would select another prefix's server.
        settle(p, base_environment(p, mark))
    idle()


def plain(path, kind=stat.S_ISREG, label=None):
    """A file or folder of this user that no symlink leads to."""
    label = label or str(path)
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        raise ValueError("Missing: " + label) from None
    require(kind(info.st_mode) and info.st_uid == os.getuid() and path.resolve(strict=True) == path,
            "Linked, foreign or unexpected: " + label)
    require(kind is stat.S_ISDIR or info.st_nlink == 1, "Hard-linked: " + label)
    return info


def folder(path):
    return plain(path, stat.S_ISDIR)


def listing(top, links=False):
    """[(relative path, stat)] of folders and files, parents first. Anything else is refused."""
    base, found, todo = folder(top), [], [Path()]
    while todo:
        at = todo.pop()
        for name in (at / n for n in sorted(os.listdir(top / at))):
            info = os.lstat(top / name)
            require(info.st_dev == base.st_dev and info.st_uid == os.getuid(), f"Foreign or mounted: {top / name}")
            if stat.S_ISDIR(info.st_mode):
                todo.append(name)
            elif stat.S_ISLNK(info.st_mode):
                target = os.readlink(top / name)
                inside = (top / name).resolve(strict=True)
                require(links and not os.path.isabs(target) and top in inside.parents, f"Unexpected symlink: {top / name}")
            else:
                require(stat.S_ISREG(info.st_mode), f"Unexpected kind of file: {top / name}")
            found.append((name, info))
    return found


def same(before, after):
    return (before.st_ino, before.st_size, before.st_mtime_ns) == (after.st_ino, after.st_size, after.st_mtime_ns)


@contextlib.contextmanager
def held(path, how):
    """A lock on something that exists. It is opened for reading only."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        try:
            fcntl.flock(fd, how | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError(f"In use by another launcher or command: {path}") from None
        yield
    finally:
        os.close(fd)


def outside(p, build):
    build = Path(os.path.abspath(build))
    folder(build)
    require(build != p.root and p.root not in build.parents, "Keep the build outside the copy.")
    return build


def builtin(path):
    """Whether Wine takes this DLL for one of its own. See check_modules."""
    with path.open("rb") as f:
        return f.read(81)[64:] == b"Wine builtin DLL\0"


def modules(build):
    """{path in the engine: (built file, digest)} of one iterate.py output, checked against its receipt."""
    receipt = plain(build / "trial.json")
    require(receipt.st_size < 65536, "Unexpected build receipt size.")
    data = json.loads((build / "trial.json").read_bytes())
    files = data.get("files") if isinstance(data, dict) else None
    require(isinstance(files, dict) and set(files) == set(MODULES)
            and all(isinstance(h, str) and HEX.fullmatch(h) for h in files.values()),
            "Expected the five modules in trial.json.")
    for name, digest in files.items():
        plain(build / name)
        require(play.probe.digest(build / name) == digest, f"Changed since it was built: {build / name}")
        if name.endswith(".dll"):
            require(play.client.machine(build / name) == 0x8664, f"Expected an x64 module: {name}")
            require(builtin(build / name), f"Not marked as a Wine module, so Wine could load another file: {name}")
    require(files["winemetal.so"] != play.probe.BRIDGE, "Reference bridges are ineligible.")
    found = {MODULES[n]: (build / n, h) for n, h in files.items()}
    supported([f for f, _ in found.values()], {**LAUNCHER, **RECORDER})
    return found


def supported(files, settings):
    """Refuse a setting that this build would silently ignore."""
    data = b"\0".join(p.read_bytes() for p in files)
    for name in sorted(k for k in settings if k.startswith("DXMT_LAB_")):
        require(any(name.encode(c) + end in data for c, end in (("ascii", b"\0"), ("utf-16-le", b"\0\0"))),
                f"This build does not know {name}.")


def driver_id(hashes):
    return hashlib.sha256("".join(hashes[k] for k in sorted(hashes)).encode()).hexdigest()[:12]


# ---- The marker that makes the folder ours ----

def write_marker(p, data):
    part = p.root / (MARKER + ".part")
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as out:
        json.dump(data, out, sort_keys=True)
        out.flush()
        os.fsync(out.fileno())
    os.replace(part, p.marker)


def read_marker(p):
    info = folder(p.root)
    require(stat.S_IMODE(info.st_mode) == 0o700, f"Expected a private folder: {p.root}")
    require(plain(p.marker).st_size < 4096, "Unexpected marker size.")
    try:
        data = json.loads(p.marker.read_bytes())
    except ValueError:
        data = None
    require(isinstance(data, dict) and set(data) == {"format", "id", "ino", "state", "modules"}
            and data["format"] == FORMAT and re.fullmatch("[0-9a-f]{12}", str(data["id"]))
            # macOS can give a volume another device number at the next start, so none is stored.
            and data["ino"] == info.st_ino and info.st_dev == os.stat(p.home).st_dev and data["state"] in STATES
            and isinstance(data["modules"], dict) and set(data["modules"]) == set(MODULES.values()),
            f"This folder was not made by this tool, or it was moved: {p.root}")
    extra = set(os.listdir(p.root)) - {*PARTS, MARKER, MARKER + ".part", ".DS_Store"}
    require(not extra, f"Not made by this tool, in {p.root}: " + ", ".join(sorted(extra)))
    return data


def suffix(mark):
    return "poe2-session-" + mark["id"]


# ---- Environment ----

def base_environment(p, mark):
    """What the Preview launcher gives every Wine process, plus two settings that keep most macOS files apart."""
    home, lib, name = p.root / "Home", p.wine / "lib", account()
    return dict(
        HOME=str(home), USER=name, LOGNAME=name, LANG="en_US.UTF-8", PATH=f"{p.wine}/bin:{play.probe.SYSTEM}",
        TMPDIR=f"{home}/Temp/", XDG_CONFIG_HOME=f"{home}/.config", XDG_CACHE_HOME=f"{home}/.cache",
        WINEPREFIX=str(p.root / "Prefix"), WINELOADER=f"{p.wine}/bin/wine", WINESERVER=f"{p.wine}/bin/wineserver",
        WINEDEBUG="-all,err+all", WINEMSYNC="1", MVK_CONFIG_LOG_LEVEL="1",
        # The launcher leaves mscoree on here for its helper apps. With it on, making a new
        # prefix did not finish in three minutes. The game itself always has it off.
        WINEDLLOVERRIDES="winemenubuilder.exe,mshtml,mscoree=d;winemetal,dxgi,d3d11,d3d12=b;nvapi64,nvngx=",
        DYLD_FALLBACK_LIBRARY_PATH=f"{lib}:{lib}/external:/usr/lib",
        GST_PLUGIN_SYSTEM_PATH_1_0=f"{lib}/gstreamer-1.0", GST_REGISTRY_FORK="no",
        DXMT_LOG_LEVEL="info", DXMT_SHADER_CACHE_PATH=f"{home}/cache", POE_WINE_PIXEL_GRID=LAUNCHER["POE_WINE_PIXEL_GRID"],
        # Ours. The first moves the folders that AppKit and Foundation look up below the home folder, but not
        # preferences, see PREFERENCES. Without the second the copy would share Metal's shader cache, because
        # DXMT names that after PathOfExile.exe only.
        CFFIXED_USER_HOME=str(home), DIRHELPER_USER_DIR_SUFFIX=suffix(mark))


def game_environment(p, mark, run, chosen):
    """(environment, the settings worth logging). Values with a path stay out of the log."""
    extra = {**LAUNCHER, **RECORDER}
    for name in sorted(chosen, key=lambda n: n not in FIGHTS):  # The sets first.
        extra.update(settings(name))
    logged = {k: v for k, v in extra.items() if k.startswith(("CA_", "DXMT_LAB_", "POE_WINE_")) and "{" not in v}
    if OVERLAY in chosen:
        logged["SESSION_OVERLAY"] = "1"
    filled = {k: v.format(logs=p.logs, home=p.root / "Home", run=run) for k, v in extra.items()}
    return {**base_environment(p, mark), **filled, "POE_WINE_GAME_DIR": str(p.client)}, logged


# ---- prepare ----

def carry_settings(raw):
    """(new Config.ini, what to tell the user). No other line is kept, and no value or unknown name is shown."""
    try:
        text = raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig")
    except UnicodeError:
        raise ValueError("Cannot read poe2_production_Config.ini.") from None
    sections, lines = [], []
    for line in text.replace("\r\n", "\n").split("\n"):
        # Any header ends a section, also a disguised one such as "#[LOGIN]" or one behind an unusual line break.
        if any("[" in part.partition("=")[0] for part in line.splitlines()):
            lines = []
            sections.append((line, lines))
        elif line:
            lines.append(line)

    def only(name):
        own = [v for k, v in sections if k == f"[{name}]"]
        return own[0] if len(own) == 1 else None

    require(only("DISPLAY") is not None, "Expected one [DISPLAY] section in poe2_production_Config.ini.")
    found, told = {}, []
    for name, (key_form, value_form) in CARRIED.items():
        own, pairs = only(name), {}
        for line in own or ():
            key, _, value = line.partition("=")
            if key not in pairs and key_form.fullmatch(key) and value_form.fullmatch(value):
                pairs[key] = value
        found[name] = pairs
        told.append(f"{name}: " + (f"{len(pairs)} lines carried over, {len(own) - len(pairs)} left out" if own is not None else
                                   "missing or not unique, so the game's defaults apply"))
    # The launcher's grid needs exactly this window.
    fixed = dict(renderer_type="DirectX12", fullscreen="false", maximize_window="false",
                 borderless_windowed_fullscreen="false", resolution_width=str(WIDTH), resolution_height=str(HEIGHT))
    changed = [k for k, v in fixed.items() if found["DISPLAY"].get(k) != v]
    found["DISPLAY"].update(fixed)
    told.append("Window: " + (", ".join(changed) + " changed to" if changed else "already at") + " the launcher's grid")
    choice = [x.partition("=")[2] for x in only("UI") or () if x.partition("=")[0] == WASD]
    if choice in (["true"], ["false"]):
        found["UI"] = {WASD: choice[0]}
        told.append(f"{WASD}: carried over")
    else:
        told.append(f"{WASD}: NOT carried over. Choose WASD or mouse movement in the copy's Options before you play")
    found["LOGIN"], found["GENERAL"] = dict(seen_intro="true"), dict(engine_multithreading_mode="enabled")
    out = [line for name, pairs in found.items() if pairs for line in (f"[{name}]", *(f"{k}={v}" for k, v in pairs.items()))]
    return "\r\n".join([*out, ""]).encode("utf-8-sig"), told


def game_files(game):
    """[(relative path, stat)] of the known client files. An unknown name is refused, a local extra is left out."""
    require(play.client.identify(game) == "import", "Expected the standalone x64 game.")
    known = {Path(n) for n in play.client.FILES}
    for name, files in play.client.FOLDERS.items():
        known |= {Path(name), *(Path(name) / f for f in files)}
    found = []
    for name in sorted(os.listdir(game)):
        if name in ("logs", "Screenshots", ".DS_Store"):
            continue
        require(Path(name) in known, f"Unknown name in the game folder: {name}")
        if name in play.client.FOLDERS:
            found.append((Path(name), folder(game / name)))
            for item, info in listing(game / name):
                if item.name != ".DS_Store":
                    require(Path(name) / item in known, f"Unknown name in the game folder: {Path(name) / item}")
                    found.append((Path(name) / item, info))
        else:
            found.append((Path(name), plain(game / name)))
    return found


def survey(p, build):
    """Everything prepare will read, checked before anything is made."""
    for path in (p.home, p.source, p.engine, p.game, p.local, p.config.parent, p.app):
        folder(path)
    info = plistlib.loads(read_small(p.app / "Contents/Info.plist"))
    require(all(info.get(k) == v for k, v in APP_INFO.items()),
            "The installed DXMT Preview is not the release this tool was checked with (20.22.0, dxmt-preview-0.15.0).")
    plain(p.source / "prepared")
    require(not os.path.lexists(p.source / ".preview-renderer-v1"),
            "The Preview profile has an unfinished update. Start it once the normal way and close it.")
    receipt = play.receipt.verify_build(p.engine, lab_grid=True)
    require(receipt["wow64"] is False and receipt["tree"] in play.receipt.LAB_GRID_TREES, "Unexpected Wine engine.")
    s = SimpleNamespace(receipt=receipt, modules=modules(build), engine=listing(p.engine, links=True), game=game_files(p.game),
                        caches=[(Path(c), folder(p.local / c)) for c in CACHES if os.path.lexists(p.local / c)])
    for path in MODULES.values():
        plain(p.engine / path)
    for name, _ in list(s.caches):
        s.caches += [(name / n, i) for n, i in listing(p.local / name)]
    if os.path.lexists(p.local / CACHE_VERSION):
        s.caches.append((Path(CACHE_VERSION), plain(p.local / CACHE_VERSION)))
    s.config, s.told = carry_settings(read_small(p.config))
    device = os.stat(p.home).st_dev
    require(all(i.st_dev == device for i in (os.stat(p.source), os.stat(p.engine), *(i for _, i in s.game))),
            "The profile and your home folder must share one APFS volume.")
    require(shutil.disk_usage(p.home).free >= 25 * GIB, "Free at least 25 GiB first.")
    return s


def read_small(path):
    require(plain(path).st_size < 1 << 20, f"Unexpected size: {path}")
    return path.read_bytes()


def size(items):
    return sum(i.st_size for _, i in items if stat.S_ISREG(i.st_mode))


def copy_tree(items, source, target):
    """Clone checked files one by one and prove that each source stayed as it was."""
    for name, info in items:
        old, new = source / name, target / name
        if stat.S_ISDIR(info.st_mode):
            new.mkdir(mode=0o700)
            continue
        if stat.S_ISLNK(info.st_mode):
            new.symlink_to(os.readlink(old))
            continue
        clone(old, new)
        made = os.lstat(new)
        require(stat.S_ISREG(made.st_mode) and made.st_size == info.st_size and made.st_ino != info.st_ino,
                f"The clone differs: {new}")
        os.chmod(new, 0o700 if info.st_mode & 0o100 else 0o600)
    require(all(same(i, os.lstat(source / n)) for n, i in items if stat.S_ISREG(i.st_mode)),
            f"Files changed while they were cloned: {source}")


def check_engine(p, hashes):
    for path, digest in hashes.items():
        plain(p.wine / path)
        require(play.probe.digest(p.wine / path) == digest, f"Changed module: {p.wine / path}")


def check_modules(p, mark, new=False):
    """The engine has the modules of the marker, and Wine will load them.

    A new prefix holds the same DLLs. After switch it still holds those of the first build. Wine 12 only looks
    whether such a file is marked as its own and then loads the engine's file of that name. It falls back to the
    one in the prefix if the engine's is missing, unmarked or for another processor, see load_builtin in Wine's
    dlls/ntdll/unix/loader.c. modules() and check_engine rule that out.
    """
    check_engine(p, mark["modules"])
    for path, digest in mark["modules"].items():
        if path.endswith(".dll"):
            installed = p.drive / "windows/system32" / Path(path).name
            plain(installed)
            require(play.probe.digest(installed) == digest or not new and builtin(installed) and builtin(p.wine / path),
                    f"Wine did not install the new module: {installed}" if new else f"Wine would not load the engine's module: {installed}")


def check_links(p):
    """Wine must not see folders outside the copy."""
    for link, target in ((p.root / "Prefix/dosdevices/c:", p.drive), (p.root / "Prefix/dosdevices/z:", p.root / "Home"),
                         (p.drive / "users" / account() / "Documents", p.root / "Home/Documents")):
        require(link.is_symlink() and link.resolve(strict=True) == target, f"Changed link: {link}")
    # Wine adds a drive for each mounted disk image. None may show this home folder.
    for drive in sorted(set(os.listdir(p.root / "Prefix/dosdevices")) - {"c:", "z:"}):
        target = os.path.realpath(p.root / "Prefix/dosdevices" / drive)
        require(os.path.commonpath([target, p.home]) not in (target, str(p.home)), f"Unexpected drive {drive} in the copy.")


def boot(p, mark):
    env = base_environment(p, mark)
    play.client.profile(p.root, account(), WIDTH, HEIGHT, reconstructed=True)
    for name in ("Home/cache", "Home/.cache", "Home/.config", "Prefix/dosdevices"):
        (p.root / name).mkdir()
    (p.root / "Prefix/dosdevices/c:").symlink_to("../drive_c")
    (p.root / "Prefix/dosdevices/z:").symlink_to("../../Home")
    try:
        for log, args in (("FirstBoot", ["wineboot.exe", "-i"]),
                          ("Retina", ["reg.exe", "add", r"HKCU\Software\Wine\Mac Driver", "/v", "RetinaMode",
                                      "/t", "REG_SZ", "/d", "y", "/f"])):
            play.probe.command([env["WINELOADER"], *args], p.drive, env, p.logs / (log + ".log"), 90)
        play.wait_idle(p.root, env, 60)
    except BaseException:
        # No game can run in this prefix yet. Do not leave its server behind.
        subprocess.run([env["WINESERVER"], "-k"], env=env, cwd=p.root, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=30)
        raise
    plain(p.root / "Prefix/system.reg")


def prepare(p, build, dry):
    build = outside(p, build)
    idle()
    if os.path.lexists(p.root):
        raise ValueError(f"{p.root} already exists. Use record, or remove it first.")
    folder(p.source)
    plain(p.lock)
    with held(p.lock, fcntl.LOCK_SH):
        s = survey(p, build)
        hashes = {k: h for k, (_, h) in s.modules.items()}
        mark = dict(format=FORMAT, id=secrets.token_hex(6), state="incomplete", modules=hashes)
        print("Reads, and never writes")
        for path, what in ((p.app / "Contents/Info.plist", "version"), (p.lock, "held while prepare runs"),
                           (p.engine, f"{len(s.engine)} entries"),
                           (p.game, f"{size(s.game) / 1e9:.1f} GB in {len(s.game)} entries"),
                           (p.local, f"{size(s.caches) / 1e6:.1f} MB in " + ", ".join((*CACHES, CACHE_VERSION))),
                           (p.config, "only the lines counted below")):
            print(f"  {path}  ({what})")
        for path, (built, digest) in s.modules.items():
            print(f"  {built}  ({digest[:12]})")
        print("Makes")
        print(f"  {p.wine}  (clone of the engine with those five modules, driver {driver_id(hashes)})")
        print(f"  {p.root / 'Prefix'}  (a new Wine prefix made by that engine)")
        print(f"  {p.client}  (clone of the game)")
        print(f"  {p.new_local}  (clone of the game's own shader caches)")
        print(f"  {p.root / 'Home'}  (empty, with a new {p.new_config.name})")
        print(f"  {p.logs}  (recordings)")
        print(f"  {user_cache() / suffix(mark) if not dry else user_cache() / 'poe2-session-<new id>'}  "
              "(macOS makes it for Metal's shader cache)")
        print("May change, because macOS keeps preferences by app name")
        for path, state in preferences(p):
            print(f"  {path}  ({state})")
        print("Leaves out: sign-in, account and shop data, other game settings, filters, the old registry "
              "and Metal's own shader cache. You sign in once inside the copy.")
        print(f"Settings in {p.config.name}")
        for line in s.told:
            print("  " + line)
        if dry:
            print("Dry run. Nothing was made.")
            return
        free = shutil.disk_usage(p.home).free
        p.root.mkdir(mode=0o700)
        info = os.lstat(p.root)
        mark.update(ino=info.st_ino)
        write_marker(p, mark)
        with held(p.root, fcntl.LOCK_EX):
            # Time Machine would store a clone as a second full-size game.
            tool("/usr/bin/tmutil", "addexclusion", p.root)
            p.wine.mkdir(mode=0o700)
            copy_tree(s.engine, p.engine, p.wine)
            require(play.receipt.verify_build(p.wine, lab_grid=True) == s.receipt, "The cloned engine differs.")
            for path, (built, digest) in s.modules.items():
                (p.wine / path).unlink()
                shutil.copyfile(built, p.wine / path)
                os.chmod(p.wine / path, 0o700)
            boot(p, mark)
            check_modules(p, mark, new=True)
            check_links(p)
            p.client.mkdir(parents=True)
            copy_tree(s.game, p.game, p.client)
            (p.client / "logs").mkdir()
            p.new_local.mkdir(parents=True, exist_ok=True)
            require(not os.listdir(p.new_local), f"Expected an empty folder: {p.new_local}")
            copy_tree(s.caches, p.local, p.new_local)
            plain(p.new_config)
            p.new_config.write_bytes(s.config)
            write_marker(p, dict(mark, state="ready"))
    used = max(0, free - shutil.disk_usage(p.home).free) / 1e9
    print(f"\nReady: {p.root}. Free space fell by about {used:.1f} GB. No game was started.")
    print(COLD)


def preferences(p):
    """The preference files a launch could create or change, without opening them."""
    for name in PREFERENCES:
        try:
            made = time.strftime("there since %Y-%m-%d", time.localtime(os.lstat(p.home / name).st_birthtime))
        except FileNotFoundError:
            made = "not there"
        yield p.home / name, made


COLD = ("Metal's shader cache is empty in the copy, while your normal install has a warm one. The first launch will "
        "freeze in places where your normal game does not. Make a warm-up recording in the same areas first and judge "
        "only the later ones.")


# ---- switch ----

def switch(p, build, dry):
    """Put another build into the copy's Wine. It looks at nothing in Prefix, Home or the installed profile.

    Until the marker says "switching", the old build is complete and in use. From then on record refuses the copy,
    until all five modules are in place. Another switch, to any build, finishes the job.
    """
    build = outside(p, build)
    require(os.path.lexists(p.root), "Nothing is prepared. Run prepare first.")
    folder(p.root)
    with held(p.root, fcntl.LOCK_EX):
        mark = read_marker(p)
        require(mark["state"] in ("ready", "switching"), "The copy is incomplete. Run remove, then prepare.")
        nothing_runs(p)
        files = modules(build)
        hashes, stage = {k: h for k, (_, h) in files.items()}, p.wine / STAGE
        for path in files:
            plain(p.wine / path)
        for name in sorted(os.listdir(stage)) if os.path.lexists(stage) and folder(stage) else ():
            # An interrupted switch left it. It is written again below.
            plain(stage / name)
            require(name in {Path(x).name for x in files}, f"Not made by this tool: {stage / name}")
        print("Renderer build now", driver_id(mark["modules"]) if mark["state"] == "ready" else "mixed, because a switch was interrupted")
        print("Renderer build next", driver_id(hashes))
        for path, (built, digest) in files.items():
            print(f"  {built}  ({digest[:12]})\n    replaces {p.wine / path}")
        if dry:
            print("Dry run. Nothing was changed.")
            return
        if not os.path.lexists(stage):
            stage.mkdir(mode=0o700)
        for path, (built, digest) in files.items():
            made = stage / Path(path).name
            shutil.copyfile(built, made)
            os.chmod(made, 0o700)
            with made.open("rb") as f:
                os.fsync(f.fileno())
            require(play.probe.digest(made) == digest, f"Changed while it was copied: {built}")
        write_marker(p, dict(mark, state="switching", modules=hashes))
        for path in files:  # A new file each time. macOS can kill a program whose signed module changed in place.
            os.replace(stage / Path(path).name, p.wine / path)
        check_engine(p, hashes)
        stage.rmdir()
        write_marker(p, dict(mark, state="ready", modules=hashes))
    print("Switched. The next launch may convert and compile many shaders again, so do not judge it.")


# ---- record ----

def ready(p):
    require(os.path.lexists(p.root), "Nothing is prepared. Run prepare first.")
    mark = read_marker(p)
    require(mark["state"] != "switching", "A switch to another build was interrupted. Run switch again.")
    require(mark["state"] == "ready", "The copy is incomplete. Run remove, then prepare.")
    for name in PARTS:
        folder(p.root / name)
    return mark


def written(p, run):
    return sorted(x for x in p.logs.iterdir() if re.sub(r"\.(bin(\.[1-9])?|txt)$", "", x.name).partition("-")[2] == run
                  and KEPT.fullmatch(x.name))


def record(p, name, chosen, dry, internet=None):
    require(re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,14}[a-z0-9])?", name), "Use a short name such as warm-up, idle or fight.")
    require(len(set(chosen)) == len(chosen), "Give each option once.")
    for pair in APART:
        require(not set(pair) <= {x.partition(":")[0] for x in chosen}, "Choose {} or {}, not both.".format(*pair))
    given = {setting for x in chosen for setting in settings(x)}
    require(not set(CLEARS) & set(chosen) or {"DXMT_LAB_EVEN_STARTS", "DXMT_LAB_VERTEX_WAITS"} <= given,
            "drawn-clears needs even-starts and vertex-waits beside it, for example from fights3.")
    require(LASTING not in chosen or {VERIFY, REUSE} & set(chosen), f"{LASTING} needs {VERIFY} or {REUSE} beside it.")
    require(internet is None or NETWORK in chosen, "--internet belongs to --option network.")
    require(internet is None or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}", internet), "Give --internet a name or an address like 192.0.2.1.")
    mark = ready(p)
    folder(p.source)
    plain(p.lock)
    with held(p.root, fcntl.LOCK_EX), held(p.lock, fcntl.LOCK_SH):
        idle() if dry else leftover(p, mark)
        check_modules(p, mark)
        check_links(p)
        folder(p.client)
        require(play.client.identify(p.client) == "import", "The cloned game is incomplete.")
        play.display_ok()
        require(shutil.disk_usage(p.logs).free >= 4 * GIB, "Free at least 4 GiB first.")
        run = name + time.strftime("-%Y%m%d-%H%M%S")
        require(not written(p, run), "Wait a second before recording again.")
        env, logged = game_environment(p, mark, run, chosen)
        supported([p.wine / m for m in mark["modules"]], env)
        app = p.wine / play.receipt.GAME_APP
        folder(app)
        program = "C:\\" + GAME.replace("/", "\\") + "\\PathOfExile.exe"
        driver = driver_id(mark["modules"])
        line = f"LABRUN Passes-{run}.bin driver={driver} " + " ".join(f"{k}={logged[k]}" for k in sorted(logged))
        print("Starts", p.client / "PathOfExile.exe")
        print("With", app)
        print("Renderer build", driver)
        print("Writes", p.logs / f"Passes-{run}.bin")
        print("Writes", p.logs / f"Memory-{run}.txt", " (free, compressed and swapped memory of the whole Mac, once a second)")
        for option in chosen:
            print(f"Option {option}:", " ".join(f"{k}={env[k]}" for k in settings(option)) or OURS[option])
        if NETWORK in chosen:
            print("Writes", p.logs / f"Network-{run}.txt", " (times and counts, no addresses)")
            print("It also asks the computer you named with --internet. That one then sees your address." if internet else "It asks nothing outside your home network.")
        print("Settings", line.partition(" driver=")[2])
        distrusted = distrust(p)
        if distrusted:
            print(distrusted, flush=True)
        if dry:
            print("Dry run. Nothing was started.")
            return
        log = p.logs / "Game.log"
        fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        with os.fdopen(fd, "ab") as out:
            plain(log)
            out.write(f"\n{line}\n".encode("ascii"))
        with (overlay(p, run) if OVERLAY in chosen else contextlib.nullcontext([]) as seen,
              memory.log(p.logs / f"Memory-{run}.txt") as trouble,
              network.log(p.logs / f"Network-{run}.txt", internet) if NETWORK in chosen else contextlib.nullcontext([]) as cut):
            print("Play now. Close the game as usual when you are done, and leave this window open.", flush=True)
            # The launcher also starts the game through Launch Services, which native full screen needs.
            tool("/usr/bin/caffeinate", "-di", "/usr/bin/open", "-n", "-W", app,
                 *(x for k in sorted(env) for x in ("--env", f"{k}={env[k]}")), "--args", program)
            settle(p, base_environment(p, mark))  # The patcher may have started a second game.
        if OVERLAY in chosen:
            with log.open("a") as out:
                out.write("\n" + (seen or ["LABOVERLAY seconds=0 game=0 above=0 focus=0"])[-1] + "\n")
        files = [x for x in written(p, run) if plain(x).st_size]
        require(any(x.name.startswith("Passes-") for x in files), f"The game closed without a recording. See {log}")
        for path in files:
            print(f"Recorded {path}  ({path.stat().st_size / 1e6:.1f} MB)")
        for line in remarks(log, f"Passes-{run}.bin"):
            print(line)
        if distrust(p) != distrusted:
            print(distrust(p))
        for error in trouble:
            print(f"WARNING: the memory log stopped early or is missing. {error}")
        for error in cut:
            print(f"WARNING: the network log is incomplete or missing. {error}")
        for option in chosen:
            for value in settings(option).values():
                name = Path(value.replace("{run}", run)).name
                if value.startswith("{logs}") and name not in {x.name for x in files}:
                    print(f"WARNING: option {option} wrote no file.")


SPACE = {
    b"entered": "Full screen: yes.",
    b"exited": "Full screen: yes, and the game left it later or when it closed.",
    b"windowed": "Full screen: NO. The game stayed in a window, because it was not in front about a second after its first picture. "
                 "Frames can reach the display differently there. Record again and keep the game in front while it starts.",
    b"unavailable": "Full screen: NO. macOS refused it, so the game stayed in a window. Frames can reach the display differently there.",
}


def launch(log, name):
    """The part of the log that belongs to one recording. Its first line names the renderer build and the settings."""
    return log.read_bytes().partition(b"\nLABRUN " + name.encode() + b" ")[2].partition(b"\nLABRUN ")[0]


def remarks(log, name):
    """What the log says about one launch: full screen, the shader store and the gap log. No path is shown."""
    data = launch(log, name)
    states = [s for s in re.findall(rb"^\[POE2\] space=([a-z]+)", data, re.M) if s in SPACE]
    out, last, counts = [SPACE[states[-1]] if states else "Full screen: unknown. The log does not say whether the game entered it."], {}, []
    covers = re.findall(rb"^LABOVERLAY seconds=\d+ game=(\d+) above=(\d+) focus=(\d+)$", data, re.M)
    if b"SESSION_OVERLAY=1" in data.partition(b"\n")[0].split() and not covers:
        out.append("Overlay: unknown, because the recording was stopped before it reported.")
    for game, above, focus in covers:
        game, above = int(game), int(above)
        out.append(f"Overlay: above the game in {above} of {game} seconds." + ("" if game and above >= CLOSE * game else
                   " WARNING: it did not cover the game all the time, so do not use this launch as the one with an overlay.")
                   + ("" if focus == b"0" else f" WARNING: it had the focus {int(focus)} times."))
    for line in re.findall(r"^(?:LABSTORE|LABSTALLS|LABPAUSES|LABCONVERT) .+$", data.decode("ascii", "replace"), re.M):
        if "/" in line:  # A sentence with a folder in it stays in the log.
            line = line[:line.index("/")].rpartition(". ")[0] + "."
        n = {k: int(v) for k, v in re.findall(r" (\w+)=(\d+)", line)}
        if line.startswith(("LABSTORE verify ", "LABSTORE reuse ")) and {"lookups", "hits", "checked", "mismatches", "bad"} <= set(n):
            n["reuse"] = line.startswith("LABSTORE reuse ")
            # Each program counts for itself, such as a patcher and then the game. A smaller count is a new one.
            if counts and n["lookups"] >= counts[-1]["lookups"]:
                counts.pop()
            counts.append(n)
        elif re.fullmatch("[ -~]{9,400}", line):
            last[tuple(line.split()[:2])] = line
    out += ["Renderer: " + line for line in last.values()]
    told = [verdict(n) for n in counts]
    out += [f"Shader store{f', program {i} of {len(told)}' if len(told) > 1 else ''}: {x}" for i, x in enumerate(told, 1)]
    if any("Not proven" in x for x in told):
        out.append(f"After the second launch, at least {CLOSE:.0%} should be found and compared. Checks alone prove little, "
                   "because shaders repeat within one launch.")
    if b"DXMT_LAB_PACKED_COLOR=1" in data.partition(b"\n")[0].split():
        # Running totals of the queue that wrote the line, so the largest pair is the latest one of the busiest queue.
        copies = [(int(a), int(b)) for a, b in re.findall(rb"^(?:info:  )?LABCOLOR .* copies (\d+) exact (\d+) ", data, re.M)]
        out.append("Packed HDR targets: " + ("{} raw copies, {} of them kept the raw words. The first one for each target adds a "
                   "second texture of its size.".format(*max(copies)) if copies else "copies unknown. Add --option color-log to count them."))
    if b"DXMT_LAB_NARROW_OUTPUTS=1" in data.partition(b"\n")[0].split():
        # The renderer writes a line at 1, 2, 4, 8 pipelines and so on, and for each one that Metal refused.
        made = [(int(a), int(b)) for a, b in re.findall(rb"^(?:info:  )?LABOUTPUTS (\d+) (\d+)\r?$", data, re.M)]
        out.append("Narrow outputs: " + ("at least {} pipelines, {} of them refused by Metal and made as usual.".format(*max(made)) if made else
                   "no pipeline used them. Check that the renderer has patch 79."))
    if b"DXMT_LAB_SHADER_ABBA=" in data.partition(b"\n")[0].replace(b"DXMT_LAB_SHADER_ABBA=depth-first", b""):
        # The same rhythm of lines, and one more for each pipeline that got only one version although the patch would change it.
        keys = ("pipelines", "made", "same", "refused", "ms", "longest_us")
        made = [tuple(map(int, x)) for x in re.findall(rb"^(?:info:  )?LABVERSIONS " + b" ".join(k.encode() + rb"=(\d+)" for k in keys) + rb"\r?$", data, re.M)]
        n = dict(zip(keys, max(made))) if made else {}
        out.append("Shader versions: " + ("at least {made} pipelines have two, which took {ms} ms in all and {longest_us} us for the slowest. The patch changes nothing in {same} more, "
                   "and {refused} could not get a second version.".format(**n) if n else "no pipeline got two. Check the names of the shaders and that the renderer has patch 82."))
    if b"DXMT_LAB_DEPTH_FIRST=1" in data.partition(b"\n")[0].split():
        # Lines at 1, 2, 4, 8 pipelines or passes and so on. A game without the listed shaders writes none.
        made = [(int(a), int(b)) for a, b in re.findall(rb"^(?:info:  )?LABDEPTH pipelines (\d+) refused (\d+)\r?$", data, re.M)]
        used = [(int(a), int(b)) for a, b in re.findall(rb"^(?:info:  )?LABDEPTH passes (\d+) read (\d+) ", data, re.M)]
        out.append("Depth first: " + ("at least {} pipelines, {} of them refused by Metal and made as usual. ".format(*max(made))
                   + ("At least {} passes, {} of them read the depth buffer.".format(*max(used)) if used else "No pass drew with one.") if made else
                   "no pipeline used it. The renderer needs patch 78, and the game may have changed its shaders."))
    if b"DXMT_LAB_DEPTH_COUNT=1" in data.partition(b"\n")[0].split():
        # Like the line above, a line at 1, 2, 4, 8 pipelines and so on, and for each one without a counting version.
        made = [tuple(map(int, x)) for x in re.findall(rb"^(?:info:  )?LABFATES pipelines=(\d+) early=\d+ refused=(\d+) ms=(\d+)\r?$", data, re.M)]
        out.append("Pixel counts: " + ("at least {} pipelines on the list, {} of them without a counting version. Making those versions took {} ms. "
                   "Read the counts with passes.py --fates.".format(*max(made)) if made else
                   "no pipeline on the list was made. Check that the renderer has patch 83."))
    if b"DXMT_LAB_QUAD_REUSE=" in data.partition(b"\n")[0]:
        # The same rhythm of lines for pipelines and for draws, so both are lower limits.
        most = lambda pattern: max((tuple(map(int, x)) for x in re.findall(rb"^(?:info:  )?LABQUADS " + pattern + rb"\r?$", data, re.M)), default=None)
        made, drawn = most(rb"pipelines=(\d+) repeat=(\d+)"), most(rb"draws=(\d+) vertices=(\d+)")
        out.append("Quads: " + ("{1} of at least {0} pipelines repeat two corners. ".format(*made) + ("At least {} draws with {} vertices took part.".format(*drawn) if drawn else
                   "No draw took part, so nothing got faster. The game may bring its own indices.") if made else "no pipeline was examined. Check that the renderer has patch 84."))
    if b"DXMT_LAB_COMMIT_WINDOW=" in data.partition(b"\n")[0]:
        # hold counts from the start, so its largest line is the latest. aim starts over with each block.
        keys = ("frames", "unfit", "done", "early", "slipped", "held", "us", "longest", "over", "over500", "aimed", "missed")
        seen = [(mode.decode(), tuple(map(int, x))) for mode, *x in re.findall(rb"^(?:info:  )?LABCOMMIT (hold|aim usual|aim bare|aim held) presents \d+ "
                + b" ".join(k.encode() + rb" (\d+)" for k in keys) + rb"\r?$", data, re.M)]
        for mode in ("hold", "aim usual", "aim bare", "aim held"):
            rows = [x for name, x in seen if name == mode]
            if rows:
                n = dict(zip(keys, max(rows) if mode == "hold" else [*map(sum, zip(*rows))]))
                n["longest"] = max(x[7] for x in rows)
                out.append(f"Commit window, {mode}: held {n['held']} of {n['frames']} frames for {n['us']} us in all and {n['longest']} us at most, {n['over500']} for over 500 us and {n['over']} until the limit. "
                           f"Nothing was left in front in {n['done']}, the frame in front was still busy in {n['early']} (almost done in {n['slipped']}) and unfit in {n['unfit']}."
                           + (f" The test chose the moment of {n['aimed']} and missed it {n['missed']} times." if mode != "hold" else ""))
        if not seen:
            out.append("Commit window: the log has no line. Check that the renderer has patch 91.")
    if not told and b" DXMT_LAB_STAGE_STORE=" in data.partition(b"\n")[0]:
        out.append("Shader store: the log has no result, so assume that every shader was converted as usual.")
    return out


def distrust(p):
    """A warning if a check ever found a wrong shader in the copy's store, otherwise nothing."""
    store = p.root / "Home/Stages"
    found = [x for x in sorted(os.listdir(store)) if x.startswith("distrust-")] if os.path.lexists(store) and folder(store) else []
    return (f"WARNING: a check found a wrong shader in the store ({', '.join(found)}). The renderer build or converter it names converts "
            f"every shader as usual, with {VERIFY} and with {REUSE}. Keep the store and find the cause first.") if found else ""


CLOSE = .95


def verdict(n):
    """What one program proved about the kept shaders, or how many of them it used."""
    share = lambda a, b: f"{a}={n[a]}" + (f" ({n[a] / n[b]:.0%})" if n[b] else "")
    if n["reuse"] and not n["mismatches"]:  # Nothing is compared, so checked and mismatches would say nothing.
        return (f"lookups={n['lookups']} {share('hits', 'lookups')} bad={n['bad']}. Reused without a check"
                + (". Good." if n["lookups"] and n["hits"] >= CLOSE * n["lookups"] else
                   f", but {n['lookups'] - n['hits']} were not in the store and were converted as usual." if n["lookups"] else
                   ", but no shader was asked for."))
    good = n["lookups"] and n["hits"] >= CLOSE * n["lookups"] and n["checked"] >= CLOSE * n["hits"]
    return (f"lookups={n['lookups']} {share('hits', 'lookups')} {share('checked', 'hits')} mismatches={n['mismatches']} bad={n['bad']}. "
            + ("Do NOT reuse it, because kept shaders were wrong." if n["mismatches"] else "Good." if good else "Not proven yet."))


# ---- report ----

def report(p, name, extra):
    now = driver_id(ready(p)["modules"])
    found = [x for x in p.logs.iterdir() if re.fullmatch(r"Passes-[a-z0-9-]+-\d{8}-\d{6}\.bin", x.name)
             and (name is None or re.sub(r"-\d{8}-\d{6}\.bin$", "", x.name) == "Passes-" + name)]
    require(found, "No recording" + (f" named {name}." if name else " yet."))
    path = max(found, key=lambda x: x.name[-19:])
    plain(path)
    log = p.logs / "Game.log"
    plain(log)
    print("Reading", path)
    built = re.match(rb"driver=([0-9a-f]{12}) ", launch(log, path.name))
    built = built and built[1].decode()
    print("Renderer build", (built if built == now else f"{built}. The copy now has {now}.") if built else
          "unknown, because Game.log does not name it for this recording.")
    for line in remarks(log, path.name):
        print(line)
    if distrust(p):
        print(distrust(p))
    print(flush=True)
    code = subprocess.run([sys.executable, "-IB", HERE / "passes.py", path, "--log", log, *extra]).returncode
    logs = [x for x in written(p, path.name[7:-4]) if x.name.startswith("Memory-")]
    for other in logs:
        plain(other)
        print(flush=True)
        code = subprocess.run([sys.executable, "-IB", HERE / "memory.py", other, path]).returncode or code
    for other in [x for x in written(p, path.name[7:-4]) if x.name.startswith("Network-")]:
        plain(other)
        print("\nThe network meanwhile, from", other, flush=True)
        code = subprocess.run([sys.executable, "-IB", HERE / "network.py", other, path]).returncode or code
    if not logs:
        print("\nNo memory log was recorded, so it is unknown whether the Mac was short of memory.")
    # The analyser of patch 61 lists the longest gaps, what each waited for, and the time it cannot explain.
    causes = [x for x in written(p, path.name[7:-4]) if x.name.startswith("Stalls-")]
    for other in causes:
        plain(other)
        print("\nWhat the long gaps waited for, from", other, flush=True)
        code = subprocess.run([sys.executable, "-IB", HERE / "freezes.py", other]).returncode or code
    if not causes:
        print("\nNo gap log was recorded, so the causes of gaps are unknown. Use --option stalls next time.")
    if code:  # The reader already said why, such as a recording too short to compare its parts.
        raise SystemExit(code)


# ---- remove ----

def remove(p, dry):
    require(os.path.lexists(p.root), f"Nothing to remove at {p.root}.")
    folder(p.root)
    with held(p.root, fcntl.LOCK_EX):
        if set(os.listdir(p.root)) <= {MARKER + ".part", ".DS_Store"}:  # prepare or remove stopped at its first or last step.
            idle()
            print("Deletes", p.root)
            if not dry:
                last_step(p)
            return
        mark = read_marker(p)
        idle() if dry else leftover(p, mark)
        keep = p.kept / mark["id"]
        logs = sorted(p.logs.iterdir()) if os.path.lexists(p.logs) and folder(p.logs) else []
        saved, other = [], []
        for path in logs:
            (saved if KEPT.fullmatch(path.name) and plain(path).st_size else other).append((path, keep / path.name))
        for name in SHOTS:
            shots = p.root / name
            for path in sorted(shots.iterdir()) if os.path.lexists(shots) and folder(shots) else ():
                target = keep / "Screenshots" / path.name
                # The disk ignores case, so Shot.png and shot.PNG of the two folders are one name.
                known = (SHOT.fullmatch(path.name) and plain(path).st_size
                         and str(target).casefold() not in [str(x).casefold() for _, x in saved])
                (saved if known else other).append((path, target))
        cache = user_cache() / suffix(mark)
        for _, path in saved:
            require(not os.path.lexists(path), f"Already kept: {path}")
            print(f"Keeps {path}")
        for path in (*(p.root / n for n in PARTS), cache):
            if os.path.lexists(path):
                print(f"Deletes {path}  ({audit(path)} entries)")
        for path, _ in other:
            print(f"Deletes {path}")
        print(f"Deletes {p.root}  (with any sign-in saved inside it)")
        for path, state in preferences(p):
            if state != "not there":
                print(f"Leaves {path}  ({state}, your normal launcher's Wine uses it too)")
        if dry:
            print("Dry run. Nothing was removed.")
            return
        write_marker(p, dict(mark, state="removing"))
        for path, target in saved:
            for at in (p.kept, keep, target.parent):
                if not os.path.lexists(at):
                    at.mkdir(mode=0o700)
                folder(at)
            os.rename(path, target)
        for path in (*(p.root / n for n in PARTS), cache):
            if os.path.lexists(path):
                shutil.rmtree(path)
        last_step(p)
    print("Removed the copy." + (f" Recordings are in {keep}." if os.path.lexists(keep) else ""))
    left = user_cache().parent / "T" / suffix(mark)
    if os.path.lexists(left):
        print(f"macOS keeps {left}. Only macOS can delete that folder, and it is temporary.")


def last_step(p):
    """Finder may write its .DS_Store at any moment, also just before the folder goes."""
    for name in (MARKER + ".part", MARKER):
        if os.path.lexists(p.root / name):
            os.unlink(p.root / name)
    for again in (True, True, False):
        if os.path.lexists(p.root / ".DS_Store"):
            os.unlink(p.root / ".DS_Store")
        try:
            return os.rmdir(p.root)
        except OSError as error:
            if error.errno != errno.ENOTEMPTY or not again:
                raise


def audit(top):
    """Entries below a folder about to be deleted. Another user's file or another volume stops it."""
    base, count = folder(top), 0
    for at, folders, files in os.walk(top):
        for name in (*folders, *files):
            info = os.lstat(os.path.join(at, name))
            require(info.st_dev == base.st_dev and info.st_uid == os.getuid(), f"Foreign or mounted: {os.path.join(at, name)}")
            count += 1
    return count


def main(argv=None, home=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], allow_abbrev=False)
    steps = parser.add_subparsers(dest="action", required=True)
    add = lambda name, text: steps.add_parser(name, help=text, allow_abbrev=False)
    first, rec, rep, last = (add("prepare", "make the copy"), add("record", "start the game from the copy and record it"),
                             add("report", "explain the newest recording"), add("remove", "keep the recordings, delete the copy"))
    other = add("switch", "put another driver build into the copy and keep everything else")
    for p in (first, other):
        p.add_argument("--build", type=Path, required=True, help="output folder of iterate.py build")
    rec.add_argument("name", help="short name for this recording, such as warm-up, idle or fight")
    rec.add_argument("--option", action="append", default=[], type=option, metavar="NAME", help="one extra setting, repeatable: " + ", ".join(sorted(OPTIONS)))
    rec.add_argument("--internet", metavar="HOST", help="with --option network, also time the way to this computer")
    rep.add_argument("name", nargs="?", help="newest recording with this name")
    for flag in ("--quiet", "--combat"):
        rep.add_argument(flag, help="passed to passes.py")
    for p in (first, other, rec, last):
        p.add_argument("--dry-run", action="store_true", help="check and show everything, change nothing")
    a = parser.parse_args(argv)
    play.bind(HERE.parents[1])
    p = places(Path(home or pwd.getpwuid(os.getuid()).pw_dir).resolve(strict=True))
    if a.action == "prepare":
        prepare(p, a.build, a.dry_run)
    elif a.action == "switch":
        switch(p, a.build, a.dry_run)
    elif a.action == "record":
        record(p, a.name, a.option, a.dry_run, a.internet)
    elif a.action == "report":
        report(p, a.name, [x for f in ("quiet", "combat") if getattr(a, f) for x in ("--" + f, getattr(a, f))])
    else:
        remove(p, a.dry_run)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit("\nStopped. A game that was already started keeps running and recording. "
                         "An unfinished prepare or remove needs: session.py remove. "
                         "An unfinished switch needs the same switch again.") from None
    except (OSError, ValueError, subprocess.SubprocessError, plistlib.InvalidFileException) as exc:
        raise SystemExit(f"Session stopped. {exc}") from None
