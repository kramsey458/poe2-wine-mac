#!/usr/bin/env python3
"""Checks session.py on invented homes. It never looks at a real profile, starts Wine or opens a window."""
import contextlib
import errno
import hashlib
import io
import itertools
import json
import os
from pathlib import Path
import plistlib
import re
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
PROGRAMS, STRFTIME = session.programs, session.time.strftime
SECRET = "PRIVATE-SIGN-IN"
RECEIPT = dict(wow64=False, tree=play.receipt.LAB_GRID_TREES[0])
# Stands in for Wine: setup installs the engine's modules, everything else succeeds.
WINE = """#!/bin/sh
echo "$@" >> "$WINEPREFIX/../Logs/calls"
if [ "$1" = wineboot.exe ]; then
  [ -e "$WINEPREFIX/../../fail-boot" ] && exit 3
  mkdir -p "$WINEPREFIX/drive_c/windows/system32" && echo registry > "$WINEPREFIX/system.reg"
  cp "$(dirname "$0")"/../lib/wine/x86_64-windows/*.dll "$WINEPREFIX/drive_c/windows/system32/"
  [ "$2" = -e ] && rm -f "$WINEPREFIX/../../stuck"
fi
exit 0
"""
# The server ends at once, unless a file named stuck or stubborn exists. Ending the session or -k removes them.
# It gives up after LIMIT looks, at least 20 seconds, so it cannot outlive a test that was killed for long.
LIMIT = 1000
SERVER = f"""#!/bin/sh
echo "server $@" >> "$WINEPREFIX/../Logs/calls"
top="$WINEPREFIX/../.."
[ "$1" = -k ] && rm -f "$top/stuck" "$top/stubborn"
looks=0
while [ "$1" = -w ] && {{ [ -e "$top/stuck" ] || [ -e "$top/stubborn" ]; }}; do
  looks=$((looks + 1))
  [ $looks -gt {LIMIT} ] && exit 9
  sleep .02
done
exit 0
"""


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


def pe(text, mark=b"", machine=b"\x64\x86"):
    return b"MZ" + bytes(58) + (128).to_bytes(4, "little") + mark.ljust(64, b"\0") + b"PE\0\0" + machine + bytes(20) + text


def moved(info, field=2):
    """The same file on another device number."""
    more = ("st_mtime_ns", "st_atime_ns", "st_ctime_ns", "st_birthtime", "st_flags")
    return os.stat_result([v + (i == field) for i, v in enumerate(info[:10])], {k: getattr(info, k) for k in more})


LOOP = "127.0.0.1", session.network.socket.if_nametoindex("lo0")  # No test asks the real router.


def foreign(info):
    """The same file with another owner."""
    return moved(info, 4)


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
        self.running, self.tools, self.writes, self.programs = [], [], ["Passes-{run}.bin"], lambda: []
        self.overlay, self.during = "echo READY; cat; echo LABOVERLAY seconds=9 game=7 above=7 focus=0", lambda: None
        self.make_build()
        self.make_home()
        self.source = self.home / "Library"
        for target, name, new in (
                (session, "processes", lambda: list(self.running)), (session, "tool", self.tool),
                (session, "programs", lambda: self.programs()), (session, "LOOK", .01), (session, "QUIET", .3), (session, "CLOSING", .3),
                (session, "user_cache", lambda: self.cache),
                (session.network, "router", lambda: LOOP), (play, "bind", lambda root: None),
                (play, "display_ok", lambda: None), (play.receipt, "verify_build", self.verify),
                (session.time, "strftime", self.stamp)):
            patch = mock.patch.object(target, name, new)
            patch.start()
            self.addCleanup(patch.stop)
        self.clock = 0

    def stamp(self, form, *at):
        if at:
            return STRFTIME(form, *at)
        self.clock += 1
        return f"-20270101-{self.clock:06d}"

    def make_build(self, names=None, text="", mark=b"Wine builtin DLL"):
        shutil.rmtree(self.build, ignore_errors=True)
        known = names if names is not None else [k for k in {**session.LAUNCHER, **session.RECORDER} if k.startswith("DXMT_")]
        half = len(known) // 2
        files = {}
        for i, name in enumerate(session.MODULES):
            path = self.build / name
            path.parent.mkdir(parents=True, exist_ok=True)
            code, words = ("utf-16-le", known[:half]) if i == 1 else ("ascii", known[half:]) if i == 4 else ("ascii", [])
            data = (name + text).encode() + b"\0\0" + b"".join((w + "\0").encode(code) for w in words)
            path.write_bytes(data if name.endswith(".so") else pe(data, mark))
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
        if args[0] == "/usr/bin/clang":  # Stands in for the overlay. It notes its environment and its end.
            Path(args[-1]).write_text(f'#!/bin/sh\nenv > "{self.top}/overlay"\necho "$@" >> "{self.top}/overlay"\n{self.overlay}\n'
                                      f'echo ended >> "{self.top}/overlay"\n')
            Path(args[-1]).chmod(0o700)
        if "/usr/bin/open" in args:
            args = self.tools[-1]
            self.env = dict(args[i + 1].split("=", 1) for i, a in enumerate(args) if a == "--env")
            with (self.p.logs / "calls").open("a") as out:
                out.write("open\n")
            run = Path(self.env["DXMT_LAB_PASSES"]).name[7:-4]
            for name in self.writes:
                (self.p.logs / name.format(run=run)).write_text("recording")
            self.during()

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
            "not Wine's": lambda: self.make_build(mark=b"Wine placeholder DLL"),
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

    def test_a_disguised_header_ends_the_section(self):
        for header in ("#[LOGIN]", ";[LOGIN]", "\x00[LOGIN]", "\ufeff[LOGIN]", "\u200b[LOGIN]", "x [LOGIN]", "[LOGIN", "[LOGIN]=1", "#[LOGIN]=a=b",
                       "x=1\r[LOGIN]", "x=1\v[LOGIN]", "x=1\f#[LOGIN]", "x=1\x85[LOGIN]", "x=1\u2028[LOGIN]", "=\u2029;[LOGIN]"):
            with self.subTest(ascii(header)):
                made, told = self.carried(f"[DISPLAY]\nkept=1\nodd=[x]\nkept_too=2\n{header}\nauth=abc123\nsession_id=7\n[SOUND]\nmaster_volume=5\n")
                self.assertFalse([x for x in made if x.startswith(("auth", "session_id", "x=", "odd"))])
                self.assertLess({"kept=1", "kept_too=2", "master_volume=5"}, set(made))  # A bracket in a value ends nothing.
                self.assertNotIn("abc123", told)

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

    def test_mounts_and_other_owners_are_refused(self):
        real = os.lstat
        for folder, name in ((self.p.engine, "poe-wine.json"), (self.p.local, "data.mdb"), (self.p.game, "sl.dlss.dll")):
            for change in (moved, foreign):
                def lstat(path, *a, **k):
                    info = real(path, *a, **k)
                    return change(info) if os.path.basename(path) == name and str(folder) in str(path) else info
                with self.subTest(name, change=change.__name__), mock.patch.object(os, "lstat", lstat):
                    self.prepare_refused("Foreign or mounted: .*" + re.escape(name))
                self.assertFalse(self.p.root.exists())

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
        self.assertEqual(self.calls()[-2:], ["open", "server -w"])
        log = self.p.logs / "Game.log"
        import passes
        runs = passes.launches(log)
        self.assertEqual(list(runs), [path.name])
        self.assertIn("DXMT_LAB_EDGE=1", runs[path.name])
        self.assertNotIn(root, log.read_text())

    def test_settings_come_from_the_launcher_source(self):
        """The list above is copied. With KESTREL_SOURCE, a git checkout of the launcher, read the release's own code."""
        top, tag = os.environ.get("KESTREL_SOURCE"), "v" + session.APP_INFO["CFBundleShortVersionString"]
        if not top:
            self.skipTest("Set KESTREL_SOURCE to compare with the launcher's source. The other test compares with a copied list.")
        def source(name):
            return subprocess.run(["/usr/bin/git", "-C", top, "show", f"{tag}:tools/mac-wine/{name}.swift"], check=True,
                                  stdout=subprocess.PIPE).stdout.decode()
        def between(text, a, b):
            self.assertEqual(text.count(a), 1, a)
            return text.partition(a)[2].partition(b)[0]
        root = self.p.root
        names = {"home.path": f"{root}/Home", "prefix.path": f"{root}/Prefix", "engine.path": f"{root}/Wine", "lib": f"{root}/Wine/lib",
                 "NSUserName()": session.account(), "directory.path": str(self.p.client),
                 'home.appendingPathComponent("cache").path': f"{root}/Home/cache"}
        def value(code):
            if code in names:
                return names[code]
            return "".join(names[x] if x in names else x[1:-1].replace("\\(lib)", names["lib"]) for x in code.split(" + "))
        text = r'"(?:[^"\\]|\\.)*"'
        found = {}
        for k, v in re.findall(rf'"([A-Z][A-Z0-9_a-z]+)": ((?:{text}|[A-Za-z.()]+)(?: \+ {text})*)',
                               between(source("Wine"), "var environment: [String: String] {", "if let dxmt {")):
            found[k] = value(v)
        profile = source("DXMTProfile")
        common = between(profile, "func configureRuntime(", "func configureGame(")
        game = between(profile, "func configureGame(", "if trace {")
        for code in (common, game):
            for k, v in re.findall(r'env\["(\w+)"\] = (.+?)(?: \})?$', code, re.M):
                found[k] = value(v)
        self.assertIn("if scaled { env[Self.gridKey] = Self.grid }", common)
        found[re.search(r'gridKey = "(\w+)"', profile)[1]] = re.search(r'grid = "([\d/]+)"', profile)[1]
        for name in re.findall(r'"(\w+)"', between(game, "for option in [", "]")):
            found["DXMT_LAB_" + name] = "1"
        # The user's launcher settings are the defaults: two drawables, no trace and not the conservative paths.
        asked = {"twoSlots && !conservative": True, "conservative": False, "trace": False}
        for k, how, yes, no in re.findall(r'"(\w+)": ([\w &!]+) \? "(\d)" : "(\d)"', between(source("Session"), "var options = [", "]\n")):
            found[k] = yes if asked[how] else no
        client = (session.HERE.parents[1] / "launcher/WineClient.swift").read_text()  # This repository's part of the launcher.
        for k, v in re.findall(r'config\.environment\["(\w+)"\] = (.+)', client):
            found[k] = value(v)
        self.run_tool("record", "idle")
        ours = {"CFFIXED_USER_HOME", "DIRHELPER_USER_DIR_SUFFIX", *session.RECORDER}
        self.assertEqual({k: v for k, v in self.env.items() if k not in ours}, found)
        self.assertGreater(len(found), 35)

    def test_the_overlay_ends_with_the_session_and_says_what_it_covered(self):
        note, log = self.top / "overlay", self.p.logs / "Game.log"
        self.run_tool("record", "plain")
        plain = {k: v for k, v in self.env.items() if k != "DXMT_LAB_PASSES"}
        self.assertFalse(note.exists())
        self.during = lambda: self.assertNotIn("ended", note.read_text())
        out = self.run_tool("record", "covered", "--option", "overlay")
        self.assertEqual({k: v for k, v in self.env.items() if k != "DXMT_LAB_PASSES"}, plain)  # The game gets no setting.
        self.assertIn("Overlay: above the game in 7 of 7 seconds.\n", out)
        self.assertNotIn("WARNING", out)
        self.assertEqual(note.read_text().splitlines()[-2:], [str(self.p.wine), "ended"])
        self.assertNotIn("HOME=", note.read_text())
        runs = [x for x in log.read_text().splitlines() if x.startswith("LABRUN ")]
        self.assertEqual(["SESSION_OVERLAY=1" in x.split() for x in runs], [False, True])
        for says, want in (("game=9 above=3 focus=0", "3 of 9 seconds. WARNING: it did not cover"), ("game=0 above=0 focus=0", "0 of 0 seconds. WARNING"),
                           ("game=9 above=9 focus=2", "WARNING: it had the focus 2 times")):
            self.overlay = f"echo READY; cat; echo LABOVERLAY seconds=9 {says}"
            self.assertIn(want, self.run_tool("record", "covered", "--option", "overlay"))
        self.overlay = "echo READY; cat"
        self.assertIn("0 of 0 seconds. WARNING", self.run_tool("record", "covered", "--option", "overlay"))
        self.overlay, count = "exit 3", len(self.calls())
        self.refused("overlay did not start", "record", "covered", "--option", "overlay")
        self.assertEqual(len(self.calls()), count)  # No game without it.

    def test_ctrl_c_ends_the_overlay_too(self):
        def stop():
            raise KeyboardInterrupt
        self.during = stop
        with self.assertRaises(KeyboardInterrupt):
            self.run_tool("record", "covered", "--option", "overlay")
        self.assertEqual((self.top / "overlay").read_text().splitlines()[-1], "ended")
        name = Path(self.env["DXMT_LAB_PASSES"]).name
        self.assertIn("Overlay: unknown", session.remarks(self.p.logs / "Game.log", name)[1])

    def test_the_overlay_compiles(self):
        subprocess.run(["/usr/bin/clang", "-fobjc-arc", "-fsyntax-only", "-Wall", "-Wextra", "-Werror", session.HERE / "overlay.m"], check=True)

    def busy(self, *names, wine=None):
        """Programs of one Wine. The copy's by default."""
        return [(n, f"{wine or self.p.wine}/lib/wine/x86_64-unix/wine") for n in names]

    def test_a_dead_start_is_ended_and_only_in_the_copy(self):
        stuck, stubborn = self.home / "stuck", self.home / "stubborn"
        # What ran beside the real game in the copy.
        services = self.busy("explorer.exe", "lsass.exe", "plugplay.exe", "rpcss.exe", "services.exe", "svchost.exe", "winedevice.exe", "wineserver")
        elsewhere = self.busy("pathofexile.exe", wine=self.p.engine)  # Another Wine's game is neither waited for nor touched.
        self.programs = lambda: (services if self.tools else []) + elsewhere
        for name, end in ((stuck, ["wineboot.exe -e -s"]), (stubborn, ["wineboot.exe -e -s", "server -k"])):
            name.write_text("x")
            self.tools.clear()
            began = session.time.monotonic()
            out = self.run_tool("record", "idle")
            self.assertGreaterEqual(session.time.monotonic() - began, session.QUIET)
            calls = self.calls()
            self.assertEqual(calls[len(calls) - 1 - calls[::-1].index("open"):], ["open", "server -w", *end])
            self.assertIn("Ending them", out)
            self.assertIn("Recorded", out)

    def test_the_stand_in_server_gives_up(self):
        server = self.top / "server"
        server.write_text(SERVER.replace(f"-gt {LIMIT} ]", "-gt 3 ]"))
        self.assertNotEqual(server.read_text(), SERVER)
        for name, code in (("stuck", 9), ("stubborn", 9), ("other", 0)):
            (self.home / name).write_text("x")
            self.assertEqual(subprocess.run(["/bin/sh", server, "-w"], env=dict(WINEPREFIX=str(self.p.root / "Prefix")), timeout=20).returncode, code)
            (self.home / name).unlink()

    def test_a_patched_game_that_starts_again_is_waited_for(self):
        stuck, looks = self.home / "stuck", []
        services = self.busy("services.exe", "explorer.exe")
        def programs():
            looks.append(session.time.monotonic())
            age = looks[-1] - looks[0]
            if age > 1.2:
                stuck.unlink(missing_ok=True)
            # The game ends, nothing for less than QUIET, the patcher, a gap again, and the second game.
            name = "pathofexile.tmp" if .2 < age < .5 else "pathofexile.exe" if .7 < age < 1.1 else None
            return services + (self.busy(name) if name else [])
        self.programs = programs
        stuck.write_text("x")
        self.assertNotIn("Ending", self.run_tool("record", "idle"))
        self.assertGreater(looks[-1] - looks[0], 1.1)
        self.assertEqual(self.calls()[-2:], ["open", "server -w"])

    def test_a_game_that_comes_back_while_ending_is_never_killed(self):
        (self.home / "stubborn").write_text("x")
        self.programs = lambda: self.busy("services.exe", *(["pathofexile.exe"] if "wineboot.exe -e -s" in self.calls() else []))
        self.refused("Still running in the copy: pathofexile.exe", "record", "idle")
        self.assertNotIn("server -k", self.calls())
        (self.home / "stubborn").unlink()

    def test_services_left_after_ctrl_c(self):
        stuck = self.home / "stuck"
        patch = mock.patch.object(session, "processes", lambda: ["/x/wineserver"] if stuck.exists() else [])
        patch.start()
        self.addCleanup(patch.stop)
        for args in (("record", "idle"), ("remove",)):
            stuck.write_text("x")
            ours = lambda: self.busy("services.exe", "wineserver") if stuck.exists() else []
            for programs, extra in ((ours, ["--dry-run"]), (lambda: self.busy("services.exe", "client.exe"), []),
                                    (lambda: self.busy("services.exe", wine=self.p.engine), [])):
                self.programs = programs
                self.refused("Still running", *args, *extra)
                self.assertTrue(stuck.exists())
            self.programs = ours
            # A prefix that now leads elsewhere has another server, which must not even be asked.
            prefix, real, other = self.p.root / "Prefix", self.top / "real", self.top / "elsewhere/Prefix"
            other.mkdir(parents=True, exist_ok=True)
            (other.parent / "Logs").mkdir(exist_ok=True)
            prefix.rename(real)
            prefix.symlink_to(other)
            self.refused("Linked, foreign or unexpected: .*/Prefix$", *args)
            self.assertTrue(stuck.exists())
            self.assertEqual(os.listdir(other.parent / "Logs"), [])
            prefix.unlink()
            real.rename(prefix)
            self.assertIn("Ending them", self.run_tool(*args))
        self.assertFalse(self.p.root.exists())

    def test_the_process_list_itself(self):
        real = subprocess.run(["/bin/ps", "-xww", "-o", "pid="], stdout=subprocess.PIPE, check=True).stdout.split()
        found = PROGRAMS()
        self.assertGreater(len(found), len(real) // 2)
        self.assertIn(os.path.realpath(sys.executable).rsplit("/", 1)[-1].lower()[:6], " ".join(n for n, _ in found))
        self.assertTrue(all(path.startswith("/") for _, path in found))

    def test_a_restart_that_renumbers_the_disk(self):
        """macOS gave this volume another device number after a restart. The copy must stay usable and removable."""
        real = {name: getattr(os, name) for name in ("lstat", "stat", "fstat")}
        rmtree = shutil.rmtree
        def delete(path):  # It compares fstat with what the folder listing says, which is not replaced here.
            with mock.patch.multiple(os, **real):
                rmtree(path)
        with contextlib.ExitStack() as patches:
            for name, call in real.items():
                patches.enter_context(mock.patch.object(os, name, lambda *a, call=call, **k: moved(call(*a, **k))))
            patches.enter_context(mock.patch.object(session.shutil, "rmtree", delete))
            for args in (("record", "idle"), ("remove",)):
                self.run_tool(*args)
        self.assertFalse(self.p.root.exists())

    def test_each_launch_gets_its_own_name(self):
        self.writes = ["Passes-{run}.bin", "Passes-{run}.bin.1"]
        for name in ("warm-up", "idle", "fight", "fight"):
            self.assertEqual(self.run_tool("record", name).count("Recorded"), 3)
        self.assertEqual(len(list(self.p.logs.glob("Passes-*.bin"))), 4)
        self.assertEqual((self.p.logs / "Game.log").read_text().count("LABRUN"), 4)
        self.clock = 0
        self.refused("Wait a second", "record", "warm-up")

    # One setting each: option, setting, value.
    PLAIN = (
        ("pixels", "PASSES_PIXELS", "1"),
        ("depth-count", "DEPTH_COUNT", "1"),
        ("wait-log", "LEAD_LOG", "1"),
        ("zero-alpha", "ZERO_ALPHA", "1"),
        ("early-discard", "EARLY_DISCARD", "1"),
        ("narrow-outputs", "NARROW_OUTPUTS", "1"),
        ("depth-first", "DEPTH_FIRST", "1"),
        ("steady-headroom", "STEADY_HEADROOM", "1"),
        ("commit-hold", "COMMIT_WINDOW", "hold"),
    )
    # What the sets for heavy fights turn on.
    FIGHTS = {"fights2": ("NEAR_ZERO", "PACKED_COLOR", "ZERO_ALPHA", "EARLY_DISCARD", "VERTEX_WAITS"),
              "fights3": ("NEAR_ZERO", "PACKED_COLOR", "ZERO_ALPHA", "EARLY_DISCARD", "VERTEX_WAITS", "EVEN_STARTS", "NARROW_OUTPUTS", "QUAD_REUSE", "DEPTH_FIRST")}
    # A setting that is 1, or takes turns with abba.
    TURNS = (
        ("VERTEX_WAITS", "vertex-waits", "vertex-waits-abba"),
        ("FRESH_PACING", "fresh-pacing", "fresh-pacing-abba"),
        ("EVEN_STARTS", "even-starts", "even-starts-abba"),
        ("QUAD_REUSE", "quad-reuse", "quad-reuse-abba"),
        ("DRAWN_CLEARS", "drawn-clears", "drawn-clears-abba"),
    )

    def test_options_are_named_and_need_a_build_that_knows_them(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.run_tool("record", "idle", "--option", "DXMT_LAB_NEAR_ZERO=1")
        self.run_tool("record", "idle", "--option", "early-handoff")
        self.assertEqual(self.env["CA_DISABLE_PRESENT_ON_FINISH"], "1")
        self.assertIn("CA_DISABLE_PRESENT_ON_FINISH=1", (self.p.logs / "Game.log").read_text())
        self.refused("does not know DXMT_LAB_STAGE_STORE", "record", "idle", "--option", "stage-store-verify")
        self.refused("does not know DXMT_LAB_STAGE_STORE.", "record", "idle", "--option", "stage-store-lasting", "--option", "stage-store-verify")
        for name, setting in (("stalls", "STALLS"), ("pauses", "PAUSES"), ("record-reads", "RECORDS"), ("near-zero-reads", "NEAR_ZERO"), ("packed-color", "PACKED_COLOR"),
                              ("read-log", "GROUP_LOG"), ("color-log", "COLOR_LOG"),
                              *((name, setting) for name, setting, value in self.PLAIN), *((name, "EFFECT_TILES") for name in session.SPRITES),
                              *((name, setting) for setting, *names in self.TURNS for name in names), *((name, "SHADER_ABBA") for name in session.VERSIONS[:3]), (session.VERSIONS[3], "DEPTH_FIRST"), ("commit-aim", "COMMIT_WINDOW")):
            beside = ("even-starts", "vertex-waits") if name in session.CLEARS else ()
            self.refused(f"does not know DXMT_LAB_{setting}.", "record", "idle", *(x for n in (name, *beside) for x in ("--option", n)))
        self.refused("does not know DXMT_LAB_STAGE_STORE", "record", "idle", "--option", "stage-store-reuse")
        self.refused("once", "record", "idle", "--option", "early-handoff", "--option", "early-handoff")
        self.assertEqual(len(self.tools), 1)
        self.run_tool("remove")
        self.make_build([k for d in (session.LAUNCHER, session.RECORDER, *session.OPTIONS.values()) for k in d if k.startswith("DXMT_")])
        self.prepare()
        self.assertIn("WARNING: option stalls wrote no file", self.run_tool("record", "none", "--option", "stalls"))
        self.writes += ["Stalls-{run}.bin"]
        both = [x for n in sorted(session.OPTIONS) for x in ("--option", n)]
        before = snapshot(self.top)
        self.refused("stage-store-verify or stage-store-reuse, not both", "record", "idle", *both)
        self.refused("stage-store-lasting needs stage-store-verify or stage-store-reuse beside it", "record", "idle", "--option", "stage-store-lasting")
        self.assertEqual(snapshot(self.top), before)
        self.refused("record-reads or near-zero-reads, not both", "record", "idle", "--option", "near-zero-reads", "--option", "record-reads")
        for a, b in (("effect-tiles", "effect-tiles-abba"), ("effect-tiles", "effect-tiles-dry"), ("effect-tiles-abba", "effect-tiles-dry")):
            self.refused(f"{a} or {b}, not both", "record", "idle", "--option", b, "--option", a)
        for name in session.SPRITES:
            self.refused(f"packed-color or {name}, not both", "record", "idle", "--option", name, "--option", "packed-color")
        turning = ["effect-tiles-abba", *(pair[1] for setting, *pair in self.TURNS), *session.VERSIONS]
        for a, b in (*itertools.combinations(turning, 2), *(pair for setting, *pair in self.TURNS)):
            self.refused(f"{a} or {b}, not both", "record", "idle", "--option", b, "--option", a)
        for a, b in itertools.combinations(session.EVEN, 2):
            self.refused(f"{a} or {b}, not both", "record", "idle", "--option", b, "--option", a)
        self.refused("commit-hold or commit-aim, not both", "record", "idle", "--option", "commit-aim", "--option", "commit-hold")
        for name in session.CLEARS:
            for beside in ((), ("even-starts",), ("vertex-waits",), ("fights2",)):
                self.refused("drawn-clears needs even-starts and vertex-waits beside it", "record", "idle", *(x for n in (name, *beside) for x in ("--option", n)))
            for other in session.EVEN[2:]:
                self.refused(f"{name} or {other}, not both", "record", "idle", *(x for n in (name, other, "vertex-waits") for x in ("--option", n)))
        self.run_tool("record", "none", "--option", "commit-aim")
        self.assertEqual(self.env["DXMT_LAB_COMMIT_WINDOW"], "aim")
        for name, value in zip(session.EVEN[2:], ("full", "tail")):
            self.run_tool("record", "none", "--option", name)
            self.assertEqual(self.env["DXMT_LAB_EVEN_STARTS"], value)
        # Every option together, except those that exclude each other. Each one that takes turns has its own launch.
        for mode, other, reads, setting, off, tiles, value, taking in (
                ("reuse", "verify", "record-reads", "NEAR_ZERO", "RECORDS", None, None, None),
                *(("verify", "reuse", "near-zero-reads", "RECORDS", "NEAR_ZERO", "effect-tiles", "1", setting) for setting in (*(turn[0] for turn in self.TURNS), *session.VERSIONS)),
                ("verify", "reuse", "near-zero-reads", "RECORDS", "NEAR_ZERO", "effect-tiles-dry", "dry", None),
                ("reuse", "verify", "record-reads", "NEAR_ZERO", "RECORDS", "effect-tiles-abba", "abba", None)):
            left_out = {"stage-store-" + other, reads, *session.SPRITES, *session.VERSIONS} - {tiles, taking}
            left_out.update(pair[setting != taking] for setting, *pair in self.TURNS)
            left_out.update([*self.FIGHTS, "packed-color"] if tiles else [])
            left_out.update(["even-starts-full", "even-starts-tail", "commit-aim"])  # Other values of the same setting.
            left_out.update(["lead-abba"] if taking in ("FRESH_PACING", "EVEN_STARTS") else [])
            out = self.run_tool("record", "idle", *(x for n in sorted(set(session.OPTIONS) - left_out) for x in ("--option", n)))
            self.assertEqual([self.env.get("DXMT_LAB_" + x) for x in (setting, off, "PACKED_COLOR", "BUFFER_GROUPS", "LEAD", "EFFECT_TILES", "TILE_LAYOUTS")],
                             ["1", None, None if tiles else "1", "1", "1" if taking in ("FRESH_PACING", "EVEN_STARTS") else "abba", value, "tested" if tiles else None])
            for name, plain, text in self.PLAIN:
                self.assertEqual(self.env.get("DXMT_LAB_" + plain), text, name)
            for turning, *names in self.TURNS:
                self.assertEqual(self.env.get("DXMT_LAB_" + turning), "abba" if turning == taking else "1", names)
            self.assertEqual(self.env.get("DXMT_LAB_SHADER_ABBA"), taking.partition("=")[2] if taking in session.VERSIONS else None)
            self.assertIn(f" DXMT_LAB_{setting}=1 ", (self.p.logs / "Game.log").read_text().rpartition("LABRUN ")[2])
            self.assertEqual(self.env["DXMT_LAB_STAGE_STORE"], mode)
            self.assertEqual(self.env["DXMT_LAB_STAGE_STORE_PATH"], str(self.p.root / "Home/Stages"))
            self.assertEqual(self.env["DXMT_LAB_STAGE_STORE_MB"], "1024")
            self.assertEqual(self.env["DXMT_LAB_STAGE_STORE_KEY"], "converter")
            self.assertIn(f" DXMT_LAB_STAGE_STORE={mode} ", (self.p.logs / "Game.log").read_text().rpartition("LABRUN ")[2])
            self.assertIn("Shader store: the log has no result, so assume that every shader was converted as usual.", out)
        run = Path(self.env["DXMT_LAB_PASSES"]).name[7:]
        self.assertEqual(self.env["DXMT_LAB_STALLS"], str(self.p.logs / ("Stalls-" + run)))
        self.assertIn("Recorded " + self.env["DXMT_LAB_STALLS"], out)
        self.assertNotIn("WARNING", out)
        self.run_tool("record", "none")
        settings = {"STAGE_STORE", "STAGE_STORE_KEY", "GROUP_LOG", "RECORDS", "NEAR_ZERO", "PACKED_COLOR", "EFFECT_TILES", "TILE_LAYOUTS", "SHADER_ABBA", "SHADER_ABBA_ONLY"}
        settings.update(setting for name, setting, value in self.PLAIN)
        settings.update(setting for setting, *names in self.TURNS)
        self.assertFalse({"DXMT_LAB_" + x for x in settings} & set(self.env))
        names = {"record-reads": "DXMT_LAB_RECORDS", "near-zero-reads": "DXMT_LAB_NEAR_ZERO", "read-log": "DXMT_LAB_GROUP_LOG"}
        self.assertEqual(self.env["DXMT_LAB_BUFFER_GROUPS"], "1")  # Both read options need it.
        for option, name in names.items():
            self.run_tool("record", "none", "--option", option)
            self.assertEqual({n: self.env[n] for n in names.values() if n in self.env}, {name: "1"})
            self.assertIn(f" {name}=1", (self.p.logs / "Game.log").read_text().rpartition("LABRUN ")[2])

    def test_the_fight_set_turns_on_its_patches_and_nothing_else(self):
        self.run_tool("remove")
        self.make_build([k for d in (session.LAUNCHER, session.RECORDER, *session.OPTIONS.values()) for k in d if k.startswith("DXMT_")])
        self.prepare()

        def settings(*options):
            self.run_tool("record", "none", *(x for n in options for x in ("--option", n)))
            told = (self.p.logs / "Game.log").read_text().rpartition("LABRUN ")[2].splitlines()[0]
            return {k[9:]: v for k, v in self.env.items() if k.startswith("DXMT_LAB_") and "/" not in v}, told

        plain, _ = settings()
        for name, parts in self.FIGHTS.items():
            fight = dict.fromkeys(parts, "1")
            self.assertFalse(set(fight) & set(plain))
            chosen, told = settings(name)
            self.assertEqual(chosen, {**plain, **fight})
            for part in parts:
                self.assertIn(f" DXMT_LAB_{part}=1", told)
            # One part of the set can take turns while the others stay on. Pacing and counting are no parts, but run beside them.
            for setting, single, option in self.TURNS:
                if setting == "DRAWN_CLEARS" and "EVEN_STARTS" not in parts:
                    continue  # Refused, see above.
                for order in ((option, name), (name, option)):
                    self.assertEqual(settings(*order)[0], {**plain, **fight, setting: "abba"})
            self.assertEqual(settings(name, "fresh-pacing", "depth-count")[0], {**plain, **fight, "FRESH_PACING": "1", "PASSES_PIXELS": "1", "DEPTH_COUNT": "1"})
            for other in ("record-reads", *session.SPRITES):
                self.refused(f"{other} or {name}, not both" if other == "record-reads" else f"{name} or {other}, not both",
                             "record", "idle", "--option", name, "--option", other)

    def test_a_build_without_one_part_of_the_fight_set_is_refused(self):
        self.run_tool("remove")
        self.make_build([k for d in (session.LAUNCHER, session.RECORDER, *session.OPTIONS.values()) for k in d
                         if k.startswith("DXMT_") and k != "DXMT_LAB_VERTEX_WAITS"])
        self.prepare()
        for name in self.FIGHTS:
            self.refused("does not know DXMT_LAB_VERTEX_WAITS.", "record", "idle", "--option", name)

    def test_lead_abba_replaces_one_launcher_setting(self):
        lead = lambda: [self.env.get("DXMT_LAB_" + x) for x in ("LEAD", "HEAP_LEAD", "TEXTURE_LEAD")]
        logged = lambda: re.findall(r" (DXMT_LAB_LEAD=\S+)", (self.p.logs / "Game.log").read_text().rpartition("LABRUN ")[2])
        self.assertIn("Option lead-abba: DXMT_LAB_LEAD=abba", self.run_tool("record", "blocks", "--option", "lead-abba"))
        self.assertEqual((lead(), logged()), (["abba", "1", "1"], ["DXMT_LAB_LEAD=abba"]))
        self.run_tool("record", "none")
        self.assertEqual((lead(), logged()), (["1", "1", "1"], ["DXMT_LAB_LEAD=1"]))
        self.assertEqual([p for p in session.APART if "lead-abba" in p], [("lead-abba", "fresh-pacing-abba"), ("lead-abba", "even-starts-abba")])
        self.refused("lead-abba or fresh-pacing-abba, not both", "record", "blocks", "--option", "fresh-pacing-abba", "--option", "lead-abba")

    def test_fresh_pacing_is_off_until_chosen(self):
        pacing = lambda: self.env.get("DXMT_LAB_FRESH_PACING")
        self.run_tool("record", "none")
        self.assertIsNone(pacing())
        self.run_tool("remove")
        self.make_build([k for d in (session.LAUNCHER, session.RECORDER, session.OPTIONS["fresh-pacing"]) for k in d if k.startswith("DXMT_")])
        self.prepare()
        for option, value in zip(session.PACED, ("1", "abba")):
            self.assertIn(f"Option {option}: DXMT_LAB_FRESH_PACING={value}", self.run_tool("record", "paced", "--option", option))
            self.assertEqual((pacing(), self.env["POE_WINE_TWO"]), (value, "1"))
        self.refused("fresh-pacing or fresh-pacing-abba, not both", "record", "none", *(x for n in session.PACED for x in ("--option", n)))

    def test_one_shader_patch_takes_turns_for_all_or_for_named_shaders(self):
        chosen = lambda: [self.env.get("DXMT_LAB_" + x) for x in ("SHADER_ABBA", "SHADER_ABBA_ONLY", "NARROW_OUTPUTS", "ZERO_ALPHA")]
        self.run_tool("remove")
        self.make_build([k for d in (session.LAUNCHER, session.RECORDER, *session.OPTIONS.values()) for k in d if k.startswith("DXMT_")])
        self.prepare()
        self.refused("does not know DXMT_LAB_SHADER_ABBA_ONLY.", "record", "idle", "--option", "shader-abba=zero-alpha:0123abcd")
        self.run_tool("record", "none")
        self.assertEqual(chosen(), [None] * 4)
        # The patch's own option may stay on. It decides for all pipelines that have one version.
        self.run_tool("record", "turns", "--option", "shader-abba=zero-alpha", "--option", "fights2")
        self.assertEqual(chosen(), ["zero-alpha", None, None, "1"])
        self.run_tool("remove")
        self.make_build([*(k for d in (session.LAUNCHER, session.RECORDER, *session.OPTIONS.values()) for k in d if k.startswith("DXMT_")), "DXMT_LAB_SHADER_ABBA_ONLY"])
        self.prepare()
        named = "shader-abba=narrow-outputs:0123abcd,4567cdef"
        out = self.run_tool("record", "turns", "--option", named)
        self.assertIn(f"Option {named}: DXMT_LAB_SHADER_ABBA=narrow-outputs DXMT_LAB_SHADER_ABBA_ONLY=0123abcd,4567cdef\n", out)
        self.assertEqual(chosen(), ["narrow-outputs", "0123abcd,4567cdef", None, None])
        self.assertIn(" DXMT_LAB_SHADER_ABBA=narrow-outputs DXMT_LAB_SHADER_ABBA_ONLY=0123abcd,4567cdef ", (self.p.logs / "Game.log").read_text())
        self.assertIn("Shader versions: no pipeline got two.", out)
        for other in (session.VERSIONS[0], session.VERSIONS[0] + ":0123abcd", "vertex-waits-abba"):
            for a, b in ((named, other), (other, named)):
                self.refused(", not both", "record", "idle", "--option", a, "--option", b)
        out = self.run_tool("record", "turns", "--option", "shader-abba=depth-first")  # Its two forms are always there, and it has a list of its own.
        self.assertEqual([*chosen(), self.env["DXMT_LAB_DEPTH_FIRST"]], ["depth-first", None, None, None, "1"])
        self.assertIn("Depth first: ", out)
        self.assertNotIn("Shader versions", out)
        many = ",".join(["0123abcd"] * 28)
        self.assertEqual(session.option("shader-abba=early-discard:" + many), "shader-abba=early-discard:" + many)
        self.assertLess(len(many), 260)
        for bad in ("shader-abba", "shader-abba=", "shader-abba=depth-first:0123abcd", "shader-abba=zero-alpha:", "shader-abba=zero-alpha:0123ABCD", "shader-abba=zero-alpha:123",
                    "shader-abba=zero-alpha:0123abcd,", "shader-abba=zero-alpha:0123abcd 4567cdef", "shader-abba=zero-alpha:" + many + ",0123abcd", "pixels:0123abcd", "fights2:"):
            told = io.StringIO()
            with contextlib.redirect_stderr(told), self.assertRaises(SystemExit):
                self.run_tool("record", "idle", "--option", bad)
            self.assertIn("is not an option. Choose from", told.getvalue())

    def test_the_log_tells_how_many_pipelines_have_two_versions(self):
        log, line = self.top / "versions.log", "LABVERSIONS pipelines={} made={} same={} refused={} ms={} longest_us={}"
        def remark(first, *lines):
            log.write_text(f"\nLABRUN a.bin driver=0 {first}\n" + "\n".join(lines) + "\nLABRUN b.bin driver=0 DXMT_LAB_LEAD=1\n" + line.format(999, 9, 9, 9, 9, 9) + "\n")
            return [x for x in session.remarks(log, "a.bin") if x.startswith("Shader versions")]
        self.assertEqual(remark("DXMT_LAB_LEAD=1", line.format(1, 1, 0, 0, 5, 5)), [])
        self.assertEqual(remark("DXMT_LAB_SHADER_ABBA=zero-alpha", "info:  " + line.format(64, 60, 3, 1, 900, 51000) + "\r", line.format(32, 32, 0, 0, 100, 4000)),
                         ["Shader versions: at least 60 pipelines have two, which took 900 ms in all and 51000 us for the slowest. "
                          "The patch changes nothing in 3 more, and 1 could not get a second version."])
        self.assertIn("no pipeline got two", remark("DXMT_LAB_SHADER_ABBA=zero-alpha")[0])

    def test_a_distrusted_store_is_named_without_its_folder(self):
        store, warning = self.p.root / "Home/Stages", "WARNING: a check found a wrong shader in the store"
        def report():
            with mock.patch.object(session.subprocess, "run", mock.Mock(return_value=mock.Mock(returncode=0))):
                return self.run_tool("report")
        self.assertNotIn(warning, self.run_tool("record", "idle"))
        store.mkdir()
        (store / ("ab" * 32)).write_text("a kept shader")
        self.assertNotIn(warning, self.run_tool("record", "idle") + report())
        self.during = lambda: (store / ("distrust-" + "0c" * 16)).write_text("")  # This launch finds it.
        self.assertEqual(self.run_tool("record", "idle").count(warning), 1)
        self.during = lambda: None
        for out in (self.run_tool("record", "idle"), self.run_tool("record", "idle", "--dry-run"), report()):
            self.assertEqual(out.count(warning), 1)
            self.assertIn("distrust-" + "0c" * 16, out)
            self.assertNotIn(str(store), out)
        self.assertEqual(sorted(os.listdir(store)), ["ab" * 32, "distrust-" + "0c" * 16])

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

    def test_the_memory_log_covers_the_launch_and_cannot_stop_it(self):
        counts, looks = iter(range(1000)), []
        def during():  # Beside a running game, macOS lets every short sleep of this test take 0.1 s.
            end = session.time.monotonic() + 5
            while len(looks) < 8 and session.time.monotonic() < end:
                session.time.sleep(.02)
        self.during = during
        real, stage = session.memory.log, []
        def quick(path):
            stage.append(len(self.tools))
            return real(path, .02, lambda: looks.append(1) or session.memory.Sample(1, 2, 3, 1, next(counts), 0, 0, 0, 0))
        with mock.patch.object(session.memory, "log", quick):
            out = self.run_tool("record", "idle", "--option", "overlay")
        log, = self.p.logs.glob("Memory-*")
        self.assertEqual(log.stem.partition("-")[2], Path(self.env["DXMT_LAB_PASSES"]).stem.partition("-")[2])
        self.assertIn(f"Recorded {log} ", out)
        self.assertGreater(len(session.memory.read(log)), 5)
        self.assertNotIn("WARNING: the memory", out)
        self.assertNotIn(log.name, self.run_tool("record", "idle", "--dry-run"))
        with mock.patch.object(session.memory, "log", lambda path: real(path, .02, mock.Mock(side_effect=OSError("Cannot read the memory counters.")))):
            out = self.run_tool("record", "idle")
        self.assertIn("WARNING: the memory log stopped early or is missing. Cannot read the memory counters.", out)
        self.assertIn("Recorded", out)

    def test_the_network_log_is_an_option_and_names_nobody(self):
        self.during = lambda: session.time.sleep(.5)
        self.assertNotIn("Network-", self.run_tool("record", "idle"))
        self.assertEqual(list(self.p.logs.glob("Network-*")), [])
        self.refused("--internet belongs to", "record", "idle", "--internet", "far.example")
        self.refused("Give --internet a name", "record", "idle", "--option", "network", "--internet", "-f far.example")
        self.assertIn("asks nothing outside", self.run_tool("record", "idle", "--dry-run", "--option", "network"))
        self.assertEqual(list(self.p.logs.glob("Network-*")), [])
        asked = mock.Mock(return_value=LOOP[0])
        with mock.patch.object(session.network.socket, "gethostbyname", asked):
            out = self.run_tool("record", "idle", "--option", "network")
            self.assertFalse(asked.called)
            log, = self.p.logs.glob("Network-*")
            self.assertEqual(log.stem.partition("-")[2], Path(self.env["DXMT_LAB_PASSES"]).stem.partition("-")[2])
            self.assertIn(f"Recorded {log} ", out)
            self.assertNotIn("WARNING: the network", out)
            self.assertEqual(list(session.network.Log(log).usual), ["router"])
            out = self.run_tool("record", "far", "--option", "network", "--internet", "far.example")
        asked.assert_called_once_with("far.example")
        self.assertIn("sees your address", out)
        self.assertNotIn("far.example", out + (self.p.logs / "Game.log").read_text() + "".join(x.read_text() for x in self.p.logs.glob("Network-*")))
        with mock.patch.object(session.network, "router", mock.Mock(side_effect=ValueError("No router was found."))):
            out = self.run_tool("record", "cut", "--option", "network")
        self.assertIn("WARNING: the network log is incomplete or missing. No router was found.", out)
        self.assertIn("Recorded", out)
        with mock.patch.object(session.subprocess, "run", mock.Mock(return_value=mock.Mock(returncode=0))) as run:
            self.run_tool("report", "idle")
        self.assertEqual([Path(c[0][0][2]).name for c in run.call_args_list], ["passes.py", "memory.py", "network.py"])
        self.assertEqual([Path(x).name[:7] for x in run.call_args_list[2][0][0][3:]], ["Network", "Passes-"])
        self.run_tool("remove")
        self.assertEqual(len(list(self.p.kept.glob("*/Network-*"))), 2)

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
                             [["-IB", str(session.HERE / "memory.py"), str(self.p.logs / want.replace("Passes", "Memory").replace(".bin", ".txt")),
                               str(self.p.logs / want)],
                              ["-IB", str(session.HERE / "freezes.py"), str(self.p.logs / want.replace("Passes", "Stalls"))]])
            self.assertEqual(command[1:6], ["-IB", str(session.HERE / "passes.py"), str(self.p.logs / want), "--log",
                                            str(self.p.logs / "Game.log")])
            self.assertEqual(command[6:], list(args[1:]))
            self.assertIn(want.replace("Passes", "Stalls"), out)
        self.assertIs(subprocess.run, real)
        self.refused("named other", "report", "other")
        # A failing reader does not hide the other one, and the command still fails.
        with mock.patch.object(session.subprocess, "run", mock.Mock(side_effect=[mock.Mock(returncode=x) for x in (1, 0, 0)])) as run:
            with self.assertRaises(SystemExit):
                self.run_tool("report")
            self.assertEqual(run.call_count, 3)
        for path in (*self.p.logs.glob("Stalls-*"), *self.p.logs.glob("Memory-*")):  # As in a recording by an older version.
            path.unlink()
        with mock.patch.object(session.subprocess, "run", mock.Mock(return_value=mock.Mock(returncode=0))) as run:
            out = self.run_tool("report")
            self.assertIn("causes of gaps are unknown", out)
            self.assertIn("unknown whether the Mac was short of memory", out)
            self.assertEqual(run.call_count, 1)

    def test_renderer_remarks_come_from_this_launch_only(self):
        log = self.p.logs / "Game.log"
        log.write_text("\nLABRUN Passes-a-1.bin x=1\nLABSTORE verify lookups=1 checked=0\nother\nLABSTORE verify lookups=9 checked=0\n"
                       "LABSTALLS on\nLABNEAR 3 0\nLABCONVERT shaders ps 6.0=1 raw loads=0\n"
                       "LABCONVERT shaders ps 6.0=1 6.5=2 cs 6.5=1 raw loads=9\n\nLABRUN Passes-a-2.bin x=1\nLABSTORE verify lookups=7 checked=7 mismatches=1\n"
                       "LABSTORE mismatch in stage, store disabled\nnot LABSTORE bad\n\nLABRUN Passes-a-3.bin x=1\n")
        said = lambda name: [x.removeprefix("Renderer: ") for x in session.remarks(log, name)[1:]]
        self.assertEqual(said("Passes-a-1.bin"), ["LABSTORE verify lookups=9 checked=0", "LABSTALLS on",
                          "LABCONVERT shaders ps 6.0=1 6.5=2 cs 6.5=1 raw loads=9"])
        self.assertEqual(said("Passes-a-2.bin"),
                         ["LABSTORE verify lookups=7 checked=7 mismatches=1", "LABSTORE mismatch in stage, store disabled"])
        self.assertEqual(said("Passes-a-3.bin") + said("Passes-a-4.bin"), [])

    def test_raw_copies_of_packed_targets_are_reported(self):
        log = self.p.logs / "Game.log"
        line = "info:  LABCOLOR 60 native 9 99 placed 0 0 typeless 0 0 castable 0 0 other 0 0 copies {} exact {} casts 0 discards 1 ahead 0\n"
        log.write_text("\nLABRUN Passes-d-1.bin DXMT_LAB_PACKED_COLOR=1 x=1\n" + line.format(12, 3) + line.format(9, 9) + "x " + line.format(99, 99)
                       + "\nLABRUN Passes-d-2.bin DXMT_LAB_PACKED_COLOR=1 x=1\n\nLABRUN Passes-d-3.bin x=1\n" + line.format(0, 0))
        said = lambda name: [x for x in session.remarks(log, name) if x.startswith("Packed")]
        self.assertEqual([x.partition(". ")[0] for x in said("Passes-d-1.bin")], ["Packed HDR targets: 12 raw copies, 3 of them kept the raw words"])
        self.assertIn("--option color-log", said("Passes-d-2.bin")[0])
        self.assertEqual(said("Passes-d-3.bin"), [])

    def test_narrow_outputs_are_reported(self):
        log = self.p.logs / "Game.log"
        log.write_text("\nLABRUN Passes-e-1.bin DXMT_LAB_NARROW_OUTPUTS=1 x=1\ninfo:  LABOUTPUTS 1 0\ninfo:  LABOUTPUTS 9 1\r\ninfo:  LABOUTPUTS 8 0\n"
                       "\nLABRUN Passes-e-2.bin DXMT_LAB_NARROW_OUTPUTS=1 x=1\n\nLABRUN Passes-e-3.bin x=1\ninfo:  LABOUTPUTS 1 0\n")
        said = lambda name: [x for x in session.remarks(log, name) if x.startswith("Narrow")]
        self.assertEqual(said("Passes-e-1.bin"), ["Narrow outputs: at least 9 pipelines, 1 of them refused by Metal and made as usual."])
        self.assertIn("patch 79", said("Passes-e-2.bin")[0])
        self.assertEqual(said("Passes-e-3.bin"), [])

    def test_depth_first_is_reported(self):
        log = self.p.logs / "Game.log"
        head = "\nLABRUN Passes-f-{}.bin DXMT_LAB_DEPTH_FIRST=1 x=1\n"
        log.write_text(head.format(1) + "info:  LABDEPTH pipelines 2 refused 0\ninfo:  LABDEPTH pipelines 5 refused 1\r\ninfo:  LABDEPTH passes 1 read 1 written 0 cleared 0 unreadable 0\n"
                       "info:  LABDEPTH passes 64 read 60 written 3 cleared 0 unreadable 1\r\n" + head.format(2) + "info:  LABDEPTH pipelines 1 refused 0\n" + head.format(3)
                       + "\nLABRUN Passes-f-4.bin x=1\ninfo:  LABDEPTH pipelines 2 refused 0\n")
        said = lambda name: [x for x in session.remarks(log, name) if x.startswith("Depth first")]
        self.assertEqual(said("Passes-f-1.bin"), ["Depth first: at least 5 pipelines, 1 of them refused by Metal and made as usual. At least 64 passes, 60 of them read the depth buffer."])
        self.assertEqual(said("Passes-f-2.bin"), ["Depth first: at least 1 pipelines, 0 of them refused by Metal and made as usual. No pass drew with one."])
        self.assertIn("patch 78", said("Passes-f-3.bin")[0])
        self.assertEqual(said("Passes-f-4.bin"), [])

    def test_held_commits_are_reported(self):
        log = self.p.logs / "Game.log"
        line = "info:  LABCOMMIT {} presents {} frames {} unfit {} done {} early {} slipped {} held {} us {} longest {} over {} over500 {} aimed {} missed {}"
        log.write_text("\nLABRUN Passes-f-1.bin DXMT_LAB_COMMIT_WINDOW=hold x=1\n" + line.format("hold", 1200, 1100, 9, 60, 1029, 1, 2, 700, 380, 0, 0, 0, 0) + "\r\n"
                       + line.format("hold", 2400, 2300, 9, 99, 2187, 3, 5, 1900, 700, 1, 2, 0, 0) + "\nx " + line.format("hold", 9999, 9999, 9, 9, 9, 9, 9, 9, 9, 9, 9, 0, 0)
                       + "\n\nLABRUN Passes-f-2.bin DXMT_LAB_COMMIT_WINDOW=aim x=1\n" + "\n".join(
                           line.format(*x) for x in (("aim usual", 1200, 1190, 9, 60, 0, 0, 0, 0, 0, 0, 0, 0, 0), ("aim bare", 1400, 200, 0, 2, 0, 0, 0, 0, 0, 0, 0, 198, 0),
                                                     ("aim usual", 2600, 1200, 0, 50, 0, 0, 0, 0, 0, 0, 0, 0, 0), ("aim held", 2800, 200, 1, 4, 1, 0, 190, 40000, 700, 1, 3, 195, 1),
                                                     ("aim held", 4200, 200, 0, 0, 0, 0, 200, 41000, 610, 0, 2, 200, 0)))
                       + "\n\nLABRUN Passes-f-3.bin DXMT_LAB_COMMIT_WINDOW=hold x=1\n\nLABRUN Passes-f-4.bin x=1\n" + line.format("hold", 1200, 1, 0, 0, 0, 0, 1, 1, 1, 0, 0, 0, 0) + "\n")
        said = lambda name: [x for x in session.remarks(log, name) if x.startswith("Commit window")]
        self.assertEqual(said("Passes-f-1.bin"), ["Commit window, hold: held 5 of 2300 frames for 1900 us in all and 700 us at most, 2 for over 500 us and 1 until the limit. "
                                                  "Nothing was left in front in 99, the frame in front was still busy in 2187 (almost done in 3) and unfit in 9."])
        self.assertEqual(said("Passes-f-2.bin"), [
            "Commit window, aim usual: held 0 of 2390 frames for 0 us in all and 0 us at most, 0 for over 500 us and 0 until the limit. Nothing was left in front in 110, "
            "the frame in front was still busy in 0 (almost done in 0) and unfit in 9. The test chose the moment of 0 and missed it 0 times.",
            "Commit window, aim bare: held 0 of 200 frames for 0 us in all and 0 us at most, 0 for over 500 us and 0 until the limit. Nothing was left in front in 2, "
            "the frame in front was still busy in 0 (almost done in 0) and unfit in 0. The test chose the moment of 198 and missed it 0 times.",
            "Commit window, aim held: held 390 of 400 frames for 81000 us in all and 700 us at most, 5 for over 500 us and 1 until the limit. Nothing was left in front in 4, "
            "the frame in front was still busy in 1 (almost done in 0) and unfit in 1. The test chose the moment of 395 and missed it 1 times."])
        self.assertIn("patch 91", said("Passes-f-3.bin")[0])
        self.assertEqual(said("Passes-f-4.bin"), [])

    def test_counted_pixels_are_reported(self):
        log = self.p.logs / "Game.log"
        log.write_text("\nLABRUN Passes-e-1.bin DXMT_LAB_DEPTH_COUNT=1 x=1\ninfo:  LABFATES pipelines=1 early=0 refused=0 ms=3\n"
                       "info:  LABFATES pipelines=8 early=2 refused=0 ms=41\r\ninfo:  LABFATES pipelines=9 early=2 refused=1 ms=41\n"
                       "\nLABRUN Passes-e-2.bin DXMT_LAB_DEPTH_COUNT=1 x=1\n\nLABRUN Passes-e-3.bin x=1\ninfo:  LABFATES pipelines=1 early=0 refused=0 ms=3\n")
        said = lambda name: [x for x in session.remarks(log, name) if x.startswith("Pixel counts")]
        self.assertEqual(said("Passes-e-1.bin"), ["Pixel counts: at least 9 pipelines on the list, 1 of them without a counting version. "
                                                  "Making those versions took 41 ms. Read the counts with passes.py --fates."])
        self.assertIn("patch 83", said("Passes-e-2.bin")[0])
        self.assertEqual(said("Passes-e-3.bin"), [])

    def test_reused_corners_are_reported(self):
        log = self.p.logs / "Game.log"
        log.write_text("\nLABRUN Passes-f-1.bin DXMT_LAB_QUAD_REUSE=1 x=1\ninfo:  LABQUADS pipelines=1 repeat=0\ninfo:  LABQUADS pipelines=16 repeat=3\r\n"
                       "info:  LABQUADS draws=1 vertices=600\ninfo:  LABQUADS draws=8 vertices=9600\nx LABQUADS draws=99 vertices=99\n"
                       "\nLABRUN Passes-f-2.bin DXMT_LAB_QUAD_REUSE=abba x=1\ninfo:  LABQUADS pipelines=2 repeat=1\n"
                       "\nLABRUN Passes-f-3.bin DXMT_LAB_QUAD_REUSE=1 x=1\n\nLABRUN Passes-f-4.bin x=1\ninfo:  LABQUADS pipelines=2 repeat=1\n")
        said = lambda name: [x for x in session.remarks(log, name) if x.startswith("Quads")]
        self.assertEqual(said("Passes-f-1.bin"), ["Quads: 3 of at least 16 pipelines repeat two corners. At least 8 draws with 9600 vertices took part."])
        self.assertIn("No draw took part", said("Passes-f-2.bin")[0])
        self.assertIn("patch 84", said("Passes-f-3.bin")[0])
        self.assertEqual(said("Passes-f-4.bin"), [])

    def test_full_screen_is_reported(self):
        log = self.p.logs / "Game.log"
        for lines, want in ((["requested trigger=display", "entered"], "Full screen: yes."), (["windowed"], "Full screen: NO. The game stayed"),
                            (["requested trigger=timeout", "unavailable"], "Full screen: NO. macOS refused"),
                            (["entered", "exited"], "yes, and the game left it"), (["windowed", "requested", "entered"], "Full screen: yes."),
                            (["requested"], "Full screen: unknown"), ([], "Full screen: unknown"), (["windowed?"], "Full screen: NO")):
            log.write_text("\nLABRUN Passes-b-0.bin x=1\n[POE2] space=entered\n\nLABRUN Passes-b-1.bin x=1\nx [POE2] space=exited\n"
                           + "".join(f"[POE2] space={x}\n" for x in lines) + "\nLABRUN Passes-b-2.bin x=1\n[POE2] space=windowed\n")
            self.assertIn(want, session.remarks(log, "Passes-b-1.bin")[0])
        log.unlink()
        self.assertIn("Full screen: unknown", self.run_tool("record", "idle"))
        with log.open("a") as out:
            out.write("[POE2] space=entered\n")
        with mock.patch.object(session.subprocess, "run", mock.Mock(return_value=mock.Mock(returncode=0))):
            self.assertIn("Full screen: yes.", self.run_tool("report"))

    def test_a_store_needs_hits_and_not_only_checks(self):
        log = self.p.logs / "Game.log"
        def line(lookups, hits, checked, mismatches, bad=0, mode="verify"):
            return f"LABSTORE {mode} lookups={lookups} hits={hits} stored=0 checked={checked} bad={bad} mismatches={mismatches} unwritten=0\n"
        def said(*lines):
            log.write_text("\nLABRUN Passes-d-1.bin x=1\n" + "".join(lines) + "\nLABRUN Passes-d-2.bin x=1\n" + line(1, 1, 1, 9))
            return session.remarks(log, "Passes-d-1.bin")[1:]
        for row, want in (((70, 70, 70, 0), "Good."), ((1000, 960, 930, 0), "Good."), ((70, 41, 41, 0), "Not proven"),  # a first launch
                          ((70, 70, 41, 0), "Not proven"), ((0, 0, 0, 0), "Not proven"), ((70, 70, 70, 1), "Do NOT reuse"),
                          ((70, 41, 41, 2), "Do NOT reuse"), ((70, 69, 69, 0, 1), "Good.")):
            self.assertIn(want, said(line(*row))[0], row)
        self.assertEqual(said(line(70, 41, 41, 0))[0], "Shader store: lookups=70 hits=41 (59%) checked=41 (100%) mismatches=0 bad=0. Not proven yet.")
        # A program repeats its growing counts. A patcher and the game each count for themselves.
        out = said(line(16, 16, 15, 0), line(70, 70, 70, 0), line(10, 1, 1, 0), line(12, 1, 1, 1))
        self.assertEqual([x.split("bad=0. ")[-1] for x in out], ["Good.", "Do NOT reuse it, because kept shaders were wrong."])
        self.assertTrue(out[0].startswith("Shader store, program 1 of 2: lookups=70 ") and " 2 of 2: lookups=12 " in out[1])
        # Reuse compares nothing, so its result is only how much was found.
        for row, want in (((9728, 9728, 0, 0), "lookups=9728 hits=9728 (100%) bad=0. Reused without a check. Good."),
                          ((1000, 940, 0, 0, 2), "lookups=1000 hits=940 (94%) bad=2. Reused without a check, but 60 were not in the store and were converted as usual."),
                          ((0, 0, 0, 0), "lookups=0 hits=0 bad=0. Reused without a check, but no shader was asked for.")):
            self.assertEqual(said(line(*row, mode="reuse")), ["Shader store: " + want])
        out = said(line(16, 1, 0, 0, mode="reuse"), line(70, 70, 0, 0, mode="reuse"), line(10, 10, 0, 0, mode="reuse"))
        self.assertEqual([x[:36] for x in out], ["Shader store, program 1 of 2: lookup", "Shader store, program 2 of 2: lookup"])
        self.assertIn("Do NOT reuse", said(line(70, 70, 0, 1, mode="reuse"))[0])

    def test_folders_in_the_log_are_not_shown(self):
        log = self.p.logs / "Game.log"
        log.write_text(f"\nLABRUN Passes-c-1.bin x=1\nLABSTORE distrusted, converting normally. A check of this build found a wrong entry. "
                       f"Delete /Users/é {SECRET}/Stages to start again\nLABSTORE /{SECRET}\n")
        self.assertEqual(session.remarks(log, "Passes-c-1.bin")[1:],
                         ["Renderer: LABSTORE distrusted, converting normally. A check of this build found a wrong entry."])


class Switch(Case):
    """Two invented builds, first and second. The copy starts with the first."""
    def setUp(self):
        super().setUp()
        self.first, self.second = self.build, self.top / "build2"
        self.prepare()
        self.marker = self.p.marker.read_bytes()
        self.build = self.second
        self.make_build(text=" second")
        self.id = {b: session.driver_id({session.MODULES[n]: h for n, h in json.loads((b / "trial.json").read_bytes())["files"].items()})
                   for b in (self.first, self.second)}

    def switch(self, build, *extra):
        return self.run_tool("switch", "--build", build, *extra)

    def switch_refused(self, message, build=None):
        before = snapshot(self.top)
        self.refused(message, "switch", "--build", build or self.second)
        self.assertEqual(snapshot(self.top), before)

    def held_build(self):
        """The one build whose five modules are all in the copy, or None for a mix."""
        for build in (self.first, self.second):
            if all((self.p.wine / new).read_bytes() == (build / name).read_bytes() for name, new in session.MODULES.items()):
                return build

    def works_with(self, build):
        out = self.run_tool("record", "idle")
        self.assertIs(self.held_build(), build)
        self.assertIn(f"Renderer build {self.id[build]}\n", out)
        self.assertIn(f" driver={self.id[build]} ", (self.p.logs / "Game.log").read_text().rpartition("LABRUN ")[2])

    def test_only_the_five_modules_and_the_marker_change(self):
        p, private = self.p, [self.p.root / "Prefix", self.p.root / "Home", self.p.logs]
        with (p.root / "Home/sign-in").open("w") as f:
            f.write(SECRET)
        changed = {str(p.wine / x) for x in session.MODULES.values()} | {str(p.marker)}
        def rest():  # Replacing a file changes the time of its folder in Wine, and the renames below that of the home folder.
            return {k: v for k, v in snapshot(self.top).items() if k not in changed
                    and (not stat.S_ISDIR(v[0]) or not (k in (str(p.root), str(self.home)) or k.startswith(str(p.wine))))}
        before, listed = rest(), {str(x) for x, _ in session.listing(p.wine, links=True)}
        aside = self.home / "Elsewhere"
        numbers = lambda: {os.lstat(p.wine / x).st_ino for x in session.MODULES.values()}
        for back, build in ((False, self.second), (True, self.first)):
            files = numbers()
            # Nobody can look into these folders now, and the installed profile and app are not even there.
            for path in private:
                path.chmod(0)
            os.rename(self.source, aside)
            os.rename(self.home / "Applications", self.home / "Apps")
            try:
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    session.main(["switch", "--build", str(build)], self.home)
            finally:
                os.rename(aside, self.source)
                os.rename(self.home / "Apps", self.home / "Applications")
                for path in private:
                    path.chmod(0o700)
            self.assertIn("Renderer build now " + self.id[self.second if back else self.first], out.getvalue())
            self.assertIn("Renderer build next " + self.id[build], out.getvalue())
            self.assertIs(self.held_build(), build)
            self.assertFalse(files & numbers())
            self.assertEqual({k: v[:5] + v[6:] for k, v in rest().items()}, {k: v[:5] + v[6:] for k, v in before.items()})  # chmod changes ctime
            self.assertEqual({str(x) for x, _ in session.listing(p.wine, links=True)}, listed)
            self.assertEqual({stat.S_IMODE(os.lstat(p.wine / x).st_mode) for x in session.MODULES.values()}, {0o700})
            self.assertEqual(set(json.loads(p.marker.read_bytes())), {"format", "id", "ino", "state", "modules"})
        self.assertEqual(p.marker.read_bytes(), self.marker)
        self.assertEqual(self.tools, [["/usr/bin/tmutil", "addexclusion", str(p.root)]])

    def test_a_launch_uses_and_names_the_new_build(self):
        self.works_with(self.first)
        self.assertIn("Nothing was changed", self.switch(self.second, "--dry-run"))
        self.works_with(self.first)
        self.switch(self.second)
        # The prefix keeps the first build's DLLs, as a real one does.
        self.assertEqual((self.p.drive / "windows/system32/d3d12.dll").read_bytes(), (self.first / "obj/src/d3d12/d3d12.dll").read_bytes())
        self.works_with(self.second)
        def report(name):
            with mock.patch.object(session.subprocess, "run", mock.Mock(return_value=mock.Mock(returncode=0))):
                return self.run_tool("report", *name).splitlines()[1]
        self.assertEqual(report([]), "Renderer build " + self.id[self.second])
        self.switch(self.first)
        self.assertEqual(report([]), f"Renderer build {self.id[self.second]}. The copy now has {self.id[self.first]}.")
        self.works_with(self.first)
        self.assertEqual(report([]), "Renderer build " + self.id[self.first])
        log = self.p.logs / "Game.log"
        log.write_text(log.read_text().replace("driver=", "drive="))
        self.assertIn("Renderer build unknown", report([]))

    def test_wine_must_load_the_engines_file(self):
        self.switch(self.second)
        installed, engine = self.p.drive / "windows/system32/d3d12.dll", self.p.wine / "lib/wine/x86_64-windows/d3d12.dll"
        for path, data in ((installed, pe(b"native")), (installed, b"other"), (installed, pe(b"", b"Wine placeholder DLL")), (engine, pe(b"", b"Wine builtin DLL"))):
            real = path.read_bytes()
            path.write_bytes(data)
            self.refused("Wine would not load|Changed module", "record", "idle")
            path.write_bytes(real)
        self.works_with(self.second)

    def test_dry_run_changes_nothing(self):
        before = snapshot(self.top)
        out = self.switch(self.second, "--dry-run")
        self.assertEqual(snapshot(self.top), before)
        for build in self.id.values():
            self.assertIn(build, out)

    def test_refusals(self):
        p = self.p
        self.running = ["/x/wineserver"]
        self.switch_refused("Still running")
        self.running = []
        for name, path in (("lsass.exe", f"{p.wine}/lib/wine/x86_64-unix/wine"), ("overlay", f"{p.wine}/x"), ("steam.exe", "/Applications/Other"),
                           ("wine", "/Applications/Other/bin/wine"), ("wine64-preloader", "/opt/wine/bin/wine64-preloader")):
            self.programs = lambda: [("finder", "/System/Finder"), (name, path)]
            self.switch_refused("Close every Wine program first. Still running: " + name)
        self.programs = lambda: [("winery", "/Applications/Winery")]
        with session.held(p.root, session.fcntl.LOCK_EX):
            self.switch_refused("In use")
        inside = p.root / "Home/build"
        shutil.copytree(self.second, inside)
        self.switch_refused("outside the copy", inside)
        shutil.rmtree(inside)
        (self.top / "linked").symlink_to(self.second)
        self.switch_refused("Linked", self.top / "linked")
        self.switch_refused("Missing", self.top / "nothing")
        for args, message in ((dict(names=["DXMT_LAB_TILES"]), "does not know"), (dict(mark=b""), "Not marked as a Wine module")):
            self.make_build(**args)
            self.switch_refused(message)
        self.make_build(text=" second")
        (self.second / "winemetal.so").write_bytes(b"rebuilt")
        self.switch_refused("Changed since it was built")
        self.make_build(text=" second")
        module = p.wine / "lib/wine/x86_64-unix/winemetal.so"
        for path, make in ((module, lambda x: x.symlink_to(self.top / "saved")), (module, lambda x: os.link(self.top / "saved", x)), (module, None),
                           (module.parent, lambda x: x.symlink_to(self.top / "saved")), (p.wine, lambda x: x.symlink_to(self.top / "saved")),
                           (p.wine / session.STAGE, lambda x: x.symlink_to(self.source))):
            there = os.path.lexists(path)
            if there:
                os.rename(path, self.top / "saved")
            if make:
                make(path)
            self.switch_refused("Linked|Hard-linked|Missing")
            if make:
                path.unlink()
            if there:
                os.rename(self.top / "saved", path)
        (p.wine / session.STAGE).mkdir()
        (p.wine / session.STAGE / "mine").write_text("mine")
        self.switch_refused("Not made by this tool")
        shutil.rmtree(p.wine / session.STAGE)
        for state in ("incomplete", "removing", "other"):
            p.marker.write_text(json.dumps(dict(json.loads(self.marker), state=state)))
            self.switch_refused("incomplete|not made by this tool")
        p.marker.write_bytes(self.marker)
        self.switch(self.second)
        self.run_tool("remove")
        self.switch_refused("Nothing is prepared")

    def killed(self, step, build):
        """Run switch in a child process that dies before file operation number step, without any cleanup. True if it got that far."""
        left, real = [step], {}
        calls = [(os, n) for n in ("mkdir", "unlink", "rmdir", "replace", "open", "chmod", "fsync")] + [(shutil, "copyfile")]
        real = {n: getattr(m, n) for m, n in calls}
        def dies(name):
            def call(*a, **k):
                left[0] -= 1
                if left[0] < 0:
                    if name == "copyfile":  # Half a file is there.
                        Path(a[1]).write_bytes(Path(a[0]).read_bytes()[:50])
                    os._exit(9)
                return real[name](*a, **k)
            return call
        child = os.fork()
        if not child:
            try:
                for module, name in calls:
                    setattr(module, name, dies(name))
                with contextlib.redirect_stdout(io.StringIO()):
                    session.main(["switch", "--build", str(build)], self.home)
                os._exit(0)
            finally:
                os._exit(1)
        code = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
        self.assertIn(code, (0, 9))
        return code == 9

    def test_death_at_any_point_leaves_one_build_or_a_copy_that_record_refuses(self):
        seen, step = {"old": 0, "refused": 0, "new": 0}, 0
        kept = {str(k): v for k, v in snapshot(self.p.root / "Prefix").items()}
        while self.killed(step, self.second):
            with self.subTest(step=step):
                state = session.read_marker(self.p)["state"]
                if state == "switching":
                    seen["refused"] += 1
                    for args in (["record", "idle"], ["record", "idle", "--dry-run"], ["report"]):
                        self.refused("interrupted. Run switch again", *args)
                    self.assertIn("mixed", self.switch(self.second, "--dry-run"))
                    # Either build finishes it, also after dying once more on the way.
                    build = self.second if step % 2 else self.first
                    self.killed(step % 11, build)
                    self.switch(build)
                    self.works_with(build)
                else:
                    self.assertEqual(state, "ready")
                    seen["new" if self.held_build() is self.second else "old"] += 1
                    self.assertIsNotNone(self.held_build())
                    self.works_with(self.held_build())
                self.switch(self.first)
                self.works_with(self.first)
                self.assertEqual(self.p.marker.read_bytes(), self.marker)
                self.assertFalse((self.p.wine / session.STAGE).exists())
            step += 1
        self.works_with(self.second)
        self.assertGreaterEqual(step, 25)
        self.assertGreaterEqual(min(seen["old"], seen["refused"]), 6, seen)
        self.assertEqual({str(k): v for k, v in snapshot(self.p.root / "Prefix").items()}, kept)

    def test_a_full_disk_and_a_changing_build_keep_the_old_one(self):
        real = shutil.copyfile
        def full(a, b):
            Path(b).write_bytes(b"half")
            raise OSError(session.errno.ENOSPC, "No space left on device")
        def other(a, b):
            real(a, b)
            Path(b).write_bytes(b"another build finished meanwhile")
        for bad, message in ((full, "No space"), (other, "Changed while it was copied")):
            with mock.patch.object(session.shutil, "copyfile", bad):
                self.refused(message, "switch", "--build", self.second)
            self.works_with(self.first)
        self.switch(self.second)
        self.works_with(self.second)

    def test_an_interrupted_copy_can_be_removed(self):
        self.run_tool("record", "idle")
        for step in range(100):
            self.killed(step, self.second)
            if session.read_marker(self.p)["state"] == "switching":
                break
        self.run_tool("remove")
        self.assertFalse(self.p.root.exists())
        self.assertEqual(len(list(self.p.kept.rglob("Passes-*"))), 1)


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
                         ["Game.log", "Memory-idle-20270101-000001.txt", "Passes-idle-20270101-000001.bin", "Stalls-idle-20270101-000001.bin"])
        self.refused("Nothing to remove", "remove")
        self.prepare()
        self.run_tool("remove")
        self.assertEqual(len(list(self.keep.iterdir())), 4)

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
        for change in (dict(format="other"), dict(id="../../x"), dict(id=5), dict(state="x"), dict(modules={}), dict(extra=1), dict(ino=1)):
            p.marker.write_text(json.dumps(dict(self.mark, **change)))
            self.refused("not made by this tool", "remove")
        real = os.stat  # The right inode, but on another volume than the home folder.
        with mock.patch.object(os, "stat", lambda path, *a, **k: moved(real(path, *a, **k)) if path == p.home else real(path, *a, **k)):
            p.marker.write_text(text)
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

    def test_mounts_and_other_owners_are_refused_and_kept(self):
        real, place = os.lstat, self.p.root / "Home/Desktop"
        (place / "mine").write_text("mine")
        for change in (moved, foreign):
            def lstat(path, *a, **k):
                info = real(path, *a, **k)
                return change(info) if os.path.basename(path) == "mine" else info
            with mock.patch.object(os, "lstat", lstat):
                for args in (("remove", "--dry-run"), ("remove",)):
                    self.refused("Foreign or mounted", *args)
            self.assertEqual((place / "mine").read_text(), "mine")
            self.assertTrue((self.p.client / "Content.ggpk").exists())

    def test_screenshots_are_kept_and_the_rest_is_named(self):
        for name, data in (("Home/Documents/My Games/Path of Exile 2/Screenshots/Shot_2027-01-01 12.00 (1).png", "one"),
                           ("Home/Documents/My Games/Path of Exile 2/Screenshots/notes.txt", "text"),
                           (f"Prefix/drive_c/{session.GAME}/Screenshots/second.JPG", "two"),
                           (f"Prefix/drive_c/{session.GAME}/Screenshots/shot_2027-01-01 12.00 (1).PNG", "same name to this disk")):
            path = self.p.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(data)
        shown = self.run_tool("remove", "--dry-run")
        self.assertIn("Screenshots/Shot_2027", shown)
        out = self.run_tool("remove")
        self.assertIn(shown.replace("Dry run. Nothing was removed.\n", ""), out)
        self.assertEqual({x.name: x.read_text() for x in (self.keep / "Screenshots").iterdir()},
                         {"Shot_2027-01-01 12.00 (1).png": "one", "second.JPG": "two"})
        deleted = [x for x in out.splitlines() if x.startswith("Deletes")]
        self.assertTrue(any(x.endswith("Screenshots/notes.txt") for x in deleted))
        self.assertTrue(any(x.endswith("(1).PNG") for x in deleted))
        self.assertFalse(any(x.endswith("(1).PNG") for x in out.splitlines() if x.startswith("Keeps")))

    def test_a_linked_screenshot_folder_is_refused(self):
        outside = self.top / "outside"
        outside.mkdir()
        (outside / "private.png").write_text("mine")
        (self.p.root / session.SHOTS[0]).symlink_to(outside)
        self.refused("Linked", "remove")
        self.assertEqual((outside / "private.png").read_text(), "mine")

    def test_finder_writes_its_file_at_the_last_moment(self):
        real = os.rmdir
        for times in (1, 2, 9):
            left = [times]
            def rmdir(path, *a, **k):
                if Path(path) == self.p.root and left[0]:
                    left[0] -= 1
                    (self.p.root / ".DS_Store").write_text("x")
                return real(path, *a, **k)
            with mock.patch.object(session.os, "rmdir", rmdir):
                if times < 3:
                    self.run_tool("remove")
                else:
                    self.refused("not empty", "remove")
            if times > 2:
                self.assertEqual(os.listdir(self.p.root), [".DS_Store"])
                self.run_tool("remove")
            self.assertFalse(self.p.root.exists())
            self.prepare()

    def test_preferences_are_named_and_never_touched(self):
        out = self.run_tool("remove", "--dry-run")
        self.assertNotIn("Leaves", out)
        self.run_tool("remove")
        game = self.home / session.PREFERENCES[0]
        for exists in (False, True):
            if exists:
                game.parent.mkdir()
                game.write_text(SECRET)
            out = self.prepare("--dry-run")
            self.assertEqual(out.count("(not there)"), 2 - exists)
            self.assertIn(f"{game}  ({'there since' if exists else 'not there'}", out)
        self.prepare()
        self.assertIn(f"Leaves {game}  (there since", self.run_tool("remove"))
        self.assertEqual(game.read_text(), SECRET)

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
        for name, target, counts in (("rename", session.os, range(4)), ("rmtree", session.shutil, range(5)),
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
                    self.assertEqual(len(list(self.keep.iterdir())), 4)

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
