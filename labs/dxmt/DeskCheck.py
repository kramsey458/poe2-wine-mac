#!/usr/bin/env python3
"""Offline tests using synthetic state. No Finder, Wine or child processes."""
import contextlib
import io
import os
from pathlib import Path
import stat
import sys
import tempfile
from types import SimpleNamespace as Args
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import desk

A, B = "a"*64, "b"*64


class Desk(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.tmp = Path(self.stack.enter_context(tempfile.TemporaryDirectory(dir=HERE)))
        self.folder = self.tmp/"private"
        self.path = self.folder/(A+".json")
        self.one = self.tmp/"test folder '$(no shell); --arg"
        self.two = self.tmp/"another test folder"
        self.one.mkdir()
        self.two.mkdir()
        self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.key = self.stack.enter_context(patch.object(desk, "key", return_value=A))
        self.play = desk.reviewed_play()
        self.stack.enter_context(patch.object(desk, "reviewed_play", return_value=self.play))
        self.display = self.stack.enter_context(patch.object(self.play, "display_ok"))
        self.game = self.tmp / "game"
        self.game.mkdir()
        (self.tmp / "engine").mkdir()
        (self.game / "Content.ggpk").write_bytes(b"example")
        # Minimal x64 PE fields consumed by the real offline client identifier.
        (self.game / "PathOfExile.exe").write_bytes(b"MZ" + bytes(58) + b"@\0\0\0PE\0\0\x64\x86")
        self.run = self.stack.enter_context(patch.object(desk.subprocess, "run"))
        self.pop = self.stack.enter_context(patch.object(desk.subprocess, "Popen"))
        self.child = self.pop.return_value.__enter__.return_value
        self.child.stdout = ["--bridge-sha256 invalid\n", "--source-sha256 "+B+"\n"]
        self.child.wait.return_value = 0

    def action(self, name, **kw):
        desk.perform(self.folder, Args(action=name, **kw))

    def use(self, folder, sha):
        self.action("use", profile=folder, source_sha256=sha)

    def build(self):
        self.action("build", grid_76=True, **{k:self.tmp/k for k in desk.FIELDS})

    def test_picture_filter_saved_after_check_and_scoped_to_build(self):
        self.use(self.one, A)
        path = desk.preference_file(self.folder, desk.entry(str(self.one), A), "filter")
        self.assertEqual(desk.selected_filter(path), "original")
        self.action("timing", mode="responsive")
        self.action("shaders", mode="reuse")
        with patch("builtins.input", side_effect=["F", "2"]):
            desk.perform(self.folder, desk.menu())
        self.assertEqual(self.run.call_args[0][0][3], "check")
        self.assertEqual(desk.selected_filter(path), "stable")
        self.action("start")
        self.assertEqual(self.run.call_args[0][0][-6:],
                         ["--timing", "responsive", "--shaders", "reuse", "--filter", "stable"])
        for folder, stamp in ((self.two, A), (self.one, B)):
            self.use(folder, stamp)
            self.action("start")
            self.assertNotIn("--filter", self.run.call_args[0][0])
        self.use(self.one, A)
        desk.save(path, "unknown")
        with self.assertRaises(ValueError):
            self.action("check")
        self.action("filter", mode="original")
        self.action("start")
        self.assertNotIn("--filter", self.run.call_args[0][0])

    def test_fight_settings_are_on_until_turned_off_for_a_profile(self):
        self.use(self.one, A)
        path = desk.preference_file(self.folder, desk.entry(str(self.one), A), "fights")
        self.assertEqual(desk.selected_fights(path), "on")
        self.action("start")
        self.assertNotIn("--fights", self.run.call_args[0][0])
        with patch("builtins.input", side_effect=["E", "2"]):
            desk.perform(self.folder, desk.menu())
        self.assertEqual((self.run.call_args[0][0][3], self.run.call_args[0][0][-2:]), ("check", ["--fights", "off"]))
        self.assertEqual(desk.selected_fights(path), "off")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.action("timing", mode="responsive")
        for name, last in (("start", []), ("check", []), ("capture", ["--passes"])):
            self.action(name, early_handoff=False)
            self.assertEqual([x for x in self.run.call_args[0][0][-5:] if x != "--passes"][-4:], ["--timing", "responsive", "--fights", "off"])
            self.assertEqual("--passes" in self.run.call_args[0][0], bool(last))
        for folder, stamp in ((self.two, A), (self.one, B)):
            self.use(folder, stamp)
            self.action("start")
            self.assertNotIn("--fights", self.run.call_args[0][0])
        self.use(self.one, A)
        with patch("builtins.input", side_effect=["e", ""]), self.assertRaises(SystemExit):
            desk.menu()
        with patch.object(desk, "call", side_effect=ValueError("bad build")), self.assertRaises(ValueError):
            self.action("fights", mode="on")
        self.assertEqual(desk.selected_fights(path), "off")
        desk.save(path, "unknown")
        self.run.reset_mock()
        with self.assertRaisesRegex(ValueError, "Choose E"):
            self.action("start")
        self.run.assert_not_called()
        with patch("builtins.input", side_effect=["E", "1"]):
            desk.perform(self.folder, desk.menu())
        self.action("start")
        self.assertNotIn("--fights", self.run.call_args[0][0])

    def test_fight_settings_from_the_command_line(self):
        for mode in desk.FIGHTS:
            with patch.object(sys, "argv", ["desk.py", "fights", mode]), patch.object(sys, "platform", "darwin"), \
                    patch.object(desk.os, "getuid", return_value=501), \
                    patch.object(desk.pwd, "getpwuid", return_value=Args(pw_dir=str(self.tmp))), \
                    patch.object(desk, "perform") as perform:
                desk.main()
            self.assertEqual((perform.call_args[0][1].action, perform.call_args[0][1].mode), ("fights", mode))

    def test_capture_starts_once_and_is_not_remembered(self):
        self.use(self.one, A)
        self.action("timing", mode="responsive")
        self.action("capture", early_handoff=False)
        args = self.run.call_args[0][0]
        self.assertEqual((args[3], args[-3:]), ("play", ["--timing", "responsive", "--passes"]))
        self.action("capture", early_handoff=True)
        self.assertEqual(self.run.call_args[0][0][-2:], ["--passes", "--early-handoff"])
        self.action("start")
        self.assertEqual(self.run.call_args[0][0][3], "play")
        for name in ("start", "check"):
            self.action(name)
            self.assertNotIn("--passes", self.run.call_args[0][0])
            self.assertNotIn("--early-handoff", self.run.call_args[0][0])

    def test_compare_reads_the_latest_recordings_of_this_profile(self):
        self.use(self.one, A)
        logs = self.one / "Logs"
        logs.mkdir()
        self.run.reset_mock()
        names = [logs / f"Passes-20261227-{n}.bin" for n in ("210000", "211000", "212000")]
        for path in (*names[:1], logs / "Game.log", logs / "Passes-notes.txt"):
            path.touch()
        with self.assertRaisesRegex(ValueError, "Found 1 of the 2"):
            self.action("compare", last=2)
        for path in names:
            path.touch()
        for last in (0, 1, 4):
            with self.assertRaises(ValueError):
                self.action("compare", last=last)
        self.run.assert_not_called()
        for last in (2, 3):
            self.action("compare", last=last)
            self.run.assert_called_with([sys.executable, "-IB", HERE / "passes.py", *names[-last:]], check=True)

    def test_shader_menu_and_rollback(self):
        self.use(self.one, A)
        first = desk.entry(str(self.one), A)
        path = desk.preference_file(self.folder, first, "shaders")
        self.assertEqual(desk.selected_shaders(path), "off")
        self.action("timing", mode="smooth")
        for key, mode in (("2", "reuse"), ("4", "parallel"), ("5", "reuse-parallel"), ("3", "verify")):
            with patch("builtins.input", side_effect=["H", key]):
                desk.perform(self.folder, desk.menu())
            self.assertEqual(desk.selected_shaders(path), mode)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(self.run.call_args[0][0][3], "check")
            self.action("start")
            self.assertEqual(self.run.call_args[0][0][-4:], ["--timing", "smooth", "--shaders", mode])
        for folder, sha in ((self.two, A), (self.one, B)):
            self.use(folder, sha)
            self.action("start")
            self.assertNotIn("--shaders", self.run.call_args[0][0])
        self.use(self.one, A)
        self.action("check")
        self.assertEqual(self.run.call_args[0][0][-2:], ["--shaders", "verify"])
        self.action("shaders", mode="off")
        self.action("start")
        self.assertEqual(self.run.call_args[0][0][-2:], ["--timing", "smooth"])
        self.assertNotIn("--shaders", self.run.call_args[0][0])

    def test_invalid_shader_preference_blocks_launch_until_reset(self):
        self.use(self.one, A)
        path = desk.preference_file(self.folder, desk.entry(str(self.one), A), "shaders")
        with patch("builtins.input", side_effect=["h", ""]), self.assertRaises(SystemExit):
            desk.menu()
        with self.assertRaises(ValueError):
            self.action("shaders", mode="unknown")
        with patch.object(desk, "call", side_effect=ValueError("bad build")), self.assertRaises(ValueError):
            self.action("shaders", mode="reuse")
        self.assertFalse(path.exists())
        desk.save(path, "unknown")
        self.run.reset_mock()
        with self.assertRaises(ValueError):
            self.action("start")
        self.run.assert_not_called()
        self.action("shaders", mode="off")
        self.assertEqual(desk.selected_shaders(path), "off")

    def test_timing_scoped_to_profile_and_build(self):
        self.use(self.one, A)
        first = desk.entry(str(self.one), A)
        mode = desk.timing_file(self.folder, first)
        self.assertEqual(desk.selected_timing(mode), "standard")
        for option in ("responsive", "smooth"):
            self.action("timing", mode=option)
            self.assertEqual(desk.selected_timing(mode), option)
            self.assertEqual(mode.stat().st_mode & 0o777, 0o600)
            self.assertEqual(self.run.call_args[0][0][3], "check")
            self.action("start")
            self.assertEqual(self.run.call_args[0][0][-2:], ["--timing", option])
        for folder, sha in ((self.two, A), (self.one, B)):
            self.use(folder, sha)
            self.action("start")
            self.assertNotIn("--timing", self.run.call_args[0][0])
        self.use(self.one, A)
        self.action("check")
        self.assertEqual(self.run.call_args[0][0][-2:], ["--timing", "smooth"])
        self.action("timing", mode="standard")
        self.action("start")
        self.assertNotIn("--timing", self.run.call_args[0][0])

    def test_timing_cancel_failure_and_recovery(self):
        self.use(self.one, A)
        mode = desk.timing_file(self.folder, desk.entry(str(self.one), A))
        with patch("builtins.input", side_effect=["T", "3"]):
            self.assertEqual(desk.menu().mode, "smooth")
        with patch("builtins.input", side_effect=["t", ""]), self.assertRaises(SystemExit):
            desk.menu()
        with self.assertRaises(ValueError):
            self.action("timing", mode="unsupported")
        with patch.object(desk, "call", side_effect=ValueError("invalid profile")), self.assertRaises(ValueError):
            self.action("timing", mode="smooth")
        self.assertFalse(mode.exists())
        desk.save(mode, "unknown")
        self.run.reset_mock()
        with self.assertRaises(ValueError):
            self.action("start")
        self.run.assert_not_called()
        self.action("timing", mode="standard")
        self.assertEqual(desk.selected_timing(mode), "standard")
        mode.unlink()
        mode.symlink_to(self.path)
        with self.assertRaises(OSError):
            self.action("start")
        self.action("timing", mode="responsive")
        self.assertFalse(mode.is_symlink())
        self.assertEqual(desk.read(self.path), [desk.entry(str(self.one), A)])

    def test_existing_profile(self):
        self.use(self.one, A)
        self.assertEqual(stat.S_IMODE(self.folder.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(desk.read(self.path), [dict(profile=str(self.one), sha256=A)])
        for op, cmd in [("check", "check"), ("start", "play")]:
            self.action(op)
            self.run.assert_called_with([sys.executable, "-IB", desk.GAME, cmd, "--profile",
                                         self.one, "--source-sha256", A], check=True)
        self.pop.assert_not_called()

    def test_previous(self):
        self.use(self.one,A)
        self.use(self.two,B)
        self.use(self.two,B)
        self.action("previous")
        self.assertEqual([x["profile"] for x in desk.read(self.path)], [str(self.one), str(self.two)])
        self.action("previous")
        self.assertEqual(desk.read(self.path)[0]["profile"], str(self.two))

    def test_upgrade_and_checkout(self):
        self.use(self.one,A)
        self.key.return_value=B
        with self.assertRaises(ValueError):
            self.action("start")
        self.use(self.two,B)
        self.key.return_value=A
        self.action("start")
        self.assertEqual(self.run.call_args.args[0][5], self.one)
        self.key.side_effect = [A,B]
        with self.assertRaises(ValueError):
            self.use(self.two,B)
        self.assertEqual(desk.read(self.path)[0]["profile"], str(self.one))

    def test_failed_checks_and_commit(self):
        self.use(self.one,A)
        before=self.path.read_bytes()
        self.run.side_effect=OSError("interrupted check")
        with self.assertRaises(OSError):
            self.use(self.two,B)
        self.run.side_effect=None
        with patch.object(desk.os,"replace",side_effect=OSError("interrupted save")):
            with self.assertRaises(OSError):
                self.use(self.two,B)
        self.assertEqual(before,self.path.read_bytes())
        self.assertEqual(len(list(self.folder.iterdir())),2)

    def test_client_menu_needs_no_build_inputs(self):
        with patch.object(desk, "pick", return_value=self.game), \
                patch("builtins.input", side_effect=["g", "76"]):
            args = desk.menu()
        self.assertEqual(args.action, "check-client")
        desk.check_client(self.tmp, args)
        self.display.assert_called_once_with()
        self.run.assert_not_called()
        self.pop.assert_not_called()
        self.assertFalse(self.folder.exists())

    def test_client_check_leaves_profiles_untouched(self):
        argv = [str(desk.HERE / "desk.py"), "check-client", "--game", str(self.game)]
        with patch.object(sys, "argv", argv), patch.object(sys, "platform", "darwin"), \
                patch.object(desk.os, "getuid", return_value=501), \
                patch.object(desk.pwd, "getpwuid", return_value=Args(pw_dir=str(self.tmp))):
            desk.main()
        self.assertFalse((self.tmp / ".poe2-dxmt-lab").exists())
        self.display.assert_not_called()
        self.run.assert_not_called()
        self.pop.assert_not_called()
        self.key.assert_not_called()

    def test_invalid_display_before_build(self):
        self.display.side_effect = ValueError("unsupported display")
        with self.assertRaisesRegex(ValueError, "unsupported display"):
            self.build()
        self.pop.assert_not_called()
        self.run.assert_not_called()
        self.assertFalse(list(self.folder.glob("trial-*")))

    def test_bad_client_before_build(self):
        self.use(self.one, A)
        before = self.path.read_bytes()
        (self.game / "steam_api64.dll").touch()
        with self.assertRaisesRegex(ValueError, "standalone"):
            self.action("build", grid_76=False, **{k:self.tmp/k for k in desk.FIELDS})
        (self.game / "steam_api64.dll").unlink()
        (self.game / "Content.ggpk").unlink()
        with self.assertRaisesRegex(ValueError, "Content.ggpk"):
            self.build()
        self.assertEqual(before, self.path.read_bytes())
        self.display.assert_called_once_with()
        self.pop.assert_not_called()
        self.assertFalse(list(self.folder.glob("trial-*")))

    def test_wrong_volume_before_build(self):
        with patch.object(self.play.probe, "local") as local:
            local.return_value.stat.return_value.st_dev = -1
            with self.assertRaisesRegex(ValueError, "same APFS"):
                self.build()
        self.pop.assert_not_called()
        self.assertFalse(list(self.folder.glob("trial-*")))

    def test_fresh_build(self):
        self.use(self.one,A)
        def command(argv,check):
            if argv[3]=="prepare":
                self.assertIn("--grid-76",argv)
                self.assertEqual(argv[argv.index("--source-sha256")+1],B)
                argv[argv.index("--profile")+1].mkdir()
        self.run.side_effect=command
        self.build()
        self.assertEqual(self.pop.call_args.args[0][:4],[sys.executable,"-IB",desk.PLAY,"build"])
        self.assertEqual([e.args[0][3] for e in self.run.call_args_list],["check","prepare","check"])
        new,old=desk.read(self.path)
        self.assertEqual(new["sha256"],B)
        self.assertEqual(old["sha256"],A)
        self.assertTrue(Path(new["profile"]).is_dir())
        self.assertNotIn('"game"',self.path.read_text())

    def cut(self, what="prepare"):
        """A build whose import was cut off."""
        def command(argv, check):
            if argv[3] == "prepare":
                argv[argv.index("--profile") + 1].mkdir()
            if argv[3] == what:
                raise KeyboardInterrupt
        self.run.side_effect = command
        with self.assertRaises(KeyboardInterrupt):
            self.build()
        self.run.side_effect = lambda argv, check: argv[3] == "prepare" and argv[argv.index("--profile") + 1].mkdir()
        item, = desk.read(self.folder / desk.UNFINISHED)
        (Path(item["profile"]).parent / "driver-build").mkdir(exist_ok=True)
        self.pop.reset_mock()
        self.run.reset_mock()
        return Path(item["profile"])

    def test_a_cut_import_continues_with_the_tested_driver(self):
        self.use(self.one, A)
        before = self.path.read_bytes()
        for what in ("prepare", "check"):
            profile = self.cut(what)
            self.assertEqual(self.path.read_bytes(), before)
            (profile / "half").mkdir(parents=True, exist_ok=True)
            data = dict(sha256="same", wine="wine")
            with patch.object(self.play, "verify_stamp", return_value=data) as stamp, patch.object(self.play, "digests", return_value="same"), \
                    patch.object(self.play, "clean_engine", return_value="wine"):
                self.build()
            stamp.assert_called_once_with(profile.parent / "driver-build" / self.play.STAMP, B)
            self.pop.assert_not_called()
            self.assertEqual([e.args[0][3] for e in self.run.call_args_list], ["prepare", "check"])
            self.assertEqual(desk.read(self.path)[0], desk.entry(str(profile), B))
            self.assertEqual(list(profile.iterdir()), [])
            self.assertFalse((self.folder / desk.UNFINISHED).exists() or list(self.folder.glob("refresh-*")))
            self.path.write_bytes(before)

    def test_an_unfinished_build_of_another_version_is_made_again(self):
        profile = self.cut()
        self.build()  # The real check finds no driver there.
        self.assertFalse(profile.parent.exists())
        self.pop.assert_called_once()
        self.assertFalse((self.folder / desk.UNFINISHED).exists())

    def test_a_saved_profile_is_never_taken_for_an_unfinished_one(self):
        for name in (self.path.name, B + ".json", desk.CURRENT):
            profile = self.cut()
            (profile / "sign-in").touch()
            desk.save(self.folder / name, desk.read(self.folder / desk.UNFINISHED))
            self.build()
            self.assertTrue((profile / "sign-in").exists())
            self.pop.assert_called_once()
        desk.save(self.folder / desk.UNFINISHED, [desk.entry(str(self.one), A)])
        with self.assertRaisesRegex(ValueError, "Unexpected"):
            self.build()
        self.assertTrue(self.one.is_dir())

    def test_choosing_a_profile_forgets_the_unfinished_one(self):
        for played in (True, False):
            profile = self.cut()
            self.use(profile if played else self.one, B)
            self.assertFalse((self.folder / desk.UNFINISHED).exists())
            for other in (self.one, self.two):
                self.use(other, A)
            self.build()
            self.assertTrue(profile.is_dir())

    def test_a_cut_while_removing_a_half_import_is_no_dead_end(self):
        profile = self.cut()
        (profile / "half").touch()
        data = dict(sha256="same", wine="wine")
        ready = (patch.object(self.play, "verify_stamp", return_value=data), patch.object(self.play, "digests", return_value="same"),
                 patch.object(self.play, "clean_engine", return_value="wine"))
        for tool, name in ((desk.os, "rename"), (desk.shutil, "rmtree")) * 2:
            profile.mkdir(exist_ok=True)
            with ready[0], ready[1], ready[2], patch.object(tool, name, side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                self.build()
            self.assertTrue((self.folder / desk.UNFINISHED).exists())
        with ready[0], ready[1], ready[2]:
            self.build()
        self.pop.assert_not_called()
        self.assertEqual(desk.read(self.path)[0]["profile"], str(profile))
        self.assertFalse(list(self.folder.glob("refresh-*")))

    def test_sweep_removes_only_leftovers(self):
        self.folder.mkdir(mode=0o700)
        for name in ("refresh-1/driver-build", "trial-1/driver-build", "trial-2/session", "logs", "launchers/refresh-3"):
            (self.folder / name).mkdir(parents=True)
        (self.folder / "refresh-link").symlink_to(self.one)
        desk.sweep(self.folder)
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), ["launchers", "logs", "refresh-link", "trial-2"])
        self.assertTrue(self.one.is_dir())
        self.run.assert_not_called()

    def test_discard_ends_only_its_own_wine(self):
        work = self.tmp / "work"
        for name in ("session/Wine/bin", "session/Prefix"):
            (work / name).mkdir(parents=True)
        (work / "session/Wine/bin/wineserver").touch()
        desk.discard(work)
        argv, options = self.run.call_args
        self.assertEqual((argv[0], options["env"]["WINEPREFIX"]), ([work / "session/Wine/bin/wineserver", "-k"], str(work / "session/Prefix")))
        self.assertFalse(work.exists())

    def test_bad_build(self):
        self.use(self.one,A)
        before=self.path.read_bytes()
        digest="--source-sha256 "+B+"\n"
        for status, markers in [(1,[digest]),(0,[digest,digest]),(0,["not a report\n"])]:
            self.child.wait.return_value=status
            self.child.stdout=markers
            with self.assertRaises(ValueError):
                self.build()
            self.assertEqual(before,self.path.read_bytes())
        self.child.stdout=[digest]
        self.run.side_effect=OSError("failed prepare")
        with self.assertRaises(OSError):
            self.build()
        self.assertEqual(before,self.path.read_bytes())

    def test_reject_untrusted_state(self):
        self.use(self.one,A)
        self.run.reset_mock()
        for bad in (b"{}",b"X"*20000,desk.encode([dict(profile=str(self.one),sha256=A,command="x")]),
                    desk.encode([dict(profile="../foo",sha256=B)]),
                    desk.encode([dict(profile=str(self.one),sha256="invalid")])):
            self.path.write_bytes(bad)
            with self.assertRaises(ValueError):
                self.action("start")
        self.path.chmod(0o644)
        with self.assertRaises(ValueError):
            self.action("start")
        self.path.chmod(0o600)
        os.link(self.path,self.folder/"extra")
        with self.assertRaises(ValueError):
            self.action("start")
        self.path.unlink()
        self.path.symlink_to(self.folder/"extra")
        with self.assertRaises(OSError):
            self.action("start")
        self.run.assert_not_called()

    def test_lock_and_symlinks(self):
        self.use(self.one,A)
        with desk.locked(self.folder):
            with self.assertRaises(ValueError):
                self.action("start")
        self.one.rmdir()
        self.one.symlink_to(self.two)
        with self.assertRaises(ValueError):
            self.action("start")

    def test_prepared_inputs(self):
        with patch.object(desk, "pick", side_effect=[self.one, self.two]) as pick, \
                patch("builtins.input", side_effect=["B", "76", "y"]):
            args = desk.menu()
        self.run.assert_called_once_with([sys.executable, "-IB", desk.HERE / "check_inputs.py",
                                          self.one, "--ready"], check=True)
        self.assertEqual(pick.call_count, 2)
        self.assertEqual(args.engine, self.one / "grid-wine/engine")
        self.assertEqual(args.upstream, self.one / "dxmt-upstream")
        self.assertEqual(args.llvm, self.one / "llvm-local/prefix")
        self.assertEqual(args.dxc, self.one / "dxc_2026_11_26.zip")
        self.assertEqual(args.game, self.two)
        self.assertTrue(args.grid_76)
        self.assertFalse(self.path.exists())
        self.pop.assert_not_called()

    def test_preflight_failure_stops_before_game_picker(self):
        self.run.side_effect = OSError("missing input")
        with patch.object(desk, "pick", return_value=self.one) as pick, patch("builtins.input", return_value="B"):
            with self.assertRaises(OSError):
                desk.menu()
        self.assertEqual(pick.call_count, 1)
        self.assertFalse(self.path.exists())
        self.pop.assert_not_called()

    def test_preflight_only_skips_game_and_storage(self):
        with patch.object(desk, "pick", return_value=self.one) as pick, \
                patch("builtins.input", return_value="I"), self.assertRaises(SystemExit) as stop:
            desk.menu()
        self.assertEqual(stop.exception.code, 0)
        self.assertEqual(pick.call_count, 1)
        self.run.assert_called_once_with([sys.executable, "-IB", desk.HERE / "check_inputs.py",
                                          self.one, "--ready"], check=True)
        self.key.assert_not_called()
        self.pop.assert_not_called()
        self.assertFalse(self.folder.exists())

    def test_failed_preflight_cancels_before_game(self):
        self.run.side_effect = desk.subprocess.CalledProcessError(1, "preflight")
        with patch.object(desk, "pick", return_value=self.one) as pick, \
                patch("builtins.input", side_effect=["B", ""]), self.assertRaises(SystemExit) as stop:
            desk.menu()
        self.assertEqual(stop.exception.code, 1)
        self.assertEqual(pick.call_count, 1)
        self.key.assert_not_called()
        self.pop.assert_not_called()

    def test_retry_rechecks_new_folder_then_selects_game(self):
        failed = desk.subprocess.CalledProcessError(1, "preflight")
        self.run.side_effect = [failed, None]
        with patch.object(desk, "pick", side_effect=[self.one, self.two, self.tmp]), \
                patch("builtins.input", side_effect=["b", "r", "", "y"]):
            args = desk.menu()
        self.assertEqual([c.args[0][-2] for c in self.run.call_args_list], [self.one, self.two])
        self.assertEqual(args.engine, self.two / "grid-wine/engine")
        self.assertEqual(args.game, self.tmp)
        self.assertFalse(args.grid_76)
        self.pop.assert_not_called()

    def test_cli_bundle_checks_before_build(self):
        argv = [str(desk.HERE / "desk.py"), "bundle", "--inputs", str(self.one),
                "--game", str(self.two), "--grid-76"]
        with patch.object(sys, "argv", argv), patch.object(sys, "platform", "darwin"), \
                patch.object(desk.os, "getuid", return_value=501), \
                patch.object(desk.pwd, "getpwuid", return_value=Args(pw_dir=str(self.tmp))) as who, \
                patch.object(desk, "perform") as perform:
            self.run.side_effect = desk.subprocess.CalledProcessError(1, "preflight")
            with self.assertRaises(SystemExit) as stop:
                desk.main()
            self.assertEqual(stop.exception.code, 1)
            who.assert_not_called()
            perform.assert_not_called()
            self.run.side_effect = None
            desk.main()
            args = perform.call_args.args[1]
            self.assertEqual(args.action, "build")
            self.assertEqual(args.engine, self.one / "grid-wine/engine")
            self.assertEqual(args.game, self.two)
            self.assertTrue(args.grid_76)
            self.assertEqual(self.run.call_count, 2)

    def test_pick_and_cancel(self):
        with patch.object(desk.subprocess,"check_output",return_value=str(self.one)+"/\n") as pick:
            self.assertEqual(desk.pick("Folder"),self.one)
            self.assertEqual(pick.call_args.args[0][:3],["/usr/bin/osascript","-e",desk.PICK])
        with patch.object(desk.subprocess,"check_output",return_value="\n"):
            with self.assertRaises(SystemExit):
                desk.pick("Folder")
        with patch("builtins.input",return_value=""):
            with self.assertRaises(SystemExit):
                desk.menu()
        self.run.assert_not_called()
        self.pop.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
