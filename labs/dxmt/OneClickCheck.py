#!/usr/bin/env python3
"""Offline tests of "Play PoE 2.command". Invented home folders and tools. No download, build, Wine, window or game."""
import contextlib
import io
import json
import os
from pathlib import Path
import pty
import select
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import oneclick
from oneclick import Stop

A, B = "a" * 64, "b" * 64
EXE = b"MZ" + bytes(58) + b"@\0\0\0PE\0\0\x64\x86"  # The fields that the client check reads.


class Cut(KeyboardInterrupt):
    """Somebody closed the window."""


def good(path):
    if path.read_text() != "good":
        raise ValueError("Unfinished.")


class Job:
    def __init__(self, code=0):
        self.returncode = code

    def poll(self):
        return self.returncode

    wait = poll


class Case(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        enter = self.stack.enter_context
        self.home = Path(enter(tempfile.TemporaryDirectory())).resolve() / "tester"
        self.home.mkdir()
        self.out = enter(contextlib.redirect_stdout(io.StringIO()))
        for name in ("Popen", "run", "check_output"):
            enter(patch.object(subprocess, name, side_effect=AssertionError("external process")))
        self.calls, self.started, self.cut, self.broken, self.recipe = [], [], None, set(), A
        self.game = self.make_game("Library/Application Support/PoE Wine/Prefix/drive_c/Games/Path of Exile 2")
        self.grid, self.open, self.panel = True, False, False
        enter(patch.object(oneclick, "QUIET", -1))  # The invented game folders are new.
        enter(patch.object(oneclick, "COMPLETE", 4))
        self.disk = enter(patch.object(shutil, "disk_usage", return_value=SimpleNamespace(free=500 << 30)))

    def make_game(self, name, when=1000):
        path = self.home / name
        path.mkdir(parents=True)
        (path / "PathOfExile.exe").write_bytes(EXE)
        (path / "Content.ggpk").write_bytes(b"data")
        os.utime(path / "Content.ggpk", (when, when))
        return path

    def setup(self):
        s = oneclick.Setup(self.home)
        s.begin = lambda name, *cmd, awake=True: (name, self.command(name, [str(c) for c in cmd]))
        s.wait = lambda *jobs: [name for name, job in jobs if job.returncode]
        s.check_mac = lambda: s.step("Checking this Mac")
        s.have_tools = lambda: good(s.inputs / "tools/ninja")
        s.check_source = lambda path: good(path / "source")
        s.check_wine = lambda: good(s.inputs / "grid-wine/engine")
        s.checks = SimpleNamespace(DXC_FILE="dxc.zip", archive=lambda play, path, sha: good(path),
                                   llvm_files=lambda play, prefix, parts: good(prefix / "lib"))
        s.installer = SimpleNamespace(check=good, unpack=self.unpack)
        s.shortcut.picture = lambda: b"picture"
        s.running = lambda: self.open
        s.panel = lambda: self.panel
        s.desk.key = lambda: self.recipe
        s.desk.controller = lambda: SimpleNamespace(PREDECESSORS=(A, B))
        s.play.display_ok = lambda: s.play.require(self.grid, "Another screen.")
        self.s = s
        return s

    def unpack(self, source, target):
        self.calls.append("unpack")
        if source.read_text() != "good":
            raise ValueError("Not the original.")
        target.mkdir()
        (target / "PathOfExile.exe").write_text("half" if self.cut == "unpack" else "good")
        if self.cut == "unpack":
            self.cut = None
            raise Cut
        (target / "Content.ggpk").touch()

    def select(self, recipe, digest, chosen=False):
        profile = self.home / ".poe2-dxmt-lab/trial-1/session"
        profile.mkdir(parents=True, exist_ok=True)
        (profile / "display").write_text("76/47\n")
        item = self.s.desk.entry(str(profile), digest)
        self.s.desk.save(self.s.folder / (recipe + ".json"), [item])
        if chosen:
            self.s.desk.save(self.s.folder / self.s.desk.CURRENT, [item])
        return item

    def command(self, name, cmd):
        """What the real script would leave behind. A cut leaves half of it."""
        s, text = self.s, " ".join(cmd)
        what = next(w for key, w in (("-m venv", "venv"), ("-m pip", "pip"), ("oneclick.fetch", "files"), (" clone ", "clone"), (" checkout ", "checkout"),
                                     (" submodule ", "submodule"), ("engine/build.py", "wine"), ("llvm.py", "llvm"), ("desk.py bundle", "bundle"),
                                     ("desk.py check", "keep"), ("desk.py refresh", "refresh"), ("desk.py recover", "recover")) if key in text)
        self.calls.append(what)
        if what in self.broken:
            return Job(1)
        stop = self.cut == what
        def put(path, final="good"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("half" if stop else final)
        if what in ("wine", "llvm"):  # Both refuse a folder that exists.
            self.assertFalse(os.path.lexists(s.inputs / name))
        if what == "venv":
            put(s.inputs / "tools/bin/python")
        elif what == "pip":
            self.assertIn("--require-hashes", cmd)
            put(s.inputs / "tools/ninja")
        elif what == "files":
            for path, url, sha in json.loads(cmd[-2]):
                path = Path(path)
                put(path.with_name("." + path.name + ".part") if stop else path)
        elif what == "clone":
            self.assertFalse(os.path.lexists(s.inputs / "dxmt-upstream"))
            put(s.inputs / "dxmt-upstream/source", "cloned")
        elif what == "submodule":
            put(s.inputs / "dxmt-upstream/source")
        elif what == "wine":
            self.assertIn("--lab-grid --win64-only", text)
            put(s.inputs / "grid-wine/engine")
        elif what == "llvm":
            put(s.inputs / "llvm-local/prefix/lib")
        elif what == "bundle" and not stop:
            self.assertEqual("--grid-76" in cmd, self.grid)
            self.imported = cmd[cmd.index("--game") + 1]
            self.select(self.recipe, A)
        elif what == "refresh" and not stop:
            self.select(self.recipe, B, chosen=True)
        if stop:
            self.cut = None
            raise Cut
        return Job()

    def go(self, playing=True):
        s = self.setup()
        s.start = lambda source, item: self.started.append((source, item["sha256"]))
        s.go(playing)


class First(Case):
    ALL = ["venv", "pip", "files", "clone", "checkout", "submodule", "wine", "llvm", "bundle", "keep"]

    def test_one_double_click_does_everything_and_the_next_one_only_starts(self):
        self.go()
        self.assertEqual(self.calls, self.ALL)
        self.assertEqual(self.started, [(oneclick.REPO, A)])
        for n in range(1, 8):
            self.assertIn(f"Step {n} of 7 · ", self.out.getvalue())
        self.calls.clear()
        self.go()
        self.assertEqual((self.calls, len(self.started)), ([], 2))
        self.assertTrue((self.home / f".poe2-dxmt-lab/launchers/{A}/labs/dxmt/desk.py").is_file())

    def test_it_continues_after_a_cut_in_any_command(self):
        for n, what in enumerate(self.ALL):
            with self.subTest(what):
                for name in ("DXMTInputs", ".poe2-dxmt-lab"):
                    shutil.rmtree(self.home / name, ignore_errors=True)
                self.calls.clear()
                self.started.clear()
                self.cut = what
                with self.assertRaises(Cut):
                    self.go()
                self.assertEqual((self.calls, self.started), (self.ALL[:n + 1], []))
                self.calls.clear()
                self.go()
                # A cut-off result is made again from its beginning. Finished ones before it stay.
                first = {"pip": 0, "checkout": 3, "submodule": 3, "llvm": 6}.get(what, n)
                # The archives are checked again for as long as Wine still needs them.
                self.assertEqual(self.calls, (["files"] if 2 < first < 8 else []) + self.ALL[first:])
                self.assertEqual(self.started, [(oneclick.REPO, A)])
                self.assertFalse(list(self.home.glob("DXMTInputs/*-old-*")))
                self.assertFalse(list(self.home.glob("DXMTInputs/.*.unfinished")))

    def test_a_failed_command_says_what_to_do_and_the_next_run_repeats_it(self):
        for what, words in (("pip", "internet"), ("files", "internet"), ("submodule", "internet"), ("wine", "could not be built"),
                            ("llvm", "could not be built"), ("bundle", "last step did not work")):
            with self.subTest(what):
                shutil.rmtree(self.home / "DXMTInputs", ignore_errors=True)
                self.broken = {what}
                with self.assertRaisesRegex(Stop, f"(?s){words}.*Play PoE 2 again.*logs/"):
                    self.go()
                self.assertFalse(self.started)
        self.broken = set()
        self.go()
        self.assertEqual(len(self.started), 1)

    def test_one_failed_build_keeps_the_other(self):
        for bad, kept in (("llvm", "wine"), ("wine", "llvm")):
            shutil.rmtree(self.home / "DXMTInputs", ignore_errors=True)
            self.broken = {bad}
            with self.assertRaises(Stop):
                self.go()
            self.calls.clear()
            self.broken = {"bundle"}
            with self.assertRaises(Stop):
                self.go()
            self.assertIn(bad, self.calls)
            self.assertNotIn(kept, self.calls)

    def test_results_made_by_hand_are_used_and_unusable_ones_moved_aside(self):
        inputs = self.home / "DXMTInputs"
        for name, text in (("tools/ninja", "good"), ("dxc.zip", "good"), ("dxmt-upstream/source", "good"), ("grid-wine/engine", "broken"),
                           ("llvm-local/prefix/lib", "good")):
            (inputs / name).parent.mkdir(parents=True, exist_ok=True)
            (inputs / name).write_text(text)
        self.go()
        self.assertEqual(self.calls, ["files", "wine", "bundle", "keep"])
        old, = inputs.glob("grid-wine-old-*")
        self.assertEqual((old / "engine").read_text(), "broken")

    def test_the_real_checks_refuse_an_empty_folder(self):
        s = oneclick.Setup(self.home)
        s.inputs.mkdir()
        self.assertFalse(s.have_wine() or s.have_llvm() or s.good(s.have_tools) or s.good(s.check_source, s.inputs / "dxmt-upstream"))
        self.assertEqual([p.name for p, _, _ in s.archives()], ["dxc_2026_11_26.zip", "llvm-project-15.0.7.src.tar.xz"])

    def test_too_little_space(self):
        self.setup()
        self.disk.return_value = SimpleNamespace(free=5 << 30)
        with self.assertRaisesRegex(Stop, "5 GB free.*8 GB"):
            self.s.room("builds")

    def test_two_windows(self):
        self.go()
        with open(self.home / ".poe2-dxmt-lab/oneclick.lock") as other:
            oneclick.fcntl.flock(other, oneclick.fcntl.LOCK_EX)
            with self.assertRaisesRegex(Stop, "another window"):
                self.go()


class Game(Case):
    def test_places(self):
        self.setup()
        self.assertEqual(self.s.find_game(), self.game)
        for n, name in enumerate(("Library/Application Support/Some Launcher/Prefix/drive_c/Program Files (x86)/Grinding Gear Games/Path of Exile 2 - x",
                                  "Library/Application Support/CrossOver/Bottles/PoE/drive_c/Program Files (x86)/Grinding Gear Games/Path of Exile 2",
                                  ".wine/drive_c/Program Files/Grinding Gear Games/Path of Exile 2", "Prefixes/one/drive_c/Games/Path of Exile 2",
                                  "Path of Exile 2", "Games/Path of Exile 2 Windows")):
            path = self.make_game(name, 2000 + n)
            self.assertEqual(self.s.find_game(), path)  # The one that was patched last.
        for name in ("PoE2Session/Prefix/drive_c/Games/Path of Exile 2", "Documents/Path of Exile 2"):
            self.make_game(name, 9000)
            self.assertEqual(self.s.find_game(), path)

    def test_unusable_folders(self):
        (self.game / "steam_api64.dll").touch()
        link = self.home / "Path of Exile 2"
        link.symlink_to(self.make_game("Documents/Path of Exile 2"))
        self.make_game("Games/Path of Exile 2")
        (self.home / "Games/Path of Exile 2/Content.ggpk").write_bytes(b"cut")  # Too small for a complete game.
        self.setup()
        self.assertIsNone(self.s.find_game())

    def test_without_a_game_the_official_installer_brings_it(self):
        shutil.rmtree(self.game)
        source = self.home / "DXMTInputs/PathOfExile2Installer.exe"
        wanted = self.home / ".poe2-dxmt-lab/installer-wanted"
        with self.assertRaisesRegex(Stop, "installer of the game is not there"):
            self.go()
        self.assertTrue(wanted.exists())
        source.write_text("good")
        # A full disk is not the installer's fault.
        with patch.object(self, "unpack", side_effect=OSError(28, "No space left on device")), \
                self.assertRaisesRegex(Stop, "could not be unpacked: No space left on device\n"):
            self.go()
        self.disk.return_value = SimpleNamespace(free=149 << 30)
        with self.assertRaisesRegex(Stop, "149 GB free.*150 GB"):
            self.go()
        self.disk.return_value = SimpleNamespace(free=500 << 30)
        self.assertEqual((source.read_text(), wanted.exists()), ("good", True))
        source.write_text("bad")
        with self.assertRaisesRegex(Stop, "(?s)not accepted. Not the original.*gets a new one"):
            self.go()
        # The next start of the double-clicked file downloads it again, because it is not there any more.
        self.assertEqual((source.exists(), source.with_suffix(".refused").read_text(), self.started), (False, "bad", []))
        source.write_text("good")
        self.cut = "unpack"
        with self.assertRaises(Cut):
            self.go()
        self.calls.clear()
        self.go()
        self.assertEqual((self.calls, len(self.started), wanted.exists()), (["unpack", "bundle", "keep"], 1, False))
        new = self.home / "DXMTInputs/new-game"
        self.assertEqual((self.imported, (new / "Content.ggpk").stat().st_size), (str(new), 0))
        self.assertFalse(list(self.home.glob("DXMTInputs/*-old-*")))

    def test_an_installed_game_saves_the_download(self):
        self.go()
        self.assertNotIn("unpack", self.calls)
        self.assertEqual(self.imported, str(self.game))
        self.assertIn("already on this Mac", self.out.getvalue())

    def test_other_screens_get_retina(self):
        self.grid = False
        self.go()
        self.assertIn("the normal picture", self.out.getvalue())

    def test_the_right_screen_in_the_wrong_state_is_waited_for(self):
        self.grid, self.panel, waits = False, True, []
        def sleep(seconds):
            waits.append(seconds)
            self.grid = len(waits) == 3
        with patch.object(oneclick.time, "sleep", sleep):
            self.go()  # The fake builder checks that it is asked for grid 76.
        text = self.out.getvalue()
        self.assertEqual((waits, text.count("unplug your other screens")), ([3] * 3, 1))

    def test_the_panel_is_recognized(self):
        s = oneclick.Setup(self.home)
        inner, outer = dict(DisplayWidth=3024, DisplayHeight=1964), dict(DisplayWidth=3024, DisplayHeight=1964, external=True)
        for screens, found in (([inner, outer], True), ([outer], False), ([dict(DisplayWidth=3456, DisplayHeight=2234)], False), ([], False)):
            with patch.object(subprocess, "check_output", return_value=oneclick.plistlib.dumps(screens)):
                self.assertEqual(s.panel(), found)
        for bad in (b"", b"text"):
            with patch.object(subprocess, "check_output", return_value=bad):
                self.assertFalse(s.panel())

    def test_a_game_that_is_still_being_copied_is_waited_for(self):
        shutil.rmtree(self.game)
        game, waits = self.make_game("Path of Exile 2"), []
        exe = (game / "PathOfExile.exe").rename(self.home / "later")
        base = oneclick.time.time()
        def sleep(seconds):
            waits.append(seconds)
            if len(waits) == 4:
                exe.rename(game / "PathOfExile.exe")
        s = self.setup()
        with patch.object(oneclick, "QUIET", 30), patch.object(oneclick.time, "sleep", sleep), \
                patch.object(oneclick.time, "time", lambda: base + 5 * len(waits)):
            self.assertEqual(s.choose_game(), game)
            self.assertGreaterEqual(len(waits), 6)
            self.assertEqual(self.out.getvalue().count("still being copied"), 1)
            waits += [5] * 9
            before = len(waits)
            s.settle(s.places)
            self.assertEqual(len(waits), before)

    def test_an_open_game_is_never_copied(self):
        self.open = True
        with self.assertRaisesRegex(Stop, "Close the game"):
            self.go()
        self.assertNotIn("bundle", self.calls)


class Later(Case):
    def install(self):
        self.go()
        self.calls.clear()
        self.started.clear()

    def test_a_new_renderer_is_installed_in_the_same_profile(self):
        self.install()
        self.recipe = B
        self.go()
        self.assertEqual((self.calls, self.started), (["refresh", "keep"], [(oneclick.REPO, B)]))
        self.assertTrue((self.home / f".poe2-dxmt-lab/launchers/{B}").is_dir())

    def test_a_failed_update_starts_the_old_version_and_waits_a_day(self):
        self.install()
        self.recipe, self.broken = B, {"refresh"}
        old = self.home / f".poe2-dxmt-lab/launchers/{A}"
        self.go()
        self.assertEqual((self.calls, self.started), (["refresh"], [(old, A)]))
        self.assertIn("The version that worked before starts instead", self.out.getvalue())
        self.go()
        self.assertEqual((self.calls, self.started), (["refresh"], [(old, A)] * 2))
        self.broken = set()
        with patch.object(oneclick.time, "time", return_value=oneclick.time.time() + 90000):
            self.go()
        self.assertEqual(self.started[-1], (oneclick.REPO, B))

    def test_a_cut_update_is_repeated(self):
        self.install()
        self.recipe, self.cut = B, "refresh"
        with self.assertRaises(Cut):
            self.go()
        self.go()
        self.assertEqual((self.calls, self.started), (["refresh", "refresh", "keep"], [(oneclick.REPO, B)]))

    def test_an_interrupted_switch_is_repaired_first(self):
        self.install()
        s = self.setup()
        pending = s.folder / s.desk.PENDING
        s.desk.save(pending, s.desk.read(s.folder / (A + ".json")))
        real = self.command
        def command(name, cmd):
            if "recover" in cmd:
                pending.unlink()
            return real(name, cmd)
        self.command = command
        self.go()
        self.assertEqual((self.calls, self.started), (["recover"], [(oneclick.REPO, A)]))

    def test_a_missing_input_comes_back_before_the_update(self):
        self.install()
        shutil.rmtree(self.home / "DXMTInputs/llvm-local")
        self.recipe = B
        self.go()
        self.assertEqual(self.calls, ["llvm", "refresh", "keep"])

    def test_a_renderer_restored_in_the_menu_stays(self):
        self.install()
        s = self.setup()
        self.recipe = B
        self.select(B, B)
        s.desk.save(s.folder / s.desk.CURRENT, s.desk.read(s.folder / (A + ".json")))
        self.go()
        self.assertEqual((self.calls, self.started), ([], [(self.home / f".poe2-dxmt-lab/launchers/{A}", A)]))

    def test_a_copy_that_cannot_check_the_profile_is_not_kept(self):
        self.broken = {"keep"}
        self.go()
        self.assertEqual(len(self.started), 1)
        self.assertFalse((self.home / f".poe2-dxmt-lab/launchers/{A}").exists())

    def test_a_full_disk_does_not_stop_the_game(self):
        with patch.object(shutil, "copytree", side_effect=OSError(28, "No space left on device")):
            self.go()
        self.assertEqual(len(self.started), 1)
        self.assertIn("could not be kept for later updates: No space left", self.out.getvalue())
        self.assertFalse(list(self.home.glob(".poe2-dxmt-lab/launchers/*")))

    def starting(self, size=None):
        """The saved profile, with an archive of this size, and a setup that really starts it."""
        s = self.setup()
        s.playing, oneclick.COMPLETE = True, 100 * 10**9
        item = s.desk.read(s.folder / (A + ".json"))[0]
        game = Path(item["profile"]) / "Prefix/drive_c/Games/Path of Exile 2"
        if size is not None:
            game.mkdir(parents=True, exist_ok=True)
            with (game / "Content.ggpk").open("wb") as archive:
                archive.truncate(size)
        self.codes, self.launched = [0], []
        def begin(name, *cmd, awake=True):
            self.launched.append((name, [str(c) for c in cmd], awake))
            return name, Job(self.codes[0])
        s.begin = begin
        self.awake = []
        s.stay_awake = self.awake.append
        return s, item, game

    def test_start(self):
        self.install()
        s, item, _ = self.starting()
        s.playing = False
        s.start(oneclick.REPO, item)
        self.assertEqual(self.launched, [])
        s.playing = True
        s.start(oneclick.REPO, item)
        self.assertEqual(self.launched, [("play", [oneclick.PYTHON, "-IB", str(HERE / "desk.py"), "start"], False)])
        self.codes[0] = 1
        with self.assertRaisesRegex(Stop, "Game.log"):
            s.start(oneclick.REPO, item)
        self.grid = False
        with self.assertRaisesRegex(Stop, "Unplug other screens"):
            s.start(oneclick.REPO, item)
        self.open = True
        with self.assertRaisesRegex(Stop, "already open"):
            s.start(oneclick.REPO, item)
        shutil.rmtree(item["profile"])
        with self.assertRaisesRegex(Stop, "is gone"):
            s.start(oneclick.REPO, item)

    def test_the_first_download_goes_on_until_it_is_complete(self):
        self.install()
        s, item, game = self.starting(0)
        (game / "PathOfExile.exe").write_text("good")
        note = s.folder / "downloading"
        for size, code in ((0, 1), (0, 0), (5, 1), (5, 0), (oneclick.COMPLETE - 1, 0)):
            os.truncate(game / "Content.ggpk", size)
            self.codes[0] = code
            with self.assertRaisesRegex(Stop, "before its download was done.*\n.*again to go on"):
                s.start(oneclick.REPO, item)
            self.assertTrue(note.exists())
            note.unlink()  # As a start of another, complete profile would do.
        self.assertEqual(len(self.awake), 5)
        os.truncate(game / "Content.ggpk", 5)
        # It is large enough now, but only a start that adds nothing more shows that nothing is missing.
        begin, target = s.begin, oneclick.COMPLETE
        def grow(*args, **options):
            os.truncate(game / "Content.ggpk", target)
            return begin(*args, **options)
        s.begin = grow
        for code, target in ((0, oneclick.COMPLETE), (0, 156 * 10**9), (1, 156 * 10**9)):
            self.codes[0] = code
            with (self.assertRaisesRegex(Stop, "stopped with an error") if code else contextlib.nullcontext()):
                s.start(oneclick.REPO, item)
            self.assertTrue(note.exists())
        self.codes[0], target = 0, target + 10**8
        self.out.truncate(0)
        s.start(oneclick.REPO, item)
        self.assertFalse(note.exists())
        self.assertIn("If a part of the download is missing", self.out.getvalue())
        self.out.truncate(0)
        s.start(oneclick.REPO, item)
        self.assertNotIn("download", self.out.getvalue())
        self.assertEqual(len(self.awake), 9)  # Not for a normal start.

    def test_a_client_that_was_cut_off_while_it_replaced_itself_comes_back(self):
        self.install()
        s, item, game = self.starting(0)
        exe, spare = game / "PathOfExile.exe", s.inputs / "new-game/PathOfExile.exe"
        spare.parent.mkdir()
        spare.write_text("good")
        for state in (None, "half"):
            exe.unlink(missing_ok=True)
            if state:
                exe.write_text(state)
            with self.assertRaises(Stop):
                s.start(oneclick.REPO, item)
            self.assertEqual(exe.read_text(), "good")
        s.installer.check = lambda path: None  # Every signed client is fine, also a newer one.
        exe.write_text("newer")
        with self.assertRaises(Stop):
            s.start(oneclick.REPO, item)
        self.assertEqual(exe.read_text(), "newer")
        # Outside the first download nobody touches the client.
        (s.folder / "downloading").unlink()
        s.installer.check = good
        os.truncate(game / "Content.ggpk", oneclick.COMPLETE)
        s.start(oneclick.REPO, item)
        self.assertEqual(exe.read_text(), "newer")


class Icon(Case):
    def app(self):
        return self.home / "Applications/Play PoE 2.app"

    def test_it_is_made_once_and_opens_this_project(self):
        self.go()
        play = self.app() / "Contents/MacOS/play"
        self.assertIn(str(oneclick.REPO), play.read_text())
        self.assertTrue(os.access(play, os.X_OK))
        self.assertIn("There is an app now", self.out.getvalue())
        subprocess.Popen.side_effect = subprocess.run.side_effect = None
        shutil.rmtree(self.app())
        self.go()
        self.assertFalse(self.app().exists())  # Somebody deleted it.
        (self.home / ".poe2-dxmt-lab/icon-made").write_text("/another/place")
        self.go()
        self.assertTrue(self.app().exists())

    def test_a_foreign_app_is_left_alone(self):
        for make in (lambda: self.app().mkdir(parents=True), lambda: self.app().symlink_to(self.home), lambda: self.app().write_text("x")):
            self.app().parent.mkdir(exist_ok=True)
            make()
            before = os.lstat(self.app())
            (self.home / ".poe2-dxmt-lab/icon-made").unlink(missing_ok=True)
            self.go()
            self.assertEqual(os.lstat(self.app()), before)
            self.assertIn("so it was left alone", self.out.getvalue())
            self.app().rmdir() if self.app().is_dir() and not self.app().is_symlink() else self.app().unlink()

    def test_ours_is_repaired_in_its_place(self):
        s = self.setup()
        app = s.shortcut.make(self.home, self.home / "one")
        play = app / "Contents/MacOS/play"
        for spoil in (lambda: None, play.unlink, lambda: play.write_bytes(b"\xff\xfe"), lambda: play.chmod(0o600), lambda: shutil.rmtree(app / "Contents/Resources")):
            spoil()
            self.assertEqual((s.shortcut.ours(app), s.shortcut.make(self.home, self.home / "two words' $x")), (True, app))
            self.assertIn("two words", play.read_text())
            self.assertTrue(os.access(play, os.X_OK))
            self.assertEqual((app / "Contents/Resources/icon.icns").read_bytes()[-7:], b"picture")
        self.assertEqual([p.name for p in app.parent.iterdir()], [app.name])
        self.assertIn("Not made or supported by Grinding Gear Games", (app / "Contents/Info.plist").read_text())

    def test_a_damaged_app_or_note_is_no_reason_not_to_play(self):
        self.go()
        info, note = self.app() / "Contents/Info.plist", self.home / ".poe2-dxmt-lab/icon-made"
        for spoiled in (info.read_bytes()[:90], oneclick.plistlib.dumps(["list"]), b"", b"\xff\xfe"):
            info.write_bytes(spoiled)
            note.write_bytes(b"\xff\xfe")
            self.go()
            self.assertEqual(info.read_bytes(), spoiled)
            self.assertIn("so it was left alone", self.out.getvalue())
        self.assertEqual(len(self.started), 5)
        with patch.object(oneclick, "load", side_effect=oneclick.load):
            s = self.setup()
            note.unlink()
            s.shortcut.make = lambda *args: {}["anything"]
            s.make_icon()
        self.assertIn("could not be made", self.out.getvalue())

    def test_no_app_is_no_reason_not_to_play(self):
        (self.home / "Applications").write_text("a file")
        self.go()
        self.assertEqual(len(self.started), 1)
        self.assertIn("could not be made", self.out.getvalue())


class Download(unittest.TestCase):
    def test_a_crawling_connection_is_replaced_and_every_file_is_checked(self):
        for codes, patient in (([28, 56, 22, 0], False), ([0], False), ([28] * 8, True), ([6], True), ([0, "bad"], True)):
            with self.subTest(codes), tempfile.TemporaryDirectory() as tmp:
                path, runs, calls = Path(tmp).resolve() / "file.zip", [], []
                def run(cmd):
                    part = cmd[cmd.index("-o") + 1]
                    self.assertEqual((part.name, cmd[cmd.index("-C") + 1], cmd[-1]), (".file.zip.part", "-", "https://host/file.zip"))
                    runs.append(part)
                    code = codes[len(runs) - 1]
                    part.write_text("half" if code or "bad" in codes else "good")
                    return SimpleNamespace(returncode=code)
                def slow(url, part, sha):
                    calls.append(url)
                    part.write_text("good")
                assemble = SimpleNamespace(download=slow, digest=lambda part: part.read_text(), MAX_BYTES=9)
                build = SimpleNamespace(downloads=lambda cache, win64_only: calls.append((cache, win64_only)))
                with patch.dict(sys.modules, assemble=assemble, build=build), patch.object(subprocess, "run", side_effect=run), \
                        patch.object(oneclick.time, "sleep"):
                    oneclick.fetch([(str(path), "https://host/file.zip", "good")], "")
                    self.assertEqual((path.read_text(), calls), ("good", ["https://host/file.zip"] if patient else []))
                    self.assertEqual(len(runs), len([c for c in codes if c != "bad"]))
                    oneclick.fetch([], tmp)
                    self.assertEqual(calls[-1], (Path(tmp), True))

    def test_the_real_functions_that_it_uses_exist(self):
        code = "import sys; sys.path[:0] = sys.argv[1:]; import oneclick, assemble, build; assemble.download, assemble.digest, assemble.MAX_BYTES, build.downloads"
        subprocess.run([sys.executable, "-IB", "-c", code, str(oneclick.REPO / "engine"), str(HERE)], check=True)


class Command(unittest.TestCase):
    def test_a_real_command_has_a_log_and_a_clean_environment(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, CFLAGS="-bad"), contextlib.redirect_stdout(io.StringIO()):
            s = oneclick.Setup(Path(tmp).resolve())
            s.folder.mkdir()
            s.run("one", "/bin/sh", "-c", "echo hello; echo ${CFLAGS-none}; echo $PATH", sorry="No")
            text = (s.logs / "one.log").read_text().split("\n")
            self.assertEqual(text[:2], ["hello", "none"])
            self.assertTrue(text[2].startswith(str(s.inputs / "tools/bin") + ":/usr/bin:"))
            with self.assertRaisesRegex(Stop, "(?s)No.*one.log"):
                s.run("one", "/bin/sh", "-c", "exit 3", sorry="No")
            self.assertTrue((s.logs / "one.old").is_file())

    def test_a_mac_that_stays_awake_sleeps_again_afterwards(self):
        s, job = oneclick.Setup(HERE), subprocess.Popen(["/bin/sleep", "0.2"])
        self.assertEqual((s.stay_awake(job).wait(10), job.wait(10)), (0, 0))


class FirstMinute(unittest.TestCase):
    """The double-clicked file itself, with fake tools and an invented home folder."""
    TOOLS = dict(
        sysctl="echo 1", uname="echo arm64", sw_vers="echo 27.0", id="echo 501", df="echo a; echo a 1 1 ${FREE:-400000000} 1", sleep='echo >> "$HOME/slept"; [ $(wc -l < "$HOME/slept") -lt 40 ]',
        pgrep="exit 1", caffeinate="exit 0", arch='[ -e "$HOME/rosetta" ]', softwareupdate='touch "$HOME/rosetta"', open='echo "$1" >> "$HOME/opened"',
        ioreg="echo", osascript="echo 1 1512 982 2", python3='case "$*" in *--find-game) cat "$HOME/found" 2>/dev/null;; *) echo "RUN $*";; esac',
        curl='for a; do last=$a; [ "$before" = -o ] && file=$a; before=$a; done; echo "$last" >> "$HOME/urls"; '
             'case "$last" in *download) cp "$HOME/page" "$file";; *) printf "${BYTES:-MZ}" > "$file"; echo 12000000.5;; esac')
    TOOLS["xcode-select"] = 'case $1 in --install) touch "$HOME/asked";; *) [ -e "$HOME/tools" ] || { [ -e "$HOME/asked" ] && touch "$HOME/tools"; exit 1; };; esac'

    @classmethod
    def setUpClass(cls):
        # macOS looks at every new script for almost a second before its first run, so all tools are one script.
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.one = Path(tmp.name).resolve() / "tool"
        cls.one.write_text('#!/bin/sh\n. "${0%/*}/../tools/${0##*/}"\n')
        cls.one.chmod(0o700)
        path, line = HERE.parents[1] / "Play PoE 2.command", 'export PATH="/usr/bin:/bin:/usr/sbin:/sbin"'
        text = path.read_text()
        assert os.access(path, os.X_OK) and text.count(line) == 1
        cls.start = cls.one.with_name(path.name)
        cls.start.write_text(text.replace(line, 'export PATH="${HOME:A:h}/bin:/usr/bin:/bin:/usr/sbin:/sbin"'))
        cls.start.chmod(0o700)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home, self.bin, self.tools = (Path(tmp.name).resolve() / name for name in ("home", "bin", "tools"))
        for folder in (self.home, self.bin, self.tools):
            folder.mkdir()
        for name, text in self.TOOLS.items():
            self.tool(name, text)
        self.env = dict(HOME=str(self.home), GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
        (self.home / "page").write_text("nothing here")
        self.project = self.make(self.home / "project")
        self.inputs, self.lab = self.home / "DXMTInputs", self.home / ".poe2-dxmt-lab"

    def tool(self, name, text):
        (self.tools / name).write_text(text + "\n")
        if not (self.bin / name).is_symlink():
            (self.bin / name).symlink_to(self.one)

    def make(self, folder, mark=""):
        (folder / "labs/dxmt").mkdir(parents=True)
        (folder / "labs/dxmt/oneclick.py").write_text(mark)
        os.link(self.start, folder / self.start.name)
        return folder

    def play(self, keys="a", folder=None, good=True, **env):
        done = subprocess.run(["/bin/zsh", "-f", (folder or self.project) / "Play PoE 2.command", "--no-start"], input=keys, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, timeout=10, env=dict(self.env, HOME=str(self.home), **env))
        self.assertEqual(done.returncode == 0, good, done.stdout)
        if good:
            self.assertTrue(done.stdout.endswith("labs/dxmt/oneclick.py --no-start\n"), done.stdout)
        else:
            self.assertNotIn("RUN", done.stdout)
            self.assertIn("Stopped. ", done.stdout)
        return done.stdout

    def saved(self):
        self.lab.mkdir(exist_ok=True)
        (self.lab / (A + ".json")).touch()

    def test_a_new_mac_asks_everything_before_anybody_walks_away(self):
        out = self.play()
        order = ["Hi!", "have rules", "Press A if you agree", "installer of the game", "needs Rosetta", "Command Line Tools", "Click Install", "it is downloading, you can walk away", "4 hours to 8 hours", "RUN"]
        places = [out.index(words) for words in order]
        self.assertEqual(places, sorted(places))
        self.assertIn("only a guess", out)
        self.assertEqual((self.home / "opened").read_text().split(), ["https://www.pathofexile.com/legal/terms-of-use-and-privacy-policy"])
        self.assertEqual((self.inputs / "PathOfExile2Installer.exe").read_text(), "MZ")
        self.assertIn("terms-of-use", (self.lab / "terms-accepted").read_text())
        # Until something is saved, the next start goes on without asking the same again.
        out = self.play(keys="")
        self.assertIn("You can walk away now", out)
        for words in ("rules", "Rosetta", "Command Line", "Getting the installer"):
            self.assertNotIn(words, out)
        self.saved()
        self.assertEqual(self.play(keys="", FREE="1"), f"RUN -IB {self.project}/labs/dxmt/oneclick.py --no-start\n")

    def test_nothing_is_fetched_without_a_yes(self):
        for keys in ("n", " ", "", "\n"):
            self.assertIn("Nothing was installed", self.play(keys, good=False))
            self.assertFalse((self.home / "urls").exists() or (self.home / "asked").exists() or (self.home / "rosetta").exists() or (self.lab / "terms-accepted").exists())
        self.play("A")

    def typed(self, *answers):
        """The same in a real terminal. Each answer is typed when its question has appeared."""
        child, line = pty.fork()
        if not child:
            os.execve("/bin/zsh", ["zsh", "-f", str(self.project / "Play PoE 2.command")], dict(self.env, TERM="xterm"))
        out, seen, answers, end = b"", 0, list(answers), time.monotonic() + 10
        while time.monotonic() < end and select.select([line], [], [], 10)[0]:
            new = os.read(line, 4096)
            if not new:  # It ended.
                break
            out += new
            if answers and answers[0][0] in out[seen:]:
                seen = len(out)
                os.write(line, answers.pop(0)[1])
        else:
            os.kill(child, signal.SIGKILL)
        os.close(line)
        return os.waitpid(child, 0)[1] >> 8, out.decode().replace("\r", "")

    def test_one_key_is_enough_in_a_real_terminal(self):
        for key, code in ((b"n", 1), (b"a", 0)):
            status, out = self.typed((b"to stop: ", key))
            self.assertEqual((status, "RUN" in out), (code, not code), out)

    def test_keys_that_were_typed_too_early_answer_nothing(self):
        # Apple's own question reads a line. The Return after the first A must not be its answer.
        self.tool("softwareupdate", 'printf "Agree? "; read answer; [ "$answer" = A ] && touch "$HOME/rosetta"')
        status, out = self.typed((b"Hi!", b"\r"), (b"to stop: ", b"A\r"), (b"Agree? ", b"A\r"))
        self.assertEqual((status, "RUN" in out), (0, True), out)

    def test_an_installed_game_needs_no_terms_no_installer_and_less_space(self):
        (self.home / "tools").touch()
        self.assertIn("about 180 GB", self.play(good=False, FREE="50000000"))
        (self.home / "found").write_text("/some/game\n")
        self.assertNotIn("rules", self.play("", FREE="50000000"))
        self.assertFalse(self.inputs.joinpath("PathOfExile2Installer.exe").exists())
        self.assertIn("about 15 GB", self.play(good=False, FREE="10000000"))

    def test_without_apples_tools_only_a_complete_game_counts(self):
        # There is no Python yet, but the usual places are seen all the same.
        for place in ("Path of Exile 2", "Path of Exile 2 Windows", "Library/Application Support/PoE Wine/Prefix/drive_c/Games/Path of Exile 2", ".wine/drive_c/Games/Path of Exile 2",
                      "Library/Application Support/CrossOver/Bottles/My PoE/drive_c/Program Files (x86)/Grinding Gear Games/Path of Exile 2"):
            game = self.home / place
            game.mkdir(parents=True)
            for size, extra, found in ((100 * 10**9, None, True), (100 * 10**9 - 1, None, False), (156 * 10**9, "steam_api64.dll", False), (156 * 10**9, "no client", False)):
                with self.subTest(place, size=size, extra=extra), (game / "Content.ggpk").open("wb") as archive:
                    archive.truncate(size)
                    (game / "PathOfExile.exe").touch()
                    if extra == "no client":
                        (game / "PathOfExile.exe").unlink()
                    elif extra:
                        (game / extra).touch()
                    # With too little space for either way, the first message shows which way it was.
                    self.assertIn("about 15 GB" if found else "about 180 GB", self.play("", good=False, FREE="1"))
                    (game / "steam_api64.dll").unlink(missing_ok=True)
            shutil.rmtree(game)

    def test_the_setup_can_ask_for_the_installer_later(self):
        self.saved()
        (self.lab / "installer-wanted").touch()
        self.assertIn("rules", self.play())
        self.assertTrue((self.inputs / "PathOfExile2Installer.exe").exists())

    def test_the_wrong_mac(self):
        for name, text, words in (("sysctl", "echo 0", "Apple chip"), ("sysctl", "exit 1", "Apple chip"), ("uname", "echo x86_64", "Open using Rosetta"),
                                  ("sw_vers", "echo 15.7.1", "macOS 26"), ("id", "echo 0", "wrong account")):
            self.tool(name, text)
            self.assertIn(words, self.play(good=False))
            self.tool(name, self.TOOLS[name])
        other = self.home / "two words"
        other.mkdir()
        (self.home / "bin").symlink_to(self.bin)
        self.home = other
        self.assertIn("special letter", self.play(good=False))

    def test_rosetta_was_refused(self):
        self.tool("softwareupdate", "exit 1")
        self.assertIn("Rosetta is not installed yet", self.play(good=False))

    def test_the_link_comes_from_the_page_and_a_dead_one_needs_a_click(self):
        link = "https://web.poecdn.com/protected/downloads-poe2/PathOfExile2Installer.exe?key="
        (self.home / "page").write_text('x https://evil.example/PathOfExile2Installer.exe?key=1 "' + link.replace("/", "\\/") + 'New-Key_1" more')
        self.play()
        self.assertEqual((self.home / "urls").read_text().split(), ["https://pathofexile2.com/download", link + "New-Key_1"])
        (self.inputs / "PathOfExile2Installer.exe").unlink()
        (self.home / "Downloads").mkdir()
        self.tool("open", 'printf "MZ%01000000d" 7 > "$HOME/Downloads/PathOfExile2Installer (1).exe"; echo "$1" >> "$HOME/opened"')
        out = self.play(BYTES="<html>")
        self.assertIn("Click the button Windows", out)
        self.assertIn("about 4 hours", out)
        self.assertEqual((self.home / "opened").read_text().split()[-1], "https://pathofexile2.com/download")
        self.assertEqual((self.inputs / "PathOfExile2Installer.exe").stat().st_size, 1000002)
        self.assertEqual(len((self.home / "urls").read_text().split()), 5)

    def test_no_connection_is_not_a_changed_link(self):
        for code, words in ((6, "Check your internet connection"), (28, "Check your internet connection"), (22, None)):
            self.tool("curl", f"exit {code}")
            self.tool("open", "exit 0" if words else 'mkdir -p "$HOME/Downloads"; printf "MZ%01000000d" 7 > "$HOME/Downloads/PathOfExile2Installer.exe"')
            out = self.play(good=not words)
            self.assertIn(words or "one click from you", out)
            self.assertEqual("one click" in out, not words)

    def test_the_right_screen_in_the_wrong_state(self):
        inner = '+-o A\n    {\n "x" = {}\n      "DisplayHeight" = 1964\n      "DisplayWidth" = 3024\n    }\n'
        outer = '+-o B\n    {\n      "external" = Yes\n    }\n'
        self.tool("ioreg", f"cat <<'X'\n{inner}{outer}X")
        self.tool("osascript", 'echo x >> "$HOME/looks"; [ $(wc -l < "$HOME/looks") -gt 3 ] && echo 1 1512 982 2 || echo 2 1512 982 2')
        self.assertIn("unplug your other screens", self.play())
        self.tool("osascript", "echo 2 1920 1080 1")
        for text in (outer, inner.replace("3024", "3456"), inner.replace("    }", '      "external" = Yes\n    }')):
            self.tool("ioreg", f"cat <<'X'\n{text}{outer}X")
            self.assertNotIn("unplug", self.play())
        self.tool("ioreg", f"cat <<'X'\n{inner}X")
        for text in ("exit 1", "echo"):  # Nobody can unplug a screen that nobody sees.
            self.tool("osascript", text)
            self.assertNotIn("unplug", self.play())

    def test_the_mac_stays_awake_only_during_the_setup(self):
        self.tool("caffeinate", 'echo "$*" >> "$HOME/awake"')
        self.play()
        self.saved()
        self.play()
        self.assertRegex((self.home / "awake").read_text(), "^-i -w [0-9]+\n$")

    def test_the_app_opens_the_project_or_says_what_to_do(self):
        project = self.home / "it's here"
        self.tool("osascript", 'echo "Open the page"')
        text = oneclick.load(HERE / "shortcut.py").script(project)
        for name in ("open", "osascript"):
            self.assertIn("/usr/bin/" + name, text)
            text = text.replace("/usr/bin/" + name, shlex.quote(str(self.bin / name)))
        (self.home / "play").write_text(text)
        for place in (project, self.home / "poe2-wine-mac", self.home / "poe2-wine-mac-main", None):
            if place:
                self.make(place)
            subprocess.run(["/bin/zsh", "-f", self.home / "play"], env=dict(HOME=str(self.home)), check=True)
            opened = (self.home / "opened").read_text().splitlines()[-1]
            if place:
                shutil.rmtree(place)
            self.assertEqual(opened, str(place / "Play PoE 2.command") if place else "https://github.com/kramsey458/poe2-wine-mac")

    def fresh(self, mark=""):
        """What the pasted line unpacks. It must have left that place whenever the start file ends."""
        return self.make(self.home / "poe2-wine-mac-main", mark)

    def aside(self):
        return sorted((folder / "labs/dxmt/oneclick.py").read_text() for folder in self.lab.glob("old-project-*"))

    def test_a_fresh_copy_takes_its_place(self):
        place = self.home / "poe2-wine-mac"
        out = self.play(folder=self.fresh("one"))
        self.assertIn(f"RUN -IB {place}/labs", out)
        self.assertNotIn("update", out)
        self.assertIn("This is an update", self.play(folder=self.fresh("two")))
        self.assertEqual(((place / "labs/dxmt/oneclick.py").read_text(), self.aside()), ("two", ["one"]))
        self.assertFalse((self.home / "poe2-wine-mac-main").exists())

    def test_a_fresh_copy_never_replaces_anything_else(self):
        place = self.home / "poe2-wine-mac"
        for make in (lambda: place.mkdir(), lambda: place.write_text("x"), lambda: place.symlink_to(self.project), lambda: (place / ".git").mkdir(parents=True)):
            make()
            before = os.lstat(place)
            self.assertIn("already another folder", self.play(folder=self.fresh("new"), good=False))
            self.assertEqual((os.lstat(place), (self.home / "poe2-wine-mac-main").exists()), (before, False))
            shutil.rmtree(place) if place.is_dir() and not place.is_symlink() else place.unlink()
        self.make(place, "in use")
        self.tool("pgrep", "exit 0")
        self.assertIn("open in another window", self.play(folder=self.fresh("new"), good=False))
        self.assertEqual(((place / "labs/dxmt/oneclick.py").read_text(), self.aside()), ("in use", ["new"] * 5))
        # Somewhere else it is a copy that somebody unpacked. It stays there.
        (self.home / "Downloads").mkdir()
        elsewhere = self.make(self.home / "Downloads/poe2-wine-mac-main")
        self.play(folder=elsewhere, good=False)
        self.assertTrue(elsewhere.exists())

    def git(self, folder, *args):
        subprocess.run(["/usr/bin/git", "-C", folder, "-c", "user.name=T", "-c", "user.email=t@example.org", *args], env=self.env, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def test_a_git_copy_only_moves_forward_when_it_is_clean(self):
        """With the real Git and two invented repositories in the same temporary folder."""
        source, place = self.make(self.home / "source", "one"), self.home / "poe2-wine-mac"
        (source / ".gitignore").write_text("*\n!*.py\n!*.command\n!labs/\n!labs/dxmt/\n!.gitignore\n")
        def release(mark, *names):
            (source / "labs/dxmt/oneclick.py").write_text(mark)
            self.git(source, "add", "-f", ".gitignore", "Play PoE 2.command", "labs", *names)
            self.git(source, "commit", "-qm", mark)
        self.git(source, "init", "-qb", "main")
        release("one")
        self.git(self.home, "clone", "-q", source, place)
        (self.home / "tools").touch()
        script = place / "labs/dxmt/oneclick.py"

        release("two")
        self.assertIn(f"RUN -IB {place}/labs", self.play(folder=self.fresh()))
        self.assertEqual((script.read_text(), len(self.aside())), ("two", 1))

        release("three")
        script.write_text("mine")
        self.assertIn("left alone", self.play(folder=self.fresh(), good=False))
        self.assertEqual(script.read_text(), "mine")
        self.git(place, "checkout", "-q", ".")
        self.git(place, "checkout", "-qb", "other")
        self.assertIn("another branch", self.play(folder=self.fresh(), good=False))
        self.git(place, "checkout", "-q", "main")
        source.rename(self.home / "away")
        self.assertIn("Check your internet", self.play(folder=self.fresh(), good=False))
        (self.home / "away").rename(source)
        self.assertEqual(script.read_text(), "two")

        # The user has a file that Git does not mention, and the next version brings one with the same name.
        (place / "notes.txt").write_text("mine")
        (source / "notes.txt").write_text("theirs")
        release("four", "notes.txt")
        self.assertIn("left alone", self.play(folder=self.fresh(), good=False))
        self.assertEqual((script.read_text(), (place / "notes.txt").read_text()), ("two", "mine"))
        (place / "notes.txt").unlink()
        self.play(folder=self.fresh())
        self.assertEqual(script.read_text(), "four")
        self.assertFalse((self.home / "poe2-wine-mac-main").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
