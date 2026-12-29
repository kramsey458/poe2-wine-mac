#!/usr/bin/env python3
"""Offline tests of "Play PoE 2.command". Invented home folders and tools. No download, build, Wine, window or game."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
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

    def make_game(self, name, when=1000):
        path = self.home / name
        path.mkdir(parents=True)
        (path / "PathOfExile.exe").write_bytes(EXE)
        (path / "Content.ggpk").write_bytes(b"data")
        os.utime(path / "Content.ggpk", (when, when))
        return path

    def setup(self):
        s = oneclick.Setup(self.home)
        s.begin = lambda name, *cmd: (name, self.command(name, [str(c) for c in cmd]))
        s.wait = lambda *jobs: [name for name, job in jobs if job.returncode]
        s.check_mac = lambda: s.step("Checking this Mac")
        s.have_tools = lambda: good(s.inputs / "tools/ninja")
        s.check_source = lambda path: good(path / "source")
        s.check_wine = lambda: good(s.inputs / "grid-wine/engine")
        s.checks = SimpleNamespace(DXC_FILE="dxc.zip", archive=lambda play, path, sha: good(path),
                                   llvm_files=lambda play, prefix, parts: good(prefix / "lib"))
        s.running = lambda: self.open
        s.panel = lambda: self.panel
        s.desk.key = lambda: self.recipe
        s.desk.controller = lambda: SimpleNamespace(PREDECESSORS=(A, B))
        s.play.display_ok = lambda: s.play.require(self.grid, "Another screen.")
        self.s = s
        return s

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
        what = next(w for key, w in (("venv", "venv"), ("pip", "pip"), ("oneclick.fetch", "files"), (" clone ", "clone"), (" checkout ", "checkout"),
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
        for what, words in (("pip", "internet"), ("files", "internet"), ("submodule", "internet"), ("wine", "Wine could not"),
                            ("llvm", "translator could not"), ("bundle", "could not be finished")):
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
        with patch.object(shutil, "disk_usage", return_value=SimpleNamespace(free=5 << 30)), self.assertRaisesRegex(Stop, "5 GB free.*12 GB"):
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
        (self.home / "Games/Path of Exile 2/Content.ggpk").write_bytes(b"")
        self.setup()
        self.assertIsNone(self.s.find_game())

    def test_no_game_asks_for_the_folder_after_everything_else_is_ready(self):
        shutil.rmtree(self.game)
        other = self.make_game("Documents/My copy")
        self.setup()
        with patch.object(oneclick.Setup, "choose_game", autospec=True) as choose:
            choose.side_effect = lambda s: self.assertIn("llvm", self.calls) or other
            self.go()
        self.assertIn("not on this Mac yet", self.out.getvalue())
        s = self.setup()
        s.desk.pick = lambda label: other
        self.assertEqual(s.choose_game(), other)
        (other / "steam_api64.dll").touch()
        with self.assertRaisesRegex(Stop, "not an installed Windows version"):
            s.choose_game()
        for error in (SystemExit("Cancelled."), subprocess.CalledProcessError(1, "osascript")):
            def pick(label, error=error):
                raise error
            s.desk.pick = pick
            with self.assertRaisesRegex(Stop, "No game folder"):
                s.choose_game()

    def test_other_screens_get_retina(self):
        self.grid = False
        self.go()
        self.assertIn("only work on a single", self.out.getvalue())

    def test_the_right_screen_in_the_wrong_state_is_waited_for(self):
        self.grid, self.panel, waits = False, True, []
        def sleep(seconds):
            waits.append(seconds)
            self.grid = len(waits) == 3
        with patch.object(oneclick.time, "sleep", sleep):
            self.go()  # The fake builder checks that it is asked for grid 76.
        text = self.out.getvalue()
        self.assertEqual((waits, text.count("Unplug other screens")), ([3] * 3, 2))
        self.assertLess(text.index("Before step 6"), text.index("Step 1"))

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

    def test_start(self):
        self.install()
        s = self.setup()
        item = s.desk.read(s.folder / (A + ".json"))[0]
        s.playing = False
        with patch.object(subprocess, "run") as run:
            s.start(oneclick.REPO, item)
            run.assert_not_called()
            s.playing = True
            run.return_value.returncode = 0
            s.start(oneclick.REPO, item)
            self.assertEqual(run.call_args[0][0], [oneclick.PYTHON, "-IB", HERE / "desk.py", "start"])
            run.return_value.returncode = 1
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


class Mac(Case):
    def check(self, version="27.0", rosetta=(True,), host=True, machine="arm64", uid=501):
        s = oneclick.Setup(self.home)
        answers = iter(rosetta)
        s.rosetta = lambda: next(answers)
        def check_host():
            s.play.require(host, "old")
        with patch.object(subprocess, "check_output", return_value=version), patch.object(s.play.wine, "check_host", check_host), \
                patch.object(oneclick.os, "uname", return_value=SimpleNamespace(machine=machine)), \
                patch.object(oneclick.os, "getuid", return_value=uid), patch.object(subprocess, "run") as run:
            s.check_mac()
        return run

    def test_supported_and_unsupported(self):
        self.check().assert_not_called()
        for words, options in (("Apple chip", dict(machine="x86_64")), ("root", dict(uid=0)), ("macOS 26", dict(version="15.7")),
                               ("Command Line Tools", dict(host=False)), ("Rosetta is not", dict(rosetta=(False, False)))):
            with self.assertRaisesRegex(Stop, words):
                self.check(**options)

    def test_rosetta_is_apples_own_installer_without_an_accepted_licence(self):
        self.check(rosetta=(False, True)).assert_called_once_with(["/usr/sbin/softwareupdate", "--install-rosetta"])

    def test_home_folder_name(self):
        self.home = self.home.parent / "two words"
        self.home.mkdir()
        with self.assertRaisesRegex(Stop, "special character"):
            self.check()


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

    def test_the_double_clicked_file(self):
        path = HERE.parents[1] / "Play PoE 2.command"
        self.assertTrue(os.access(path, os.X_OK))
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            # Fake tools: Apple's tools arrive after the third question.
            for name, text in (("xcode-select", f'echo "$*" >> {tmp}/log; [ $(grep -c -- -p {tmp}/log) -ge 3 ]'), ("python3", f'echo "$*" > {tmp}/python'),
                               ("sleep", "true")):
                (tmp / name).write_text("#!/bin/sh\n" + text + "\n")
                (tmp / name).chmod(0o700)
            text = path.read_text()
            for old, name in (("/usr/bin/xcode-select", "xcode-select"), ("/usr/bin/python3", "python3"), ("/bin/sleep", "sleep")):
                self.assertIn(old, text)
                text = text.replace(old, str(tmp / name))
            copy = tmp / "Play it.command"
            copy.write_text(text)
            copy.chmod(0o700)
            out = subprocess.run([copy], check=True, stdout=subprocess.PIPE, text=True).stdout
            self.assertIn("Click Install", out)
            self.assertEqual((tmp / "log").read_text().split("\n")[:4], ["-p", "--install", "-p", "-p"])
            self.assertEqual((tmp / "python").read_text().strip(), f"-IB {tmp.resolve()}/labs/dxmt/oneclick.py")


if __name__ == "__main__":
    unittest.main(verbosity=2)
