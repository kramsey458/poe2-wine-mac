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
import stat
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
PLAY = HERE / "play.py"
FIELDS = ("engine", "upstream", "llvm", "dxc", "game")
SHA = re.compile("[0-9a-f]{64}")


def need(ok, message):
    if not ok:
        raise ValueError(message)


def key():
    # Only import the reviewed adjacent launcher. A different recipe gets
    # its own slots so that an older checkout keeps working after an upgrade.
    need(PLAY.is_file() and PLAY.resolve() == PLAY, "Expected the local lab play.py.")
    spec = importlib.util.spec_from_file_location("lab_play", PLAY)
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    script.bind(HERE.parents[1])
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


def read(path):
    if not os.path.lexists(path):
        return []
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as f:
        private(f.fileno())
        raw = f.read(16385)
    need(len(raw) <= 16384, "Oversized approval record.")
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
    cmd = [sys.executable, "-IB", PLAY, action, *args]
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


def verify_or_play(item, start=False):
    path = Path(item["profile"])
    need(path.resolve(strict=True) == path, "Choose an unlinked lab profile.")
    call("play" if start else "check", "--profile", path, "--source-sha256", item["sha256"])


def make(folder, args):
    trial = Path(tempfile.mkdtemp(prefix="trial-", dir=folder))
    built, profile = trial / "driver-build", trial / "session"
    print("New private trial", trial, flush=True)
    source = call("build", "--engine", args.engine, "--upstream", args.upstream,
                  "--llvm", args.llvm, "--dxc", args.dxc, "--output", built)
    item = entry(str(profile), source)
    call("prepare", "--engine", args.engine, "--build", built, "--game", args.game,
         "--profile", profile, "--source-sha256", source, *(["--grid-76"] if args.grid_76 else []))
    return item


def perform(folder, args):
    with locked(folder):
        recipe = key()
        path = folder / (recipe + ".json")
        slots = read(path)
        if args.action in ("start", "check"):
            need(slots, "No profile for this recipe. Choose Build or Use in the menu.")
            return verify_or_play(slots[0], args.action == "start")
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
        if not slots or slots[0] != target:
            save(path, [target] + slots[:1])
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


def menu():
    print("DXMT source lab   •   separate from the installed launcher")
    print("S  Start     C  Check     B  Build     U  Use existing     P  Previous")
    print("I  Check the prepared inputs only     M  Choose individual inputs")
    print("B needs the prepared DXMTInputs folder, then the installed standalone game folder.")
    choice = input("Choose a letter or press Return to cancel  ").strip().lower()
    if not choice:
        raise SystemExit(0)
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
        print("76 runs at 2432 × 1368 and reconstructs to 3008 × 1692 on a 1512 × 982 built-in display.")
        print("This mode lowers the resolution of screen-space effects and uses a shorter display queue.")
        grid = input("Type 76 for that profile or press Return for a normal Retina window  ").strip()
        need(grid in ("", "76"), "Choose 76 or leave the selection empty.")
        a.grid_76 = grid == "76"
        if input("Build, test and import a fresh private copy? [y/N]  ").strip().lower() != "y":
            raise SystemExit("Cancelled.")
        return a
    need(choice in ("s", "c", "p"), "Choose one of the listed actions.")
    return argparse.Namespace(action={"s": "start", "c": "check", "p": "previous"}[choice])


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    actions = parser.add_subparsers(dest="action")
    for name in ("check", "start", "previous"):
        actions.add_parser(name)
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
    if args.action == "bundle":
        try:
            preflight(args.inputs)
        except subprocess.CalledProcessError:
            raise SystemExit(1) from None
        grid = args.grid_76
        args = from_inputs(args.inputs, args.game)
        args.grid_76 = grid
    if not args.action:
        args = menu()
    home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    perform(home / ".poe2-dxmt-lab", args)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (OSError, ValueError, EOFError, subprocess.SubprocessError) as exc:
        raise SystemExit("Lab stopped. " + str(exc)) from None
