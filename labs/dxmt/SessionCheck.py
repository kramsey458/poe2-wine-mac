#!/usr/bin/env python3
"""Checks session.py on invented homes. It never looks at a real profile, starts Wine or opens a window."""
import contextlib
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import plistlib
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import play  # noqa: E402
import session  # noqa: E402

play.bind(session.HERE.parents[1])
SECRET = "PRIVATE-SIGN-IN"
RECEIPT = dict(wow64=False, tree=play.receipt.LAB_GRID_TREES[0])
# Stands in for Wine: setup installs the engine's modules, everything else succeeds.
WINE = """#!/bin/sh
echo "$@" >> "$WINEPREFIX/../Logs/calls"
if [ "$1" = wineboot.exe ]; then
  [ -e "$WINEPREFIX/../../fail-boot" ] && exit 3
  mkdir -p "$WINEPREFIX/drive_c/windows/system32" && echo registry > "$WINEPREFIX/system.reg"
  cp "$(dirname "$0")"/../lib/wine/x86_64-windows/*.dll "$WINEPREFIX/drive_c/windows/system32/"
fi
"""
SERVER = '#!/bin/sh\necho "server $@" >> "$WINEPREFIX/../Logs/calls"\n'


# The shape of a real file. Every line that must stay behind says so.
CONFIG = f"""[LOGIN]
user={SECRET}
[DISPLAY]
renderer_type=DirectX12
shadow_type=High
adapter_name={SECRET}
resolution_width=2432
resolution_height=800
odd={SECRET} two words
[SOUND]
master_volume2=80
channel_count={SECRET}
[UI]
chat_name={SECRET}
use_wasd_to_move=true
[ACTION_KEYS]
use_bound_skill1=1
use_bound_skill9=81 2
account_name=12345
chat={SECRET}
[WASD_ACTION_KEYS]
move_up=87
[OTHER]
name={SECRET}
use_bound_skill1=99
"""


def pe(text):
    return b"MZ" + bytes(58) + (64).to_bytes(4, "little") + b"PE\0\0" + b"\x64\x86" + bytes(20) + text


def snapshot(top):
    """Everything a write could change below a folder."""
    out = {}
    for at, folders, files in os.walk(top):
        for path in [at, *(os.path.join(at, f) for f in files + [d for d in folders if os.path.islink(os.path.join(at, d))])]:
            i = os.lstat(path)
            data = Path(path).read_bytes() if stat.S_ISREG(i.st_mode) else os.readlink(path) if stat.S_ISLNK(i.st_mode) else b""
            out[path] = (i.st_mode, i.st_ino, i.st_nlink, i.st_size, i.st_mtime_ns, i.st_ctime_ns, data)
    return out


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="session-check-")
        self.addCleanup(folder.cleanup)
        self.top = Path(folder.name).resolve()
        self.home, self.build, self.cache = self.top / "home", self.top / "build", self.top / "C"
        self.home.mkdir()
        self.cache.mkdir()
        self.p = session.places(self.home)
        self.running, self.tools, self.writes = [], [], ["Passes-{run}.bin"]
        self.make_build()
        self.make_home()
        self.source = self.home / "Library"
        for target, name, new in (
                (session, "processes", lambda: list(self.running)), (session, "tool", self.tool),
                (session, "user_cache", lambda: self.cache), (play, "bind", lambda root: None),
                (play, "display_ok", lambda: None), (play.receipt, "verify_build", self.verify),
                (session.time, "strftime", self.stamp)):
            patch = mock.patch.object(target, name, new)
            patch.start()
            self.addCleanup(patch.stop)
        self.clock = 0

    def stamp(self, form):
        self.clock += 1
        return f"-20270101-{self.clock:06d}"

    def make_build(self, names=None):
        shutil.rmtree(self.build, ignore_errors=True)
        known = names if names is not None else [k for k in {**session.LAUNCHER, **session.RECORDER} if k.startswith("DXMT_")]
        half = len(known) // 2
        files = {}
        for i, name in enumerate(session.MODULES):
            path = self.build / name
            path.parent.mkdir(parents=True, exist_ok=True)
            code, words = ("utf-16-le", known[:half]) if i == 1 else ("ascii", known[half:]) if i == 4 else ("ascii", [])
            data = name.encode() + b"\0\0" + b"".join((w + "\0").encode(code) for w in words)
            path.write_bytes(data if name.endswith(".so") else pe(data))
            files[name] = hashlib.sha256(path.read_bytes()).hexdigest()
        (self.build / "trial.json").write_text(json.dumps(dict(files=files)))

    def make_home(self):
        p = self.p
        def put(path, data, mode=0o600):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data if isinstance(data, bytes) else data.encode())
            path.chmod(mode)
        put(p.app / "Contents/Info.plist", plistlib.dumps(session.APP_INFO))
        for name in ("session.lock", "prepared"):
            put(p.source / name, "")
        put(p.engine / "bin/wine", WINE, 0o755)
        put(p.engine / "bin/wineserver", SERVER, 0o755)
        put(p.engine / "poe-wine.json", "receipt")
        put(p.engine / play.receipt.GAME_APP / "Contents/Info.plist", "game app")
        for name in session.MODULES.values():
            put(p.engine / name, "installed " + name)
        (p.engine / "lib/wine/alias").symlink_to("x86_64-unix")
        for name in ("PathOfExile.exe", "Client.exe"):
            put(p.game / name, pe(name.encode()))
        put(p.game / "Content.ggpk", bytes(range(256)) * 64)
        put(p.game / "Streamline/sl.dlss.dll", "sl")
        put(p.game / "logs/Client.txt", SECRET)
        for name in session.CACHES:
            put(p.local / name / "a/data.mdb", "cache " + name)
        put(p.local / session.CACHE_VERSION, "1.2.3")
        put(p.local / "ShopData/shop", SECRET)
        put(p.config, CONFIG)
        put(p.config.parent / "poe2_production_login.credentials", SECRET)
        for name in ("user.reg", "system.reg"):
            put(p.source / "Prefix" / name, SECRET)

    def verify(self, engine, lab_grid=False):
        session.require(lab_grid and (engine / "poe-wine.json").read_text() == "receipt", "This Wine build does not match.")
        return RECEIPT

    def tool(self, *args, env=None):
        self.tools.append([str(a) for a in args])
        if "/usr/bin/open" in args:
            args = self.tools[-1]
            self.env = dict(args[i + 1].split("=", 1) for i, a in enumerate(args) if a == "--env")
            run = Path(self.env["DXMT_LAB_PASSES"]).name[7:-4]
            for name in self.writes:
                (self.p.logs / name.format(run=run)).write_text("recording")

    def run_tool(self, *args, code=None):
        """Output of one command. The source must be the same afterwards, whatever happened."""
        before, out = snapshot(self.source), io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                session.main([str(a) for a in args], self.home)
        finally:
            self.assertEqual(snapshot(self.source), before)
            self.assertNotIn(SECRET, out.getvalue())
        return out.getvalue()

    def prepare(self, *extra):
        return self.run_tool("prepare", "--build", self.build, *extra)

    def refused(self, message, *args):
        with self.assertRaisesRegex((ValueError, OSError, subprocess.SubprocessError), message) as caught:
            self.run_tool(*args)
        self.assertNotIn(SECRET, str(caught.exception))

    def prepare_refused(self, message):
        self.refused(message, "prepare", "--build", self.build)

    def calls(self):
        return (self.p.logs / "calls").read_text().splitlines()


class Prepare(Case):
    def test_everything_is_a_clone_and_nothing_private_comes_along(self):
        out = self.prepare()
        p = self.p
        self.assertEqual(session.read_marker(p)["state"], "ready")
        self.assertEqual(sorted(os.listdir(p.root)), [session.MARKER, "Home", "Logs", "Prefix", "Wine"])
        self.assertEqual(stat.S_IMODE(os.lstat(p.root).st_mode), 0o700)
        for name in ("PathOfExile.exe", "Content.ggpk", "Streamline/sl.dlss.dll"):
            self.assertEqual((p.client / name).read_bytes(), (p.game / name).read_bytes())
            self.assertFalse((p.client / name).samefile(p.game / name))
        self.assertEqual(sorted(os.listdir(p.new_local)), sorted([*session.CACHES, session.CACHE_VERSION]))
        self.assertEqual(os.readlink(p.wine / "lib/wine/alias"), "x86_64-unix")
        for built, name in session.MODULES.items():
            self.assertEqual((p.wine / name).read_bytes(), (self.build / built).read_bytes())
        for path, _ in session.listing(p.root, links=True):
            if (p.root / path).is_file():
                self.assertNotIn(SECRET.encode(), (p.root / path).read_bytes(), path)
        self.assertEqual(p.new_config.read_text("utf-8-sig").split(), [
            "[DISPLAY]", "renderer_type=DirectX12", "shadow_type=High", "resolution_width=2432", "resolution_height=1368",
            "fullscreen=false", "maximize_window=false", "borderless_windowed_fullscreen=false", "[ACTION_KEYS]", "use_bound_skill1=1",
            "use_bound_skill9=81", "2", "[WASD_ACTION_KEYS]", "move_up=87", "[SOUND]", "master_volume2=80", "[UI]",
            "use_wasd_to_move=true", "[LOGIN]", "seen_intro=true", "[GENERAL]", "engine_multithreading_mode=enabled"])
        self.assertIn(["/usr/bin/tmutil", "addexclusion", str(p.root)], self.tools)
        self.assertEqual(self.calls()[0], "wineboot.exe -i")
        self.assertIn("RetinaMode", self.calls()[1])
        for text in ("ACTION_KEYS: 2 lines carried over, 2 left out", "SOUND: 1 lines carried over, 1 left out",
                     "use_wasd_to_move: carried over", "cache is empty in the copy", "warm-up", str(p.config), str(p.wine), "sign in once", "poe2-session-"):
            self.assertIn(text, out)

    def test_dry_run_makes_nothing(self):
        before = snapshot(self.top)
        out = self.prepare("--dry-run")
        self.assertEqual(snapshot(self.top), before)
        self.assertIn("Nothing was made", out)
        self.assertEqual(self.tools, [])

    def test_a_running_game_launcher_or_server_stops_it(self):
        for name in (r"C:\Program Files (x86)\Grinding Gear Games\PathOfExile.exe", "/x/bin/wineserver", r"C:\x\Client.exe",
                     "/Users/a/Applications/Launch PoE 2 + Kestrel (DXMT Preview).app/Contents/MacOS/Launch",
                     "/x/lib/wine/x86_64-unix/PoE2Wine.app/Contents/MacOS/wine"):
            self.running = ["/sbin/launchd", name]
            self.prepare_refused("Still running")
        self.running = []
        with session.held(self.p.lock, session.fcntl.LOCK_EX):
            self.prepare_refused("In use by another launcher")
        self.assertFalse(self.p.root.exists())

    def test_links_and_surprises_are_refused(self):
        p, other = self.p, self.top / "other"
        def moved(path):
            os.rename(path, other)
            path.symlink_to(other)
        def text(path, data):
            path.write_text(data)
        cases = {
            "linked profile": lambda: moved(p.source), "linked engine": lambda: moved(p.engine),
            "linked game": lambda: moved(p.game), "linked archive": lambda: moved(p.game / "Content.ggpk"),
            "linked game folder": lambda: moved(p.game / "Streamline"), "linked config": lambda: moved(p.config),
            "linked documents": lambda: moved(p.source / "Home/Documents"), "linked lock": lambda: moved(p.lock),
            "linked cache": lambda: moved(p.local / "Shaders"), "linked cache file": lambda: moved(p.local / "Shaders/a/data.mdb"),
            "linked app": lambda: moved(p.app), "linked module": lambda: moved(p.engine / session.MODULES["winemetal.so"]),
            "absolute engine link": lambda: (p.engine / "lib/x").symlink_to(p.engine / "bin"),
            "escaping engine link": lambda: (p.engine / "lib/x").symlink_to("../../../session.lock"),
            "dangling engine link": lambda: (p.engine / "lib/x").symlink_to("nothing"),
            "hard-linked config": lambda: os.link(p.config, other), "pipe": lambda: os.mkfifo(p.local / "Shaders/pipe"),
            "unknown game file": lambda: text(p.game / "version.dll", "mod"),
            "unknown nested file": lambda: text(p.game / "Streamline/mod.dll", "mod"),
            "steam game": lambda: text(p.game / "steam_api64.dll", "x"), "missing archive": lambda: os.unlink(p.game / "Content.ggpk"),
            "wrong engine": lambda: text(p.engine / "poe-wine.json", "else"),
            "other release": lambda: (p.app / "Contents/Info.plist").write_bytes(
                plistlib.dumps(dict(session.APP_INFO, CFBundleShortVersionString="20.23.0"))),
            "unfinished update": lambda: text(p.source / ".preview-renderer-v1", "x"),
            "no display section": lambda: text(p.config, f"[LOGIN]\n{SECRET}=1"),
            "two display sections": lambda: text(p.config, "[DISPLAY]\na=1\n[DISPLAY]\na=1"),
            "unreadable config": lambda: p.config.write_bytes(b"\xff\xfe\x00"),
            "changed module": lambda: (self.build / "winemetal.so").write_bytes(b"x"),
            "missing receipt": lambda: os.unlink(self.build / "trial.json"),
            "short receipt": lambda: text(self.build / "trial.json", '{"files": {}}'),
            "linked build": lambda: moved(self.build), "no recorder": lambda: self.make_build(["DXMT_LAB_TILES"]),
        }
        for name, change in cases.items():
            with self.subTest(name):
                change()
                self.prepare_refused("")
                self.assertFalse(os.path.lexists(p.root))
            for path in (self.home, other):
                if path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path)
                elif os.path.lexists(path):
                    path.unlink()
            if self.build.is_symlink():
                self.build.unlink()
            self.home.mkdir()
            self.make_home()
            self.make_build()
        self.prepare()

    def carried(self, text):
        made, told = session.carry_settings(text.encode())
        return made.decode("utf-8-sig").split("\r\n"), "\n".join(told)

    def test_the_movement_line_is_exact_or_left_out(self):
        base = "[DISPLAY]\na=1\n"
        for value in ("true", "false"):
            for end in ("", "\n", "\n[LOGIN]\nuse_wasd_to_move=true\nname=x", "\n[LOGIN]\nname=x\n[OTHER]\nuse_wasd_to_move=false"):
                made, told = self.carried(base + f"[UI]\nchat=x\nuse_wasd_to_move={value}" + end)
                self.assertEqual(made[made.index("[UI]"):], ["[UI]", "use_wasd_to_move=" + value, "[LOGIN]", "seen_intro=true",
                                                            "[GENERAL]", "engine_multithreading_mode=enabled", ""])
                self.assertIn("use_wasd_to_move: carried over", told)
        line = "use_wasd_to_move=true"
        for name, text in {
                "missing": "[UI]\nchat=x", "no section": "", "duplicate": f"[UI]\n{line}\n{line}",
                "duplicate with another value": f"[UI]\n{line}\nuse_wasd_to_move=maybe", "two sections": f"[UI]\n{line}\n[UI]\nx=1",
                "lookalike": f"[UI]\nuse_wasd_to_move2=true\nxuse_wasd_to_move=true\nuse_wasd_to_move.gamepad=true\nUSE_WASD_TO_MOVE=true",
                "spaced": f"[UI]\n {line}\nuse_wasd_to_move =true", "wrong section": f"[GENERAL]\n{line}\n[LOGIN]\n{line}",
                "no section header": line, "lookalike section": f"[UI2]\n{line}\n[ UI]\n{line}\n[UI] \n{line}\n[ui]\n{line}",
                "empty": "[UI]\nuse_wasd_to_move=", "word": "[UI]\nuse_wasd_to_move=True", "number": "[UI]\nuse_wasd_to_move=1",
                "more": f"[UI]\n{line} {SECRET}", "tail": f"[UI]\n{line}\x00", "header first": f"[UI]\n[LOGIN]\n{line}"}.items():
            with self.subTest(name):
                made, told = self.carried((base if name != "no section header" else "") + text + ("" if name != "no section header" else "\n" + base))
                self.assertFalse([x for x in made if "wasd" in x.lower()])
                self.assertNotIn("[UI]", made)
                self.assertIn("use_wasd_to_move: NOT carried over", told)
                self.assertNotIn(SECRET, told)

    def test_bindings_and_volumes_take_only_known_names_and_numbers(self):
        good = ["move_up=0", "use_flask_in_slot1=49", "use_bound_skill9=81 2", "use_gamepad_bound_skill24=0", "chat=13", "weapon_swap=88",
                "open_atlas_passives_screen=85 2", "generic_league_panel_key=222", "ultimatum_world_desc_visibility=0"]
        bad = ["", "account_id=5", "email=1", "open_map=", "open_map", "open_options=x", "open_options=-1", "open_options=1234", "chat_=1",
               "open_options=81  2", "open_options=81 ", " open_options=81", "Open_options=81", "open_options=8 1 2 3", "open options=1",
               "open_options=\u0661", "openly=1", "open_options=81\t2", "open_options=81;", "use_bound_skill9=5", "=5", "open_" + "a" * 40 + "=1"]
        for name in ("ACTION_KEYS", "WASD_ACTION_KEYS"):
            made, told = self.carried("\r\n".join(["[DISPLAY]", "a=1", f"[{name}]", *good, *bad, "[LOGIN]", "open_map=1", "open_options=66"]))
            at = made.index(f"[{name}]")
            self.assertEqual(made[at + 1:at + 1 + len(good)], good)
            self.assertEqual(made[at + 1 + len(good)], "[LOGIN]")
            self.assertEqual(made.count("open_map=1") + made.count("open_options=66"), 0)
            self.assertIn(f"{name}: {len(good)} lines carried over, {len(bad) - 1} left out", told)
            for text in (f"[{name}]\nopen_map=9\n[{name}]\nopen_map=8", f"[ {name}]\nopen_map=9", f"[{name}2]\nopen_map=9", "", f"[{name}]x\nopen_map=9"):
                made, told = self.carried("[DISPLAY]\na=1\n" + text)
                self.assertNotIn("open_map", "".join(made))
                self.assertIn(f"\n{name}: missing or not unique", told)
        made, _ = self.carried("[DISPLAY]\na=1\n[SOUND]\nmaster_volume2=100\nchat_alert_sound_volume=0\nvolume=3\nmaster_volume2=4\n"
                               "music_volume=loud\nmy_volume3=5\nreverb_enabled2=true\nmusic_volume2=1000")
        at = made.index("[SOUND]")
        self.assertEqual(made[at:at + 4], ["[SOUND]", "master_volume2=100", "chat_alert_sound_volume=0", "[LOGIN]"])

    def test_an_existing_target_is_never_touched(self):
        victim = self.top / "victim"
        victim.mkdir()
        for make in (self.p.root.mkdir, lambda: self.p.root.symlink_to(victim), lambda: self.p.root.write_text("mine")):
            make()
            before = snapshot(self.top)
            self.prepare_refused("already exists")
            self.assertEqual(snapshot(self.top), before)
            self.p.root.rmdir() if self.p.root.is_dir() and not self.p.root.is_symlink() else self.p.root.unlink()

    def test_space_and_volume(self):
        usage = shutil.disk_usage(self.home)
        with mock.patch.object(session.shutil, "disk_usage", lambda p: usage._replace(free=24 << 30)):
            self.prepare_refused("Free at least 25 GiB")
        real = os.stat
        class Other:
            st_dev = -1
        with mock.patch.object(session.os, "stat", lambda p, **k: Other if p == self.p.engine else real(p, **k)):
            self.prepare_refused("one APFS volume")
        self.assertFalse(self.p.root.exists())

    def test_a_failed_clone_never_becomes_a_copy(self):
        for code in (errno.ENOTSUP, errno.EXDEV, errno.ENOSPC):
            def fail(a, b):
                raise OSError(code, "Cannot clone it, and a normal copy is not allowed", str(a))
            with mock.patch.object(session, "clone", fail):
                self.prepare_refused("normal copy is not allowed")
            self.assertEqual(session.listing(self.p.wine), [(n, i) for n, i in session.listing(self.p.wine) if stat.S_ISDIR(i.st_mode)])
            self.refused("incomplete", "record", "idle")
            self.run_tool("remove")
            self.assertFalse(self.p.root.exists())

    def test_the_clone_call_itself(self):
        a, b, link = self.top / "a", self.top / "b", self.top / "l"
        a.write_text("x")
        link.symlink_to(a)
        for source, target in ((link, b), (self.top / "none", b), (a, link)):
            with self.assertRaises(OSError):
                session.clone(source, target)
        (self.top / "dir").symlink_to(self.top / "home")
        with self.assertRaises(OSError):
            session.clone(a, self.top / "dir/b")
        session.clone(a, b)
        b.write_text("changed")
        self.assertEqual(a.read_text(), "x")

    def test_a_source_that_changes_meanwhile(self):
        real, victim = session.clone, self.p.game / "Client.exe"
        def busy(a, b):
            real(a, b)
            if a == victim:
                a.write_bytes(pe(b"patched"))
        with mock.patch.object(session, "clone", busy), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(ValueError, "changed while"):
                session.main(["prepare", "--build", str(self.build)], self.home)
        self.refused("incomplete", "record", "idle")

    def test_stopping_at_any_point_can_be_cleaned_up(self):
        def after(target, name, count):
            real, left = getattr(target, name), [count]
            def call(*a, **k):
                left[0] -= 1
                if left[0] < 0:
                    raise KeyboardInterrupt
                return real(*a, **k)
            return mock.patch.object(target, name, call)
        points = [(session, "write_marker", 0), (session.os, "replace", 0), (session, "tool", 0), (session, "clone", 0),
                  (session, "clone", 5), (session.shutil, "copyfile", 2), (play.client, "profile", 0), (play.probe, "command", 0),
                  (play.probe, "command", 1), (play, "wait_idle", 0), (session, "check_modules", 0), (session, "clone", 12),
                  (session, "clone", 15), (session, "write_marker", 1), (session.os, "replace", 1)]
        for target, name, count in points:
            with self.subTest(point=(name, count)):
                with after(target, name, count), self.assertRaises(KeyboardInterrupt):
                    self.prepare()
                self.assertTrue(self.p.root.exists())
                if name == "command":
                    self.assertEqual(self.calls()[-1], "server -k")
                self.refused("Run remove|not made by|Missing", "record", "idle")
                self.prepare_refused("already exists")
                self.run_tool("remove")
                self.assertFalse(self.p.root.exists())
        self.prepare()

    def test_failed_setup(self):
        (self.home / "fail-boot").touch()
        self.prepare_refused("wine exited 3")
        self.assertEqual(self.calls()[-1], "server -k")
        self.refused("incomplete", "record", "idle")


class Record(Case):
    def setUp(self):
        super().setUp()
        self.prepare()
        self.tools.clear()

    def test_settings_match_the_launcher(self):
        root = str(self.p.root)
        out = self.run_tool("record", "warm-up")
        command = self.tools[0]
        self.assertEqual(command[:6], ["/usr/bin/caffeinate", "-di", "/usr/bin/open", "-n", "-W",
                                       f"{root}/Wine/lib/wine/x86_64-unix/PoE2Wine.app"])
        self.assertEqual(command[-2:], ["--args", "C:\\Program Files (x86)\\Grinding Gear Games\\"
                                        "Path of Exile 2 - poe2_production\\PathOfExile.exe"])
        env, name = self.env, session.account()
        mark = session.read_marker(self.p)
        expected = dict(
            HOME=f"{root}/Home", CFFIXED_USER_HOME=f"{root}/Home", USER=name, LOGNAME=name, LANG="en_US.UTF-8",
            PATH=f"{root}/Wine/bin:/usr/bin:/bin:/usr/sbin:/sbin", TMPDIR=f"{root}/Home/Temp/",
            XDG_CONFIG_HOME=f"{root}/Home/.config", XDG_CACHE_HOME=f"{root}/Home/.cache", WINEPREFIX=f"{root}/Prefix",
            WINELOADER=f"{root}/Wine/bin/wine", WINESERVER=f"{root}/Wine/bin/wineserver", WINEDEBUG="-all,err+all",
            WINEMSYNC="1", MVK_CONFIG_LOG_LEVEL="1", DYLD_FALLBACK_LIBRARY_PATH=f"{root}/Wine/lib:{root}/Wine/lib/external:/usr/lib",
            GST_PLUGIN_SYSTEM_PATH_1_0=f"{root}/Wine/lib/gstreamer-1.0", GST_REGISTRY_FORK="no", DXMT_LOG_LEVEL="info",
            DXMT_SHADER_CACHE_PATH=f"{root}/Home/cache", DIRHELPER_USER_DIR_SUFFIX="poe2-session-" + mark["id"],
            WINEDLLOVERRIDES="winemenubuilder.exe,mshtml,mscoree=d;dxgi,d3d12,winemetal=b;d3d11,d3d10core,nvapi64,nvngx=",
            POE_WINE_PIXEL_GRID="76/47", POE_WINE_TWO="1", POE_WINE_FILE_RESERVE="1", POE_WINE_SURFACE="1", POE_WINE_WAITS="1",
            POE_WINE_TRACE="0", POE_WINE_GAME_SPACE="1", POE_WINE_GAME_DIR=str(self.p.client), DXMT_LAB_DISTRIBUTE="wide",
            DXMT_LAB_EDGE="1", DXMT_LAB_COMPUTE="1", DXMT_LAB_TILES="1", DXMT_LAB_COLOR="1", DXMT_LAB_LEAD="1",
            DXMT_LAB_HEAP_LEAD="1", DXMT_LAB_TEXTURE_LEAD="1", DXMT_LAB_BUFFER_GROUPS="1", DXMT_LAB_PIXEL_LOOPS="1",
            DXMT_LAB_QUAD_EXIT="1", DXMT_LAB_HITCHES="all", DXMT_LAB_PASSES=env["DXMT_LAB_PASSES"])
        self.assertEqual(env, expected)
        path = Path(env["DXMT_LAB_PASSES"])
        self.assertEqual(path.parent, self.p.logs)
        self.assertIn(f"Recorded {path}", out)
        self.assertEqual(self.calls()[-1], "server -w")
        log = self.p.logs / "Game.log"
        import passes
        runs = passes.launches(log)
        self.assertEqual(list(runs), [path.name])
        self.assertIn("DXMT_LAB_EDGE=1", runs[path.name])
        self.assertNotIn(root, log.read_text())

    def test_each_launch_gets_its_own_name(self):
        self.writes = ["Passes-{run}.bin", "Passes-{run}.bin.1"]
        for name in ("warm-up", "idle", "fight", "fight"):
            self.assertEqual(self.run_tool("record", name).count("Recorded"), 2)
        self.assertEqual(len(list(self.p.logs.glob("Passes-*.bin"))), 4)
        self.assertEqual((self.p.logs / "Game.log").read_text().count("LABRUN"), 4)
        self.clock = 0
        self.refused("Wait a second", "record", "warm-up")

    def test_options_are_named_and_need_a_build_that_knows_them(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.run_tool("record", "idle", "--option", "DXMT_LAB_NEAR_ZERO=1")
        self.run_tool("record", "idle", "--option", "early-handoff")
        self.assertEqual(self.env["CA_DISABLE_PRESENT_ON_FINISH"], "1")
        self.assertIn("CA_DISABLE_PRESENT_ON_FINISH=1", (self.p.logs / "Game.log").read_text())
        self.refused("does not know DXMT_LAB_STAGE_STORE", "record", "idle", "--option", "stage-store-verify")
        self.refused("does not know DXMT_LAB_STALLS", "record", "idle", "--option", "stalls")
        self.refused("once", "record", "idle", "--option", "early-handoff", "--option", "early-handoff")
        self.assertEqual(len(self.tools), 1)
        self.run_tool("remove")
        self.make_build([k for d in (session.LAUNCHER, session.RECORDER, *session.OPTIONS.values()) for k in d if k.startswith("DXMT_")])
        self.prepare()
        self.assertIn("WARNING: option stalls wrote no file", self.run_tool("record", "none", "--option", "stalls"))
        self.writes += ["Stalls-{run}.bin"]
        out = self.run_tool("record", "idle", *(x for n in sorted(session.OPTIONS) for x in ("--option", n)))
        run = Path(self.env["DXMT_LAB_PASSES"]).name[7:]
        self.assertEqual(self.env["DXMT_LAB_STALLS"], str(self.p.logs / ("Stalls-" + run)))
        self.assertEqual(self.env["DXMT_LAB_STAGE_STORE_PATH"], str(self.p.root / "Home/Stages"))
        self.assertIn("Recorded " + self.env["DXMT_LAB_STALLS"], out)
        self.assertNotIn("WARNING", out)

    def test_dry_run_starts_nothing(self):
        before = snapshot(self.top)
        self.assertIn("Nothing was started", self.run_tool("record", "idle", "--dry-run"))
        self.assertEqual(snapshot(self.top), before)
        self.assertEqual(self.tools, [])

    def test_refusals(self):
        p, victim = self.p, self.top / "victim"
        victim.write_text("mine")
        self.running = ["/x/wineserver"]
        self.refused("Still running", "record", "idle")
        self.running = []
        for name in ("", "../x", "A", "a b", "-a", "a" * 17, "a\nb"):
            self.refused("short name", "record", "--", name)
        for lock in (p.root, p.lock):
            with session.held(lock, session.fcntl.LOCK_EX):
                self.refused("In use", "record", "idle")
        usage = shutil.disk_usage(self.home)
        with mock.patch.object(session.shutil, "disk_usage", lambda x: usage._replace(free=3 << 30)):
            self.refused("Free at least 4 GiB", "record", "idle")
        with mock.patch.object(play, "display_ok", mock.Mock(side_effect=ValueError("Use the tested display"))):
            self.refused("tested display", "record", "idle")
        def swap(path, make):
            os.rename(path, self.top / "saved")
            make(path)
            return lambda: (path.unlink(), os.rename(self.top / "saved", path))
        links = {
            p.logs: lambda x: x.symlink_to(self.top / "saved"), p.wine: lambda x: x.symlink_to(self.top / "saved"),
            p.root / "Home": lambda x: x.symlink_to(self.source), p.root / "Prefix": lambda x: x.symlink_to(p.source / "Prefix"),
            p.client: lambda x: x.symlink_to(p.game), p.wine / session.MODULES["winemetal.so"]: lambda x: x.write_text("other"),
            p.drive / "windows/system32/d3d12.dll": lambda x: x.write_text("other"),
            p.root / "Prefix/dosdevices/z:": lambda x: x.symlink_to("/"),
            p.drive / "users" / session.account() / "Documents": lambda x: x.symlink_to(p.source / "Home/Documents")}
        for path, make in links.items():
            with self.subTest(path.name):
                undo = swap(path, make)
                self.refused("", "record", "idle")
                undo()
        for target in ("/", self.home, self.source):
            drive = p.root / "Prefix/dosdevices/d:"
            drive.symlink_to(target)
            self.refused("Unexpected drive", "record", "idle")
            drive.unlink()
        log = p.logs / "Game.log"
        for make in (log.symlink_to, lambda x: os.link(x, log)):
            make(victim)
            self.refused("", "record", "idle")
            log.unlink()
        self.assertEqual(victim.read_text(), "mine")
        self.assertEqual(self.tools, [])
        self.run_tool("record", "idle")

    def test_a_game_that_recorded_nothing(self):
        self.writes = []
        self.refused("without a recording", "record", "idle")

    def test_report_reads_the_newest_or_the_named_one(self):
        self.refused("No recording", "report")
        self.writes = ["Passes-{run}.bin", "Passes-{run}.bin.1", "Stalls-{run}.bin"]
        for name in ("warm-up", "idle", "fight"):
            self.run_tool("record", name)
        real = subprocess.run
        for args, want in (((), "Passes-fight-20270101-000003.bin"), (("idle",), "Passes-idle-20270101-000002.bin"),
                           (("idle", "--quiet", "1:2", "--combat", "3:4"), "Passes-idle-20270101-000002.bin")):
            with mock.patch.object(session.subprocess, "run", mock.Mock(return_value=mock.Mock(returncode=0))) as run:
                out = self.run_tool("report", *args)
            command = [str(x) for x in run.call_args_list[0][0][0]]
            self.assertEqual([[str(x) for x in c[0][0]][1:] for c in run.call_args_list[1:]],
                             [["-IB", str(session.HERE / "freezes.py"), str(self.p.logs / want.replace("Passes", "Stalls"))]])
            self.assertEqual(command[1:6], ["-IB", str(session.HERE / "passes.py"), str(self.p.logs / want), "--log",
                                            str(self.p.logs / "Game.log")])
            self.assertEqual(command[6:], list(args[1:]))
            self.assertIn(want.replace("Passes", "Stalls"), out)
        self.assertIs(subprocess.run, real)
        self.refused("named other", "report", "other")
        # A failing reader does not hide the other one, and the command still fails.
        with mock.patch.object(session.subprocess, "run", mock.Mock(side_effect=[mock.Mock(returncode=1), mock.Mock(returncode=0)])) as run:
            with self.assertRaises(SystemExit):
                self.run_tool("report")
            self.assertEqual(run.call_count, 2)
        for path in self.p.logs.glob("Stalls-*"):
            path.unlink()
        with mock.patch.object(session.subprocess, "run", mock.Mock(return_value=mock.Mock(returncode=0))) as run:
            self.assertIn("causes of gaps are unknown", self.run_tool("report"))
            self.assertEqual(run.call_count, 1)

    def test_renderer_remarks_come_from_this_launch_only(self):
        log = self.p.logs / "Game.log"
        log.write_text("\nLABRUN Passes-a-1.bin x=1\nLABSTORE verify lookups=1 checked=0\nother\nLABSTORE verify lookups=9 checked=0\n"
                       "LABSTALLS on\n\nLABRUN Passes-a-2.bin x=1\nLABSTORE verify lookups=7 checked=7 mismatches=1\n"
                       "LABSTORE mismatch in stage, store disabled\nnot LABSTORE bad\n\nLABRUN Passes-a-3.bin x=1\n")
        self.assertEqual(session.remarks(log, "Passes-a-1.bin"), ["LABSTORE verify lookups=9 checked=0", "LABSTALLS on"])
        self.assertEqual(session.remarks(log, "Passes-a-2.bin"),
                         ["LABSTORE verify lookups=7 checked=7 mismatches=1", "LABSTORE mismatch in stage, store disabled"])
        self.assertEqual(session.remarks(log, "Passes-a-3.bin") + session.remarks(log, "Passes-a-4.bin"), [])


class Remove(Case):
    def setUp(self):
        super().setUp()
        self.prepare()
        self.writes = ["Passes-{run}.bin", "Stalls-{run}.bin"]
        self.run_tool("record", "idle")
        self.mark = session.read_marker(self.p)
        self.private = self.cache / ("poe2-session-" + self.mark["id"])
        (self.private / "dxmt/PathOfExile.exe").mkdir(parents=True)
        (self.cache / "dxmt/PathOfExile.exe").mkdir(parents=True)
        (self.cache / "dxmt/PathOfExile.exe/shared").write_text("the installed game's cache")
        self.keep = self.p.kept / self.mark["id"]

    def test_only_the_copy_goes_and_recordings_stay(self):
        outside = self.top / "outside"
        outside.mkdir()
        (outside / "mine").write_text("mine")
        (self.p.root / "Home/Documents/link").symlink_to(outside)
        (self.p.logs / "Passes-link").symlink_to(outside / "mine")
        (self.p.root / ".DS_Store").write_text("x")
        before = snapshot(self.top)
        shown = self.run_tool("remove", "--dry-run")
        self.assertEqual(snapshot(self.top), before)
        out = self.run_tool("remove")
        self.assertIn(shown.replace("Dry run. Nothing was removed.\n", ""), out)
        self.assertFalse(self.p.root.exists())
        self.assertFalse(self.private.exists())
        self.assertEqual((self.cache / "dxmt/PathOfExile.exe/shared").read_text(), "the installed game's cache")
        self.assertEqual((outside / "mine").read_text(), "mine")
        self.assertEqual(sorted(x.name for x in self.keep.iterdir()),
                         ["Game.log", "Passes-idle-20270101-000001.bin", "Stalls-idle-20270101-000001.bin"])
        self.refused("Nothing to remove", "remove")
        self.prepare()
        self.run_tool("remove")
        self.assertEqual(len(list(self.keep.iterdir())), 3)

    def test_foreign_folders_are_refused(self):
        p, saved = self.p, self.top / "saved"
        def swap(make):
            os.rename(p.root, saved)
            make()
            before = snapshot(self.top)
            self.refused("", "remove")
            self.assertEqual(snapshot(self.top), before)
            shutil.rmtree(p.root) if p.root.is_dir() and not p.root.is_symlink() else p.root.unlink()
            os.rename(saved, p.root)
        def folder(marker=None, mode=0o700):
            p.root.mkdir(mode=mode)
            (p.root / "Home").mkdir()
            (p.root / "Home/thesis").write_text("mine")
            if marker is not None:
                p.marker.write_text(marker)
        text = p.marker.read_text()
        swap(folder)
        swap(lambda: folder(text))  # A copied marker names another folder.
        swap(lambda: folder("not json"))
        swap(lambda: folder("[]"))
        swap(lambda: p.root.symlink_to(saved))
        swap(lambda: p.root.write_text("a file"))
        for change in (dict(format="other"), dict(id="../../x"), dict(id=5), dict(state="x"), dict(modules={}), dict(extra=1)):
            p.marker.write_text(json.dumps(dict(self.mark, **change)))
            self.refused("not made by this tool", "remove")
        p.marker.unlink()
        p.marker.symlink_to(self.top / "text")
        (self.top / "text").write_text(text)
        self.refused("", "remove")
        p.marker.unlink()
        p.marker.write_text(text)
        (p.root / "Notes.txt").write_text("mine")
        self.refused("Notes.txt", "remove")
        (p.root / "Notes.txt").unlink()
        p.root.chmod(0o755)
        self.refused("private folder", "remove")
        p.root.chmod(0o700)
        self.run_tool("remove")

    def test_unsafe_states_are_refused(self):
        p, victim = self.p, self.top / "victim"
        victim.mkdir()
        self.running = [r"C:\x\PathOfExile.exe"]
        self.refused("Still running", "remove")
        self.running = []
        with session.held(p.root, session.fcntl.LOCK_EX):
            self.refused("In use", "remove")
        shutil.rmtree(self.private)
        self.private.symlink_to(victim)
        self.refused("Linked", "remove")
        self.private.unlink()
        name = "Passes-x-1.bin"
        (p.logs / name).symlink_to(victim)
        self.refused("Linked", "remove")
        (p.logs / name).unlink()
        p.kept.symlink_to(victim)
        self.refused("Linked", "remove")
        p.kept.unlink()
        self.keep.mkdir(parents=True)
        (self.keep / "Game.log").write_text("older")
        self.refused("Already kept", "remove")
        self.assertEqual((self.keep / "Game.log").read_text(), "older")
        self.assertEqual(os.listdir(victim), [])
        self.assertTrue((p.client / "Content.ggpk").exists())

    def test_stopping_at_any_point_can_be_finished(self):
        for name, target, counts in (("rename", session.os, range(3)), ("rmtree", session.shutil, range(5)),
                                     ("rmdir", session.os, (0,)), ("unlink", session.os, (0,))):
            for count in counts:
                with self.subTest(point=(name, count)):
                    if not self.p.root.exists():
                        Remove.setUp_again(self)
                    real, left = getattr(target, name), [count]
                    def call(path, *a, **k):
                        if str(path).startswith(str(self.p.root)) or str(path).startswith(str(self.cache)):
                            left[0] -= 1
                            if left[0] < 0:
                                raise KeyboardInterrupt
                        return real(path, *a, **k)
                    with mock.patch.object(target, name, call), self.assertRaises(KeyboardInterrupt):
                        self.run_tool("remove")
                    self.refused("Run remove", "record", "idle")
                    self.run_tool("remove")
                    self.assertFalse(self.p.root.exists() or self.private.exists())
                    self.assertEqual(len(list(self.keep.iterdir())), 3)

    def setUp_again(self):
        self.prepare()
        self.run_tool("record", "idle")
        self.mark = session.read_marker(self.p)
        self.private = self.cache / ("poe2-session-" + self.mark["id"])
        self.private.mkdir()
        self.keep = self.p.kept / self.mark["id"]


if __name__ == "__main__":
    os.umask(0o077)
    unittest.main()
