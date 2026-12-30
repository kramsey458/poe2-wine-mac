#!/usr/bin/env python3
"""Finder menu for the separate DXMT lab. The local play.py owns every operation."""
import argparse
from contextlib import contextmanager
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
import tempfile

HERE = Path(__file__).resolve().parent
PLAY = HERE / "play.py"
GAME = HERE / "newgame.py"  # play.py, which also accepts a game that its own patcher still has to download.
FIELDS = ("engine", "upstream", "llvm", "dxc", "game")
SHA = re.compile("[0-9a-f]{64}")


def need(ok, message):
    if not ok:
        raise ValueError(message)


def reviewed_play():
    # Only import the reviewed adjacent launcher. A different recipe gets
    # its own slots so that an older checkout keeps working after an upgrade.
    need(PLAY.is_file() and PLAY.resolve() == PLAY, "Expected the local lab play.py.")
    spec = importlib.util.spec_from_file_location("lab_play", PLAY)
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    script.bind(HERE.parents[1])
    return script


def key():
    script = reviewed_play()
    return hashlib.sha256(script.encode(script.recipe())).hexdigest()


def private(fd):
    s = os.fstat(fd)
    need(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and s.st_uid == os.getuid()
         and not s.st_mode & 0o077, "Expected a private local lab file.")


@contextmanager
def locked(folder):
    folder.mkdir(mode=0o700, exist_ok=True)
    s = folder.lstat()
    need(folder.resolve() == folder and stat.S_ISDIR(s.st_mode) and
         s.st_uid == os.getuid() and not s.st_mode & 0o077, "Check the private lab folder.")
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(folder / "menu.lock", flags, 0o600), "r+b") as f:
        private(f.fileno())
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Close the other lab session before continuing.") from None
        yield


def entry(path, sha):
    need(isinstance(path, str) and Path(path).is_absolute() and os.path.abspath(path) == path
         and path.isprintable() and isinstance(sha, str) and SHA.fullmatch(sha),
         "Use an absolute profile path and the original local build digest.")
    return dict(profile=path, sha256=sha)


def encode(slots):
    return (json.dumps(slots, sort_keys=True) + "\n").encode("ascii")


def load_record(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as f:
        private(f.fileno())
        raw = f.read(16385)
    need(len(raw) <= 16384, "Oversized approval record.")
    return raw


def read(path):
    if not os.path.lexists(path):
        return []
    raw = load_record(path)
    slots = json.loads(raw)
    need(type(slots) is list and 1 <= len(slots) <= 2 and encode(slots) == raw,
         "Invalid lab approval record.")
    for item in slots:
        need(type(item) is dict and set(item) == {"profile", "sha256"}, "Invalid saved profile.")
        entry(item["profile"], item["sha256"])
    return slots


def save(path, slots):
    raw = encode(slots)
    need(len(raw) <= 16384, "Choose a shorter profile path.")
    f = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(f.name, path)
    finally:
        Path(f.name).unlink(missing_ok=True)


def call(action, *args):
    cmd = [sys.executable, "-IB", PLAY if action == "build" else GAME, action, *args]
    if action != "build":
        subprocess.run(cmd, check=True)
        return
    # Observe the successful builder's digest directly. Never adopt a digest
    # from a profile file or a test report.
    found = []
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True, errors="replace") as child:
        for line in child.stdout:
            print(line, end="", flush=True)
            m = re.fullmatch(r"--source-sha256 ([0-9a-f]{64})\n", line)
            if m:
                found.append(m[1])
        need(child.wait() == 0 and len(found) == 1, "Build failed or returned no unique digest.")
    return found[0]


TIMING = ("standard", "responsive", "smooth")
SHADERS = ("off", "reuse", "verify", "parallel", "reuse-parallel")
FILTERS = ("original", "stable")
FIGHTS = ("on", "off")


def preference_file(folder, item, kind):
    need(kind in ("timing", "shaders", "filter", "fights"), "Unknown preference.")
    # Bind to both the approved profile path and the exact driver stamp.
    return folder / (kind + "-" + hashlib.sha256(encode(item)).hexdigest() + ".json")


def timing_file(folder, item):
    return preference_file(folder, item, "timing")


def selected_setting(path, modes, error):
    if not os.path.lexists(path):
        return modes[0]
    raw = load_record(path)
    for mode in modes:
        if raw == encode(mode):
            return mode
    raise ValueError(error)


def selected_timing(path):
    return selected_setting(path, TIMING, "Unknown frame timing. Choose Timing to reset it.")


def selected_shaders(path):
    return selected_setting(path, SHADERS, "Unknown shader mode. Choose H to reset it.")


def selected_filter(path):
    return selected_setting(path, FILTERS, "Unknown picture filter. Choose F to reset it.")


def selected_fights(path):
    return selected_setting(path, FIGHTS, "Unknown choice for the fight settings. Choose E to reset it.")


def verify_or_play(item, start=False, timing="standard", shaders="off", image_filter="original", passes=False,
                   early_handoff=False, fights="on"):
    path = Path(item["profile"])
    need(path.resolve(strict=True) == path, "Choose an unlinked lab profile.")
    need(timing in TIMING, "Choose a listed frame timing.")
    need(shaders in SHADERS, "Choose a listed shader mode.")
    need(image_filter in FILTERS, "Choose a listed picture filter.")
    need(fights in FIGHTS, "Choose on or off for the fight settings.")
    extra = [] if timing == "standard" else ["--timing", timing]
    if shaders != "off":
        extra += ["--shaders", shaders]
    if image_filter != "original":
        extra += ["--filter", image_filter]
    if fights != "on":
        extra += ["--fights", fights]
    if passes:
        extra += ["--passes"]
    if early_handoff:
        extra += ["--early-handoff"]
    call("play" if start else "check", "--profile", path, "--source-sha256", item["sha256"], *extra)


def compare(item, last):
    # File names carry the start time. Reads the recordings and their log only.
    files = sorted((Path(item["profile"]) / "Logs").glob("Passes-*.bin"))[-last:]
    need(last > 1 and len(files) == last, f"Found {len(files)} of the {last} recordings to compare.")
    subprocess.run([sys.executable, "-IB", HERE / "passes.py", *files], check=True)


PENDING = "renderer-switch.json"
CURRENT = "renderer-selection.json"
UNFINISHED = "unfinished-profile.json"  # A new profile whose driver is built and tested, until its first check passes.


def durable(folder):
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def choice(folder, name):
    items = read(folder / name)
    need(len(items) <= 1, "Invalid renderer selection.")
    return items[0] if items else None


def beside(name):
    path = HERE / (name + ".py")
    need(path.resolve(strict=True) == path and path.is_file(), f"Use the local {path.name}.")
    spec = importlib.util.spec_from_file_location("lab_" + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def controller():
    return beside("controller")


def saved_profile(folder, recipe, slots, control):
    """The profile that a refresh updates: the selected one, else the most recent that a known version saved."""
    target = choice(folder, CURRENT) or next(iter(slots), None)
    for previous in control.PREDECESSORS:
        if target is not None:
            break
        if previous != recipe:
            target = next(iter(read(folder / (previous + ".json"))), None)
    return target


def discard(work):
    """Remove an unfinished build or copy. Only our own setup and tests ever ran in it, never the game."""
    for root in (work / "session", work / "driver-build/probes"):
        server = root / "Wine/bin/wineserver"
        if server.is_file() and (root / "Prefix").is_dir():
            # A setup that was cut off can leave Wine running for a while. WINEPREFIX selects this copy only.
            env = dict(PATH="/usr/bin:/bin", HOME=str(root / "Home"), WINEPREFIX=str(root / "Prefix"), WINEMSYNC="1")
            subprocess.run([server, "-k"], env=env, timeout=30, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    shutil.rmtree(work)


def sweep(folder, keep=None):
    """What interrupted builds left behind. The caller holds the menu lock, so none of them is running."""
    for work in [*folder.glob("refresh-*"), *(t for t in folder.glob("trial-*") if not os.path.lexists(t / "session"))]:
        if work != keep and work.is_dir() and not work.is_symlink():
            discard(work)


def switch(folder, args, recipe, slots, pending):
    # Keep recovery reachable even if publication of this recipe was interrupted.
    control = controller()
    target = pending or saved_profile(folder, recipe, slots, control)
    need(target, "No saved profile. Choose Build or Use first.")
    root = Path(target["profile"])

    def change(action, **kw):
        need(key() == recipe, "The checkout changed. Stop and retry with the original checkout.")
        a = argparse.Namespace(action=action, profile=root, **kw)
        return control.dispatch_locked(folder, a)

    print("Selected profile", root, flush=True)
    if args.action == "refresh":
        if not os.path.lexists(folder / control.upgrade.record_name(root)):
            need(root.name == "session" and root.parent.parent == folder
                 and root.parent.name.startswith("trial-"),
                 "Use controller.py register with the original external build first.")
            change("register", build=root.parent / "driver-build", source_sha256=target["sha256"])
        else:
            need(change("recover") == target["sha256"], "The saved build changed. Check the selected profile.")
        # Never re-import the client. Building and testing happens away from
        # the selected profile. The controller keeps only the verified driver.
        source = from_inputs(args.inputs, None)
        sweep(folder)
        with tempfile.TemporaryDirectory(prefix="refresh-", dir=folder) as job:
            built = Path(job) / "driver-build"
            digest = build_driver(source, built)
            if digest == target["sha256"]:
                print("This renderer is already installed.")
                return
            winner = change("update", build=built, source_sha256=digest)
    else:
        winner = change(args.action)
    print("Verified renderer", winner)
    available = read(folder / (recipe + ".json"))
    if not available or available[0] != entry(str(root), winner):
        print("To play with the restored renderer, use its matching source version.")
    else:
        print("Start will reuse this profile.")


def build_driver(args, built):
    return call("build", "--engine", args.engine, "--upstream", args.upstream,
                "--llvm", args.llvm, "--dxc", args.dxc, "--output", built)


def check_client(folder, args):
    # Reject incompatible choices before compiling. play.prepare checks again
    # after the build, before importing any files.
    play = reviewed_play()
    beside("newgame").admit(play.client, beside("installer").check)
    if args.grid_76:
        play.display_ok()
    source = Path(os.path.abspath(args.game))
    need(source.resolve(strict=True) == source and source.is_dir()
         and play.client.identify(source) == "import",
         "Choose the installed standalone Windows x64 game folder.")
    volume = folder.stat().st_dev
    need(source.stat().st_dev == volume, "Keep the game and your home folder on the same APFS volume.")
    if args.action == "build":
        need(play.probe.local(args.engine).stat().st_dev == volume,
             "Keep the Wine build and game on the same APFS volume.")


def unfinished(folder, engine):
    """The trial of an interrupted setup, if its driver is still the one that was built and tested for this recipe."""
    item = choice(folder, UNFINISHED)
    if not item:
        return None
    trial, play = Path(item["profile"]).parent, reviewed_play()
    need(trial.parent == folder and trial.name.startswith("trial-"), "Unexpected unfinished profile.")
    saved = [path for path in folder.glob("*.json") if re.fullmatch("[0-9a-f]{64}", path.stem) or path.name in (CURRENT, PENDING)]
    if any(entry["profile"] == item["profile"] for path in saved for entry in read(path)):
        (folder / UNFINISHED).unlink()  # It was finished and saved, so it may hold a sign-in. Leave it alone.
        return None
    try:
        data = play.verify_stamp(trial / "driver-build" / play.STAMP, item["sha256"])
        play.require(play.digests(play.outputs(trial / "driver-build")) == data["sha256"]
                     and play.clean_engine(play.probe.local(engine)) == data["wine"], "Another build.")
    except (OSError, ValueError):
        if trial.is_dir():
            discard(trial)
        (folder / UNFINISHED).unlink()
        return None
    if os.path.lexists(trial / "session"):  # Never selected, so never started. The import begins again.
        # Out of the trial first, so that a cut in the middle of removing it leaves nothing that looks like a profile.
        os.rename(trial / "session", Path(tempfile.mkdtemp(prefix="refresh-", dir=folder)) / "session")
    return item


def make(folder, args):
    check_client(folder, args)
    item = unfinished(folder, args.engine)
    sweep(folder, item and Path(item["profile"]).parent)
    if item:
        print("Continuing with the driver that is already built and tested.", flush=True)
    else:
        trial = Path(tempfile.mkdtemp(prefix="trial-", dir=folder))
        print("New private trial", trial, flush=True)
        item = entry(str(trial / "session"), build_driver(args, trial / "driver-build"))
        save(folder / UNFINISHED, [item])
        durable(folder)
    profile = Path(item["profile"])
    call("prepare", "--engine", args.engine, "--build", profile.parent / "driver-build", "--game", args.game,
         "--profile", profile, "--source-sha256", item["sha256"], *(["--grid-76"] if args.grid_76 else []))
    return item


def perform(folder, args):
    with locked(folder):
        pending = choice(folder, PENDING)
        need(not pending or args.action == "recover",
             "A renderer switch was interrupted. Choose Recover before continuing.")
        recipe = key()
        path = folder / (recipe + ".json")
        if args.action == "recover" and pending:
            return switch(folder, args, recipe, [], pending)
        slots = read(path)
        if args.action in ("refresh", "restore", "original", "recover"):
            return switch(folder, args, recipe, slots, None)
        if args.action in ("start", "capture", "compare", "check", "timing", "shaders", "filter", "fights"):
            chosen = choice(folder, CURRENT)
            need(not chosen or (slots and chosen == slots[0]),
                 "This renderer belongs to another source version. Use its checkout or choose Refresh.")
            need(slots, "No profile for this recipe. Choose Refresh to reuse a previous build, Build or Use.")
            if args.action == "compare":
                return compare(slots[0], args.last)
            pref = timing_file(folder, slots[0])
            if args.action == "timing":
                verify_or_play(slots[0], timing=args.mode)
                save(pref, args.mode)
                durable(folder)
                print("Saved frame timing for this renderer and profile.", args.mode.capitalize())
                return
            shader_pref = preference_file(folder, slots[0], "shaders")
            if args.action == "shaders":
                verify_or_play(slots[0], shaders=args.mode)
                save(shader_pref, args.mode)
                durable(folder)
                print("Saved shader mode for this renderer and profile.", args.mode.capitalize())
                return
            filter_pref = preference_file(folder, slots[0], "filter")
            if args.action == "filter":
                verify_or_play(slots[0], image_filter=args.mode)
                save(filter_pref, args.mode)
                durable(folder)
                print("Saved picture filter for this renderer and profile.", args.mode.capitalize())
                return
            fights_pref = preference_file(folder, slots[0], "fights")
            if args.action == "fights":
                verify_or_play(slots[0], fights=args.mode)
                save(fights_pref, args.mode)
                durable(folder)
                print("Saved fight settings for this renderer and profile.", args.mode.capitalize())
                return
            # A capture lasts for one launch and is never saved as a preference.
            capture = args.action == "capture"
            return verify_or_play(slots[0], capture or args.action == "start", selected_timing(pref),
                                  selected_shaders(shader_pref), selected_filter(filter_pref), capture,
                                  capture and args.early_handoff, selected_fights(fights_pref))
        if args.action == "previous":
            need(len(slots) == 2, "No previous profile for this recipe.")
            target = slots[1]
        elif args.action == "use":
            target = entry(os.path.abspath(args.profile), args.source_sha256)
        else:
            need(args.action == "build", "Unknown lab command.")
            target = make(folder, args)
        verify_or_play(target)
        need(key() == recipe, "The checkout changed during setup. Review it before retrying.")
        # First of all, so that no saved profile can ever be taken for an unfinished one. Losing this costs one build.
        (folder / UNFINISHED).unlink(missing_ok=True)
        durable(folder)
        if not slots or slots[0] != target:
            save(path, [target] + [item for item in slots if item["profile"] != target["profile"]][:1])
        (folder / CURRENT).unlink(missing_ok=True)
        durable(folder)
        print("Verified. Start will use", target["profile"])


PICK = """
on run argv
  try
    if item 1 of argv is "file" then
      set chosen to choose file with prompt (item 2 of argv)
    else
      set chosen to choose folder with prompt (item 2 of argv)
    end if
    return POSIX path of chosen
  on error number -128
    return ""
  end try
end run
"""


def pick(label, kind="folder"):
    path = subprocess.check_output(["/usr/bin/osascript", "-e", PICK, kind, label], text=True).rstrip("\n")
    if not path:
        raise SystemExit("Cancelled.")
    return Path(path)


def from_inputs(folder, game):
    # Resolve the exact reviewed filenames. Only pass paths, never shell commands.
    return argparse.Namespace(action="build", engine=folder / "grid-wine/engine",
                              upstream=folder / "dxmt-upstream", llvm=folder / "llvm-local/prefix",
                              dxc=folder / "dxc_2026_11_26.zip", game=game)


def preflight(folder):
    subprocess.run([sys.executable, "-IB", HERE / "check_inputs.py", folder, "--ready"], check=True)


def choose_inputs():
    while True:
        folder = pick("Choose DXMTInputs, the parent of grid-wine, llvm-local and dxmt-upstream")
        try:
            preflight(folder)
            return folder
        except subprocess.CalledProcessError:
            if input("Type R to choose another folder or press Return to stop  ").strip().lower() != "r":
                raise SystemExit(1) from None


def choose_grid():
    print("76 reconstructs 2432 × 1368 to 3008 × 1692 with a shorter display queue.")
    print("It requires a single unmirrored 1512 × 982 built-in display at 2×.")
    grid = input("Type 76 for that profile or press Return for a normal Retina window  ").strip()
    need(grid in ("", "76"), "Choose 76 or leave the selection empty.")
    return grid == "76"


def menu():
    print("PoE 2  •  DXMT source preview")
    print("G  Check game folder before setup     See labs/dxmt/Inputs.md for build instructions")
    print("S  Start     C  Check     T  Timing     R  Refresh renderer in place")
    print("E  Smoother fights     F  Picture filter     H  Shader compilation  (experimental)")
    print("V  Restore previous renderer     O  Restore original renderer     X  Recover")
    print("B  Build a fresh profile     U  Use existing     P  Previous profile")
    print("I  Check the prepared inputs only     M  Choose individual inputs")
    print("B needs the prepared DXMTInputs folder, then the installed standalone game folder.")
    choice = input("Choose a letter or press Return to cancel  ").strip().lower()
    if not choice:
        raise SystemExit(0)
    if choice == "g":
        game = pick("Your installed standalone Windows x64 game folder")
        return argparse.Namespace(action="check-client", game=game, grid_76=choose_grid())
    if choice == "f":
        print("1  Original    Standard picture (default)")
        print("2  Stable      Reduce shimmer in fine details on grid 76")
        number = input("Choose 1 or 2, or press Return to cancel  ").strip()
        if not number:
            raise SystemExit(0)
        need(number in ("1", "2"), "Choose one of the listed numbers.")
        return argparse.Namespace(action="filter", mode=FILTERS[int(number)-1])
    if choice == "e":
        print("1  On      Cheaper effects, fresher frames and kept shaders on grid 76 (default)")
        print("2  Off     Play without these experiments")
        number = input("Choose 1 or 2, or press Return to cancel  ").strip()
        if not number:
            raise SystemExit(0)
        need(number in ("1", "2"), "Choose one of the listed numbers.")
        return argparse.Namespace(action="fights", mode=FIGHTS[int(number)-1])
    if choice == "h":
        print("1  Off      Compile each pipeline normally (default)")
        print("2  Reuse    Keep matching vertex and pixel shaders in memory for this run")
        print("3  Verify   Compile fresh and check the cache for mismatches")
        print("4  Parallel       Translate a new vertex and pixel shader together when possible")
        print("5  Reuse + parallel    Try both in this profile")
        number = input("Choose 1–5, or press Return to cancel  ").strip()
        if not number:
            raise SystemExit(0)
        need(number in ("1", "2", "3", "4", "5"), "Choose one of the listed numbers.")
        return argparse.Namespace(action="shaders", mode=SHADERS[int(number)-1])
    if choice == "t":
        print("1  Standard     Default on every new build. Smoother fights (E) may start a frame later on grid 76")
        print("2  Responsive   Reduce how far ahead the CPU runs on grid 76")
        print("3  Smooth       Prefer even motion on grid 76, with some extra delay")
        number = input("Choose 1, 2 or 3, or press Return to cancel  ").strip()
        if not number:
            raise SystemExit(0)
        need(number in ("1", "2", "3"), "Choose one of the listed numbers.")
        return argparse.Namespace(action="timing", mode=TIMING[int(number)-1])
    if choice == "r":
        print("Refresh keeps the current game and profile. Close the client and patcher first.")
        return argparse.Namespace(action="refresh", inputs=choose_inputs())
    if choice in ("v", "o", "x"):
        action = {"v": "restore", "o": "original", "x": "recover"}[choice]
        return argparse.Namespace(action=action)
    if choice == "i":
        choose_inputs()
        print("Ready. Choose B in DXMT.command when you want to build.")
        raise SystemExit(0)
    if choice == "u":
        return argparse.Namespace(action="use", profile=pick("Choose the prepared lab profile"),
                                  source_sha256=input("Paste your retained source build digest  ").strip())
    if choice in ("b", "m"):
        print("Close the game and patcher. Use only trusted local inputs.")
        if choice == "b":
            folder = choose_inputs()
            a = from_inputs(folder, pick("Your installed standalone Windows x64 game folder"))
        else:
            a = argparse.Namespace(action="build", engine=pick("Clean x64 grid Wine engine folder"),
                                   upstream=pick("Pinned DXMT source checkout"), llvm=pick("x86_64 LLVM 15.0.7 prefix"),
                                   dxc=pick("Pinned DXC ZIP", "file"), game=pick("Your installed standalone x64 game folder"))
        a.grid_76 = choose_grid()
        if input("Build, test and import a fresh private copy? [y/N]  ").strip().lower() != "y":
            raise SystemExit("Cancelled.")
        return a
    need(choice in ("s", "c", "p"), "Choose one of the listed actions.")
    return argparse.Namespace(action={"s": "start", "c": "check", "p": "previous"}[choice])


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    actions = parser.add_subparsers(dest="action")
    client = actions.add_parser("check-client", allow_abbrev=False,
                                help="Check the standalone Windows game folder before building")
    client.add_argument("--game", type=Path, required=True)
    client.add_argument("--grid-76", action="store_true", help="Also check the built-in display for grid 76")
    refresh = actions.add_parser("refresh", allow_abbrev=False, help="Rebuild the driver in the current profile")
    refresh.add_argument("--inputs", type=Path, required=True)
    for name in ("check", "start", "previous", "restore", "original", "recover"):
        actions.add_parser(name)
    capture = actions.add_parser("capture", allow_abbrev=False,
                                 help="Start once and record numeric GPU pass costs. See Capture.md")
    capture.add_argument("--early-handoff", action="store_true", help="Also pass play.py --early-handoff for this launch")
    compare_ = actions.add_parser("compare", allow_abbrev=False, help="Show the latest recordings of this profile side by side")
    compare_.add_argument("--last", type=int, default=2, help="How many recordings, newest last")
    image = actions.add_parser("filter", allow_abbrev=False, help="Set the grid 76 picture filter")
    image.add_argument("mode", choices=FILTERS)
    fights = actions.add_parser("fights", allow_abbrev=False, help="Turn the grid 76 settings for smoother fights on or off")
    fights.add_argument("mode", choices=FIGHTS)
    shaders = actions.add_parser("shaders", allow_abbrev=False, help="Set the current profile's shader mode")
    shaders.add_argument("mode", choices=SHADERS)
    timing = actions.add_parser("timing", allow_abbrev=False, help="Save the current profile's frame timing")
    timing.add_argument("mode", choices=TIMING)
    use = actions.add_parser("use", allow_abbrev=False)
    use.add_argument("--profile", type=Path, required=True)
    use.add_argument("--source-sha256", required=True)
    build = actions.add_parser("build", allow_abbrev=False)
    for name in FIELDS:
        build.add_argument("--" + name, type=Path, required=True)
    build.add_argument("--grid-76", action="store_true")
    bundle = actions.add_parser("bundle", allow_abbrev=False,
                                help="Build from a prepared DXMTInputs folder and a standalone game folder")
    bundle.add_argument("--inputs", type=Path, required=True)
    bundle.add_argument("--game", type=Path, required=True)
    bundle.add_argument("--grid-76", action="store_true")
    args = parser.parse_args()
    need(sys.platform == "darwin" and os.getuid() != 0, "Run in your own macOS account.")
    if args.action in ("bundle", "refresh"):
        try:
            preflight(args.inputs)
        except subprocess.CalledProcessError:
            raise SystemExit(1) from None
    if args.action == "bundle":
        grid = args.grid_76
        args = from_inputs(args.inputs, args.game)
        args.grid_76 = grid
    if not args.action:
        args = menu()
    home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    if args.action == "check-client":
        check_client(home, args)
        print("Game folder and volume match." + (" Grid 76 display matches." if args.grid_76 else ""))
        print("No game was copied or started. Continue with labs/dxmt/Inputs.md.")
        return
    perform(home / ".poe2-dxmt-lab", args)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (OSError, ValueError, EOFError, subprocess.SubprocessError) as exc:
        raise SystemExit("Lab stopped. " + str(exc)) from None
