#!/usr/bin/env python3
"""What "Play PoE 2.command" does: set up whatever is missing, keep the renderer up to date, start the game.

This file decides which step comes next and says so in plain words. The scripts next to it do the work and
make every check: engine/build.py, llvm.py, check_inputs.py, desk.py and play.py. A step counts as finished
only after its script succeeded and its result passed those checks, so any interruption can simply continue.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import pwd
import shutil
import signal
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
GIB = 1 << 30
PYTHON = "/usr/bin/python3"
SYSTEM = "/usr/bin:/bin:/usr/sbin:/sbin"
AGAIN = "Open Play PoE 2 again. It goes on with this step."
# Pinned builds from pypi.org. pip refuses any other file.
TOOLS = (("cmake", "4.5.1", "0186dbbe478778bf84be5285ae3ed7efdf16cd7956aa10b150b52d3d3846c853"),
         ("meson", "1.11.2", "7e4f6e83fec83e3eaac928e058b073c7557b282c35b6a2024cea143a39926a39"),
         ("ninja", "1.13.2", "fd82e26c0706ad4ab88e5fdd26f3fab0a987a90f810160f6c322e752c6af298b"))
LLVM_URL = "https://github.com/llvm/llvm-project/releases/download/llvmorg-15.0.7/"
DXC_URL = "https://github.com/microsoft/DirectXShaderCompiler/releases/download/v1.10.2611/"
DXMT_URL = "https://github.com/3Shain/dxmt.git"
# Where Windows games usually are, below the home folder. This project's own launcher comes first.
DRIVES = ("Library/Application Support/PoE Wine/Prefix/drive_c", "Library/Application Support/*/Prefix/drive_c",
          "Library/Application Support/CrossOver/Bottles/*/drive_c", ".wine*/drive_c")
GAMES = ("Games/Path of Exile 2*", "Program Files*/Grinding Gear Games/Path of Exile 2*")
# Not searched: folders for which macOS would ask, our own work, and copies made for a test.
SKIPPED = {"Desktop", "Documents", "Downloads", "Library", "Movies", "Music", "Pictures", "Public",
           "DXMTInputs", "PoE2Session", "PoE2Recordings"}
COMPLETE = 100 * 10**9  # Bytes. A complete game has more, and it grows.
GROWTH = 10**9  # Bytes. A start that adds less than this was not a download any more.
QUIET = 30  # Seconds without a change after which a game folder counts as completely copied.
SCREEN = "Please unplug your other screens, open the lid, and choose Default in System Settings, Displays."
NEED = dict(tools=1, downloads=1, builds=8, game=150, install=6)  # GiB that a step can use. Measured: 0.2, 0.4, 4.1, not yet and 1.


def fetch(files, cache):
    """Download the missing release files, and what the Wine build needs into its cache. Runs in a process of its own."""
    import assemble
    import build
    patient = assemble.download

    def download(url, part, sha):
        # Now and then one connection crawls while a new one is fast. Leave such a connection a few times and continue the
        # file on another one. The builder's own function then finishes it at any speed and checks the whole file.
        for pause in (1, 2, 4, 8, 8, 8, 8, 0):
            code = subprocess.run(["/usr/bin/curl", "-q", "--proto", "=https", "-fsSL", "--connect-timeout", "20", "--speed-limit", "200000",
                                   "--speed-time", "15", "--max-filesize", str(assemble.MAX_BYTES), "-C", "-", "-o", part, url]).returncode
            if code not in (18, 22, 28, 35, 52, 55, 56, 92):  # Cut off, refused for the moment, or too slow.
                break
            time.sleep(pause)
        if code or assemble.digest(part) != sha:
            patient(url, part, sha)

    def one(path, url, sha):
        part = Path(path).with_name("." + Path(path).name + ".part")
        part.touch()
        download(url, part, sha)
        part.replace(path)

    assemble.download = download
    with ThreadPoolExecutor(3) as pool:  # One failure costs nothing that another one finished.
        jobs = [pool.submit(one, *file) for file in files]
        if cache:
            jobs.append(pool.submit(build.downloads, Path(cache), True))
    for job in jobs:
        job.result()


class Stop(Exception):
    """What happened in one sentence, and the one thing to do next."""


def load(path):
    spec = importlib.util.spec_from_file_location("oneclick_" + path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Setup:
    def __init__(self, home, repo=REPO):
        self.home, self.repo, self.lab = home, repo, repo / "labs/dxmt"
        self.inputs, self.folder = home / "DXMTInputs", home / ".poe2-dxmt-lab"
        self.logs = self.folder / "logs"
        self.desk = load(self.lab / "desk.py")
        self.play = self.desk.reviewed_play()
        self.checks = load(self.lab / "check_inputs.py")
        self.llvm, self.installer, self.shortcut = (load(self.lab / (name + ".py")) for name in ("llvm", "installer", "shortcut"))
        self.number, self.total, self.lock = 0, 0, None
        self.env = dict(HOME=str(home), USER=home.name, LOGNAME=home.name, LANG="en_US.UTF-8",
                        PATH=f"{self.inputs}/tools/bin:{SYSTEM}:/opt/homebrew/bin:/usr/local/bin",
                        TMPDIR=os.environ.get("TMPDIR", "/tmp"), GIT_CONFIG_GLOBAL="/dev/null",
                        GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")

    # ---- Talking and running ----

    def say(self, text):
        print(text, flush=True)

    def step(self, text):
        self.number += 1
        self.say(f"\nStep {self.number} of {self.total} · {text}")

    def begin(self, name, *cmd, awake=True):
        """Start one command. Its output goes to a log of its own."""
        self.logs.mkdir(mode=0o700, exist_ok=True)
        log = self.logs / (name + ".log")
        if log.exists():
            os.replace(log, log.with_suffix(".old"))
        with log.open("xb") as output:
            # It keeps our lock for as long as it runs. Only setup work keeps the Mac awake.
            return name, subprocess.Popen([*(("/usr/bin/caffeinate", "-i") if awake else ()), *map(str, cmd)], env=self.env, cwd=self.home,
                                          stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                                          pass_fds=(self.lock,) if self.lock is not None else ())

    def stay_awake(self, job):
        """No sleep while this one runs."""
        return subprocess.Popen(["/usr/bin/caffeinate", "-i", "-w", str(job.pid)], env=self.env, stdin=subprocess.DEVNULL)

    def wait(self, *jobs):
        """Wait for all of them, so that one failure costs nothing that another one finished."""
        start, told = time.monotonic(), 0
        while any(job.poll() is None for _, job in jobs):
            time.sleep(0.2)
            minutes = int(time.monotonic() - start) // 60
            if minutes >= told + 2:
                told = minutes
                self.say(f"  Still working, {minutes} minutes so far.")
        return [name for name, job in jobs if job.returncode]

    def run(self, name, *cmd, sorry, then=AGAIN):
        failed = self.wait(self.begin(name, *cmd))
        if failed:
            raise Stop(f"{sorry}\n{then}\nDetails: {self.logs / (name + '.log')}")

    def good(self, check, *args):
        """Whether one of the existing checks accepts a result."""
        try:
            check(*args)
        except (OSError, ValueError, RuntimeError, SystemExit, subprocess.SubprocessError):
            return False
        return True

    def room(self, step):
        free, need = shutil.disk_usage(self.home).free / GIB, NEED[step]
        if free < need:
            raise Stop(f"Your Mac has {free:.0f} GB free, and this step needs about {need} GB.\n"
                       "Free some space, then open Play PoE 2 again.")

    # ---- Results that a cut-off step must not fake ----

    def fresh(self, target):
        """Mark a result as unfinished and make room for it. Only what this script began is ever deleted."""
        mark = target.with_name("." + target.name + ".unfinished")
        if os.path.lexists(target):
            if mark.exists():
                shutil.rmtree(target)
            else:
                aside = target.with_name(target.name + time.strftime("-old-%Y%m%d-%H%M%S"))
                os.rename(target, aside)
                self.say(f"  Moved an unusable folder aside: {aside}")
        mark.touch()
        self.desk.durable(target.parent)

    def finished(self, target):
        target.with_name("." + target.name + ".unfinished").unlink()
        self.desk.durable(target.parent)

    def complete(self, target, check, *args):
        return not target.with_name("." + target.name + ".unfinished").exists() and self.good(check, *args)

    # ---- Step by step ----

    def check_mac(self):
        """What Play PoE 2.command could not ask before Python was there. It checks everything else each time."""
        self.step("Checking your Mac")
        if not self.good(self.play.wine.check_host):
            raise Stop("Apple's Command Line Tools are too old or not ready.\n"
                       "Open System Settings, General, Software Update, and install their update. Then open Play PoE 2 again.")

    def have_tools(self):
        for name, *_ in TOOLS:
            path = shutil.which(name, path=self.env["PATH"])
            if not path or subprocess.run([path, "--version"], env=self.env, stdout=subprocess.DEVNULL,
                                          stderr=subprocess.DEVNULL).returncode:
                raise ValueError("Missing " + name)

    def get_tools(self):
        self.step("Getting three small tools")
        target = self.inputs / "tools"
        if self.complete(target, self.have_tools):
            return self.say("  Already there.")
        self.room("tools")
        self.fresh(target)
        self.run("tools", PYTHON, "-I", "-m", "venv", target, sorry="The folder for the tools could not be made.")
        wanted = self.inputs / "tools/wanted.txt"
        wanted.write_text("".join(f"{name}=={version} --hash=sha256:{sha}\n" for name, version, sha in TOOLS))
        self.run("tools", target / "bin/python", "-I", "-m", "pip", "install", "--isolated", "--disable-pip-version-check",
                 "--no-cache-dir", "--no-deps", "--only-binary", ":all:", "--require-hashes", "-r", wanted,
                 sorry="The tools could not be downloaded.", then="Check your internet connection. " + AGAIN)
        if not self.good(self.have_tools):
            raise Stop("The tools do not start.\n" + AGAIN)
        self.finished(target)

    def archives(self):
        """The two release files. The compiler sources are only needed until the compiler is built."""
        files = [(self.checks.DXC_FILE, DXC_URL, self.play.probe.DXC)]
        if not self.have_llvm():
            files.append((self.llvm.SOURCE + ".tar.xz", LLVM_URL, self.llvm.SHA256))
        return [(self.inputs / name, url + name, sha) for name, url, sha in files]

    def check_source(self, path):
        self.checks.checkout(self.play, path, self.play.driver.DXMT)
        self.checks.checkout(self.play, path / self.play.driver.HEADERS, self.play.driver.DIRECTX)

    def get_sources(self):
        self.step("Downloading the parts that run Windows games")
        self.room("downloads")
        sorry, then = "A download did not finish.", "Check your internet connection. " + AGAIN
        files = [(str(path), url, sha) for path, url, sha in self.archives() if not self.good(self.checks.archive, self.play, path, sha)]
        cache = "" if self.have_wine() else self.inputs / "cache"
        if files or cache:
            code = ("import json, signal, sys; signal.signal(signal.SIGINT, signal.SIG_DFL); "
                    "sys.path[:0] = sys.argv[1:3]; import oneclick; oneclick.fetch(json.loads(sys.argv[3]), sys.argv[4])")
            self.run("download", PYTHON, "-IB", "-c", code, self.repo / "engine", self.lab, json.dumps(files), cache, sorry=sorry, then=then)
        source = self.inputs / "dxmt-upstream"
        if not self.complete(source, self.check_source, source):
            self.fresh(source)
            driver = self.play.driver
            for args in (("clone", "--no-checkout", DXMT_URL, source), ("-C", source, "checkout", "--detach", driver.DXMT),
                         ("-C", source, "submodule", "update", "--init", "--", driver.HEADERS)):
                self.run("download", "/usr/bin/git", *args, sorry=sorry, then=then)
            if not self.good(self.check_source, source):
                raise Stop("The downloaded parts are not the expected version.\n" + AGAIN)
            self.finished(source)

    def check_wine(self):
        self.play.clean_engine(self.play.probe.local(self.inputs / "grid-wine/engine"))
        self.checks.wine_tools(self.play, self.inputs / "grid-wine")

    def have_wine(self):
        return self.complete(self.inputs / "grid-wine", self.check_wine)

    def have_llvm(self):
        return self.complete(self.inputs / "llvm-local", self.checks.llvm_files, self.play,
                             self.inputs / "llvm-local/prefix", self.llvm.COMPONENTS)

    def build_tools(self):
        missing = [name for name, have in (("grid-wine", self.have_wine), ("llvm-local", self.have_llvm)) if not have()]
        self.step("Building these parts for your Mac")
        if not missing:
            return self.say("  Already there.")
        self.room("builds")
        self.say("  This took about 10 minutes on a very fast Mac (M5 Pro) and takes longer on others. It happens only once.")
        cores, memory = os.cpu_count() or 4, os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
        both = len(missing) == 2 and cores >= 10 and memory >= 16 * GIB  # Otherwise one after the other.
        jobs = {"grid-wine": cores * 2 // 3 if both else min(cores, 12), "llvm-local": cores // 3 if both else min(cores, 8)}
        make = {"grid-wine": (PYTHON, "-IB", self.repo / "engine/build.py", self.inputs / "grid-wine", "--lab-grid",
                              "--win64-only", "--cache", self.inputs / "cache"),
                "llvm-local": (PYTHON, "-IB", self.lab / "llvm.py", "--arch", "x86_64", "--archive",
                               self.inputs / (self.llvm.SOURCE + ".tar.xz"), "--output", self.inputs / "llvm-local")}
        failed = []
        for group in ([missing] if both else [[name] for name in missing]):
            for name in group:
                self.fresh(self.inputs / name)
            bad = self.wait(*[self.begin(name, *make[name], "--jobs", jobs[name]) for name in group])
            for name in set(group) - set(bad):
                self.finished(self.inputs / name)
            failed += bad
        have = {"grid-wine": self.have_wine, "llvm-local": self.have_llvm}
        failed += [name for name in missing if name not in failed and not have[name]()]
        if failed:
            raise Stop(f"One of the parts could not be built.\nCheck your internet connection. {AGAIN}\nDetails: {self.logs / (failed[0] + '.log')}")

    # ---- The game ----

    def places(self):
        """Folders that may hold the installed Windows game. Only their names are read here."""
        drives = [d for pattern in DRIVES for d in sorted(self.home.glob(pattern))]
        for folder in sorted(self.home.iterdir()):
            if folder.name in SKIPPED or folder.name.startswith(".") or folder.is_symlink() or not folder.is_dir():
                continue
            if folder.name.startswith("Path of Exile 2"):
                yield folder
            drives += [folder / "drive_c", folder / "Prefix/drive_c", *sorted(folder.glob("*/drive_c"))]
            yield from sorted(folder.glob("Path of Exile 2*"))
        for drive in drives:
            for pattern in GAMES:
                yield from sorted(drive.glob(pattern))

    def find_game(self):
        """The most recently patched complete game on the volume of the home folder, or None."""
        found, seen, volume = [], set(), self.home.stat().st_dev
        for path in self.places():
            try:
                if path in seen or path.resolve(strict=True) != path or self.play.client.identify(path) != "import":
                    continue
                info = (path / "Content.ggpk").stat()
            except (OSError, ValueError):
                continue
            seen.add(path)
            if info.st_dev == volume and info.st_size >= COMPLETE:
                found.append((-info.st_mtime, len(found), path))
        return min(found)[2] if found else None

    def settle(self, folders):
        """Wait for as long as somebody is still copying a game folder. Only names, sizes and dates are read."""
        told, failed = False, 0
        while failed < 10:
            try:
                newest = max((path.lstat().st_ctime for folder in folders() for path in (folder, *folder.rglob("*"))), default=0)
                failed = 0
            except OSError:  # Something was renamed meanwhile. If it stays unreadable, the client check decides.
                newest, failed = time.time(), failed + 1
            if abs(time.time() - newest) > QUIET:
                return
            if not told:
                self.say("  The game folder is still being copied, or just was. This continues by itself soon after that.")
                told = True
            time.sleep(5)

    def closed(self):
        if self.running():
            raise Stop("Path of Exile is open.\nClose the game and its patcher, then open Play PoE 2 again.")

    def choose_game(self):
        """An installed game on this Mac saves the big download. Otherwise the official installer brings the client."""
        self.step("Getting the game")
        self.closed()
        self.settle(self.places)
        game = self.find_game()
        if game:
            self.say(f"  Using the game that is already on this Mac: {game}\n"
                     "  It stays as it is. The setup makes its own copy, which takes almost no extra space.")
            return game
        return self.new_game()

    def check_new(self, folder):
        self.installer.check(folder / "PathOfExile.exe")
        self.play.require(os.path.lexists(folder / "Content.ggpk"), "Missing archive.")

    def new_game(self):
        """What the official installer leaves: the client and an empty archive. The client downloads the rest itself."""
        target, source, note = self.inputs / "new-game", self.inputs / "PathOfExile2Installer.exe", self.folder / "installer-wanted"
        if self.complete(target, self.check_new, target):
            return target
        if not source.is_file():
            note.touch()  # Play PoE 2.command then asks for the terms and gets it.
            raise Stop("The installer of the game is not there.\nOpen Play PoE 2 again. It gets the installer first.")
        self.room("game")
        self.fresh(target)
        try:
            self.installer.unpack(source, target)
        except ValueError as problem:
            os.replace(source, source.with_suffix(".refused"))
            note.touch()
            raise Stop(f"The installer of the game was not accepted. {problem}\nOpen Play PoE 2 again. It gets a new one.") from None
        except (OSError, subprocess.SubprocessError) as problem:  # A full disk, for example. The installer is fine.
            raise Stop(f"The installer of the game could not be unpacked: {getattr(problem, 'strerror', None) or problem}\n{AGAIN}") from None
        self.finished(target)
        self.say("  The installer is signed by Grinding Gear Games. The game downloads itself when it opens.")
        return target

    def panel(self):
        """Whether this Mac has the built-in screen that the fight settings are made for, even if it is not usable right now."""
        try:
            found = plistlib.loads(subprocess.check_output(["/usr/sbin/ioreg", "-a", "-r", "-c", "IOMobileFramebuffer", "-d", "1"]))
            return any(not item.get("external") and (item.get("DisplayWidth"), item.get("DisplayHeight")) == (3024, 1964) for item in found)
        except (OSError, ValueError, subprocess.SubprocessError, plistlib.InvalidFileException):
            return False

    def choose_screen(self):
        self.step("Choosing the best picture for your screen")
        if not self.good(self.play.display_ok) and self.panel():
            self.say(f"  {SCREEN}\n  This goes on by itself then. To play on another screen, close this window and see docs/ByHand.md.")
            while not self.good(self.play.display_ok):
                time.sleep(3)
        if self.good(self.play.display_ok):
            self.say("  Your screen gets the settings for smoother fights.")
            return True
        self.say("  Your screen gets the normal picture. The settings for smoother fights need a 14-inch MacBook Pro so far.")
        return False

    def running(self):
        lines = subprocess.check_output(["/bin/ps", "-axww", "-o", "comm="]).decode("utf-8", "replace").lower().splitlines()
        return any(line.replace("\\", "/").rsplit("/", 1)[-1].strip().startswith(("pathofexile", "client.exe")) for line in lines)

    def install(self, game, grid):
        self.step("Testing everything and putting it together")
        self.room("install")
        self.closed()
        self.say("  This took about a minute on a very fast Mac. A small window can appear for a moment.")
        self.run("install", PYTHON, "-IB", self.lab / "desk.py", "bundle", "--inputs", self.inputs, "--game", game,
                 *(["--grid-76"] if grid else []), sorry="The last step did not work.")

    # ---- Updates ----

    def situation(self):
        """What the saved profiles say: new, start, update, other or repair, and the profile it is about."""
        desk, folder = self.desk, self.folder
        pending = desk.choice(folder, desk.PENDING)
        if pending:
            return "repair", pending
        recipe = desk.key()
        slots, chosen = desk.read(folder / (recipe + ".json")), desk.choice(folder, desk.CURRENT)
        if slots:
            return ("start", slots[0]) if not chosen or chosen == slots[0] else ("other", chosen)
        target = desk.saved_profile(folder, recipe, slots, desk.controller())
        return ("update", target) if target else ("new", None)

    def launcher(self, item):
        """The copy of this project that matches a profile's renderer. Another version refuses to start it."""
        for path in sorted((self.folder / "launchers").glob("*")):
            if self.desk.SHA.fullmatch(path.name) and item in self.desk.read(self.folder / (path.name + ".json"))[:1]:
                return path
        return None

    def keep_launcher(self):
        """Keep the scripts that start this renderer, in case a later update does not work. Never a reason not to play."""
        target = self.folder / "launchers" / self.desk.key()
        part = target.with_name("part")
        try:
            if target.exists():
                return
            target.parent.mkdir(mode=0o700, exist_ok=True)
            if part.exists():
                shutil.rmtree(part)
            ours = shutil.ignore_patterns("__pycache__", ".*", "tmp*", "mock *")  # Without what running tests leave there.
            for name in ("labs/dxmt", "engine", "setup"):
                shutil.copytree(self.repo / name, part / name, ignore=ours)
            # The copy counts only if it can check the profile that it is meant to start.
            if not self.wait(self.begin("launcher", PYTHON, "-IB", part / "labs/dxmt/desk.py", "check")):
                os.rename(part, target)
                self.desk.durable(target.parent)
        except OSError as problem:
            self.say(f"  This version could not be kept for later updates: {problem.strerror or problem}")
            shutil.rmtree(part, ignore_errors=True)

    def failed_update(self, now=None):
        """Remember a failed update for a day. With an argument, whether this version failed since."""
        path = self.folder / "failed-update.json"
        if now is None:
            self.desk.save(path, [self.desk.key(), int(time.time())])
            return None
        try:
            recipe, when = json.loads(path.read_bytes())
            return recipe == self.desk.key() and 0 <= now - when < 86400
        except (OSError, ValueError, TypeError):
            return False

    def update(self, item):
        self.total = 5
        old = self.launcher(item)
        if old and self.failed_update(time.time()):
            self.say("The last update did not work, so the version from before starts. The update is tried again tomorrow.")
            return self.start(old, item)
        self.say("There is an update. Your game and your sign-in stay as they are.")
        try:
            self.prepare_inputs()
            self.step("Testing and installing the update")
            self.room("install")
            self.closed()
            self.say("  This took about a minute on a very fast Mac. A small window can appear for a moment.")
            self.run("update", PYTHON, "-IB", self.lab / "desk.py", "refresh", "--inputs", self.inputs,
                     sorry="The update could not be installed.")
        except Stop as problem:
            if self.running():
                raise
            self.say(f"\n{problem}")
            self.failed_update()
            if self.desk.choice(self.folder, self.desk.PENDING):
                self.repair()
            state, now = self.situation()
            if state == "start":
                return self.start(self.repo, now)
            if not old or now != item:
                raise Stop("The version from before cannot be started from here.\n"
                           "Open Play PoE 2 again to repeat the update.") from None
            self.say("\nThe update did not work. The version that worked before starts instead.")
            return self.start(old, item)
        self.play_current()

    def repair(self):
        self.say("An update was interrupted. Finishing or undoing it first.")
        self.run("repair", PYTHON, "-IB", self.lab / "desk.py", "recover", sorry="The interrupted update could not be repaired.",
                 then="Close the game and restart your Mac. Then open Play PoE 2 again.")

    # ---- The whole way ----

    def prepare_inputs(self):
        self.check_mac()
        self.inputs.mkdir(mode=0o700, exist_ok=True)
        self.get_tools()
        self.get_sources()
        self.build_tools()

    def first(self):
        self.total = 7
        self.say("\nThis happens only once. You can close this window at any time.\nThe next time you open Play PoE 2, it goes on where it stopped.")
        self.prepare_inputs()
        game = self.choose_game()
        self.install(game, self.choose_screen())
        self.play_current()

    def play_current(self):
        state, item = self.situation()
        if state != "start":
            raise Stop("The setup finished, but nothing was saved.\n" + AGAIN)
        (self.folder / "installer-wanted").unlink(missing_ok=True)
        self.keep_launcher()
        self.make_icon()
        self.start(self.repo, item)

    def make_icon(self):
        """Once, so that nobody who deletes the app gets it again and again. After a move it opens the new place."""
        told, place = self.folder / "icon-made", os.fsencode(self.repo)
        try:
            if told.exists() and told.read_bytes() == place:
                return
            app = self.shortcut.make(self.home, self.repo)
            told.write_bytes(place)
        except Exception as problem:  # Whatever it is, it is no reason not to play.
            return self.say(f"  The app Play PoE 2 could not be made: {getattr(problem, 'strerror', None) or problem}")
        if app:
            self.say("\nThere is an app now: Play PoE 2. Press Command and Space, type Play PoE 2, and press Return.\n"
                     "You also find it in Finder under Go, Home, Applications.")
        else:
            self.say(f"\nAnother app is already called Play PoE 2, so it was left alone. Open this file to play:\n{self.repo / self.shortcut.COMMAND}")

    def mend(self, game):
        """The first download can also replace the client. If that was cut off, put the signed one back."""
        program, spare = game / "PathOfExile.exe", self.inputs / "new-game/PathOfExile.exe"
        if not self.good(self.installer.check, program) and self.good(self.installer.check, spare):
            part = program.with_suffix(".part")
            shutil.copyfile(spare, part)
            os.replace(part, program)

    def start(self, source, item):
        profile = Path(item["profile"])
        if not profile.is_dir():
            raise Stop(f"The folder of your game is gone: {profile}\nPut it back, then open Play PoE 2 again.")
        if self.running():
            raise Stop("Path of Exile is already open.\nSwitch to it, or close it and open Play PoE 2 again.")
        if (profile / "display").read_text() == "76/47\n" and not self.good(self.play.display_ok):
            raise Stop("Your game is set up for the built-in screen alone, at its standard size (1512 × 982).\n"
                       "Unplug other screens and check System Settings, Displays. Then open Play PoE 2 again.")
        # The archive starts empty, and the client's own patcher fills it. The note stays until the archive was
        # large and a whole start added nothing more to it.
        archive, note = profile / "Prefix/drive_c" / self.play.client.GAME / "Content.ggpk", self.folder / "downloading"
        def size():
            return archive.stat().st_size if archive.exists() else 0
        before = size()
        if archive.exists() and before < COMPLETE:  # Also if another profile removed the note.
            note.touch()
        loading = note.exists()
        if loading:
            self.mend(archive.parent)
        if not self.playing:
            return self.say("\nEverything is ready. Open Play PoE 2 to play.")
        if loading and before < COMPLETE:
            self.say("\nThe game opens now and downloads itself. Leave this window open, the charger plugged in and the lid open.\n"
                     "If it stops, open Play PoE 2 again. When it is done, sign in inside the game.")
        else:
            self.say("\nStarting the game. Leave this window open while you play. Sign in only inside the game."
                     + ("\nIf a part of the download is missing, the game gets it now." if loading else ""))
        name, job = self.begin("play", PYTHON, "-IB", source / "labs/dxmt/desk.py", "start", awake=False)
        if loading:
            self.stay_awake(job)
        failed, after = job.wait(), size()
        if loading and after < COMPLETE:
            raise Stop("The game closed before its download was done.\nOpen Play PoE 2 again to go on with it.\n"
                       f"Details: {self.logs / 'play.log'} and {profile / 'Logs/Game.log'}")
        if failed:
            raise Stop(f"The game stopped with an error.\nOpen Play PoE 2 to try again.\nDetails: {self.logs / 'play.log'} and {profile / 'Logs/Game.log'}")
        if loading and after - before < GROWTH:
            note.unlink()

    def go(self, playing=True):
        self.playing = playing
        self.folder.mkdir(mode=0o700, exist_ok=True)
        self.lock = os.open(self.folder / "oneclick.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Stop("Play PoE 2 is already open in another window.\nUse that window, or wait until it is done.") from None
            state, item = self.situation()
            if state == "repair":
                self.repair()
                state, item = self.situation()
            if state == "new":
                self.first()
            elif state == "update":
                self.update(item)
            elif state == "start":
                self.play_current()
            else:  # Somebody went back to another renderer in the menu.
                source = self.launcher(item)
                if not source:
                    raise Stop("Your game belongs to another version of this project.\nOpen DXMT.command and press R to update it.")
                self.say("Your game belongs to another version of this project. Starting that one.")
                self.start(source, item)
        finally:
            os.close(self.lock)
            self.lock = None


def interrupted(number, frame):
    raise KeyboardInterrupt


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--no-start", action="store_true", help="Set everything up, but do not start the game")
    parser.add_argument("--find-game", action="store_true", help="Only print the installed game that a setup would use")
    args = parser.parse_args()
    if args.find_game:
        return print(Setup(Path(pwd.getpwuid(os.getuid()).pw_dir)).find_game() or "")
    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, interrupted)
    try:
        Setup(Path(pwd.getpwuid(os.getuid()).pw_dir)).go(not args.no_start)
    except Stop as problem:
        raise SystemExit(f"\nStopped. {problem}") from None
    except KeyboardInterrupt:
        # The builders and what they started belong to this window. End them with it.
        for number in (signal.SIGTERM, signal.SIGHUP):
            signal.signal(number, signal.SIG_IGN)
        try:
            print("\nStopped. Open Play PoE 2 again to continue.", flush=True)
        finally:
            if os.getpgrp() == os.getpid():
                os.killpg(os.getpgrp(), signal.SIGTERM)
        raise SystemExit(130) from None


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as problem:
        raise SystemExit(f"\nStopped. {problem}\n{AGAIN}") from None
