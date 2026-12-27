"""Exercise the real transaction and slot code on disposable, inert fixtures."""
from contextlib import ExitStack
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import controller as c
from test_upgrade import Cut, Fixture, put

desk, play, u = c.desk, c.play, c.upgrade


class Adapter(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        enter = stack.enter_context
        enter(patch.object(subprocess, "Popen", side_effect=AssertionError("no child processes")))
        for api, name in ((play, "profile_files"), (play, "launch"), (play, "prepare"),
                          (play.client, "identify"), (play.client, "import_client")):
            enter(patch.object(api, name, side_effect=AssertionError("profile access")))
        self.host = enter(patch.object(play.receipt, "verify_host"))
        self.wait = enter(patch.object(play, "wait_idle", side_effect=self.idle))
        parent = Path(enter(tempfile.TemporaryDirectory(dir=HERE, prefix="mock lab ")))
        self.f = Fixture(parent)
        self.root, self.desk = self.f.root, self.f.desk
        self.other = desk.entry(str(parent / "other"), "b"*64)
        self.extra = desk.entry(str(parent / "extra"), "c"*64)
        for forbidden in ("Home", "Prefix/system.reg", "Prefix/drive_c/users",
                          "Prefix/drive_c/windows/system32/d3d11.dll"):
            (self.root / forbidden).symlink_to("never-read")
        receipt = play.receipt
        engine = self.root / "Wine"
        for path in (*receipt.RUNTIME, receipt.GAME_APP + "/Contents/Info.plist",
                     receipt.GAME_APP + "/Contents/MacOS/wine", "lib/wine/x86_64-unix/dnsapi.so",
                     "lib/wine/x86_64-windows/dnsapi.dll"):
            put(engine / path, ("fixture:" + path).encode())
        (engine / "bin/wineserver").chmod(0o700)
        self.manifest = receipt.manifest(engine, receipt.LAB_GRID_TREE)
        self.old = dict(format="local-dxmt-2", dxmt="f9bff574266e135291e00099de2268738b1f72ce",
                        directx="9df86f2341616ef1888ae59919feaa6d4fad693d",
                        inputs="e2b5f4a663627c2877bfac33ce0a4c9fd91dbada8492a3cb4b06f71c9f20d258")
        self.new = dict(play.recipe(), inputs=u.sha(b"reviewed synthetic next release"))
        self.assertEqual(u.sha(play.encode(self.old)), c.LEGACY)
        self.assertEqual(desk.key(), c.recipe_key())
        # Keep every real recipe input byte-identical. Model a future checkout in memory.
        self.recipe = enter(patch.object(play, "recipe", return_value=self.new))
        self.package("A", self.old)
        self.package("B", self.new)
        self.save("A", [self.entry("A"), self.other])
        self.save("B", [self.other, self.extra])

    def idle(self, root, env, timeout):
        self.assertEqual(root, self.root)
        self.assertEqual(timeout, 10)
        self.assertEqual(env["WINESERVER"], str(root / "Wine/bin/wineserver"))
        self.assertEqual(env["WINEPREFIX"], str(root / "Prefix"))
        self.assertEqual(Path(env["HOME"]).parent, self.desk)
        self.assertEqual(env["HOME"], env["CFFIXED_USER_HOME"])
        self.assertNotIn("WINELOADER", env)
        self.assertNotIn("DYLD_INSERT_LIBRARIES", env)

    def package(self, tag, recipe):
        package, _, _, _, files = self.f.builds[tag]
        data = dict(play.stamp(self.manifest, {k: u.sha(v) for k, v in files.items()}), **recipe)
        raw = play.encode(data)
        put(package / u.STAMP, raw)
        self.f.builds[tag] = package, u.sha(raw), u.sha(play.encode(recipe)), raw, files
        if tag == "A":
            put(self.root / u.STAMP, raw)

    def path(self, tag):
        return self.desk / (self.f.builds[tag][2] + ".json")

    def entry(self, tag):
        return desk.entry(str(self.root), self.f.builds[tag][1])

    def save(self, tag, slots):
        desk.save(self.path(tag), slots)

    def call(self, action, tag=None, locked=False):
        argv = [action, "--profile", str(self.root)]
        if tag:
            package, sha, *_ = self.f.builds[tag]
            argv += ["--build", str(package), "--source-sha256", sha]
        invoke = c.dispatch_locked if locked else c.dispatch
        return invoke(self.desk, c.parse(argv))

    def check_active(self, tag):
        self.f.selected = self.f.builds[tag][1:3]
        self.assertTrue(self.f.matches(tag))
        self.assertEqual(desk.read(self.path(tag))[0], self.entry(tag))
        self.assertFalse(list(self.desk.glob(".idle-*")))

    def test_current_and_reviewed_predecessor(self):
        with desk.locked(self.desk):
            self.call("register", "A", locked=True)
        self.check_active("A")
        self.call("update", "B")
        self.check_active("B")
        self.assertEqual(desk.read(self.path("B")), [self.entry("B"), self.other])
        self.call("restore")
        self.check_active("A")
        self.assertEqual(desk.read(self.path("A")), [self.entry("A"), self.other])
        self.call("restore")
        self.check_active("B")
        self.assertTrue(self.host.called and self.wait.called)

    def test_original_grid_can_refresh_and_restore(self):
        self.manifest = dict(self.manifest, tree=play.receipt.BASE_GRID_TREE)
        for tag, recipe in (("A", self.old), ("B", self.new)):
            self.package(tag, recipe)
        self.save("A", [self.entry("A"), self.other])
        self.call("register", "A")
        self.call("update", "B")
        self.check_active("B")
        self.call("restore")
        self.check_active("A")

    def test_no_grid_switch_via_renderer_update(self):
        self.call("register", "A")
        self.manifest = dict(self.manifest, tree=play.receipt.BASE_GRID_TREE)
        self.package("B", self.new)
        with self.assertRaisesRegex(ValueError, "cannot change Wine"):
            self.call("update", "B")
        self.check_active("A")

    def test_same_recipe_preserves_other_profile(self):
        self.recipe.return_value = self.old
        self.package("B", self.old)
        self.call("register", "A")
        for action, tag in (("update","B"), ("restore","A")):
            self.call(action, tag if action == "update" else None)
            self.check_active(tag)
            self.assertEqual(desk.read(self.path(tag)), [self.entry(tag), self.other])

    def test_reject_unknown_legacy_even_with_matching_desk_entry(self):
        self.package("A", dict(self.old, inputs="e"*64))
        self.save("A", [self.entry("A")])
        # Even a misplaced entry under the approved key cannot change the package key.
        desk.save(self.desk / (c.LEGACY + ".json"), [self.entry("A")])
        with self.assertRaises(ValueError):
            self.call("register", "A")
        self.wait.assert_not_called()
        self.assertFalse(self.f.record.exists())

    def test_no_approval_no_registration(self):
        self.save("A", [self.other])
        with self.assertRaises(ValueError):
            self.call("register", "A")
        self.wait.assert_not_called()
        self.assertFalse(self.f.record.exists())

    def test_lost_legacy_approval_cannot_be_replaced_by_a_package(self):
        self.call("register", "A")
        self.call("update", "B")
        self.save("A", [self.other])
        with self.assertRaisesRegex(ValueError, "retained Desk approval"):
            self.call("restore")
        self.check_active("B")

    def test_only_current_build_can_update(self):
        self.call("register", "A")
        self.package("B", self.old)
        with self.assertRaisesRegex(ValueError, "stale renderer recipe"):
            self.call("update", "B")
        self.check_active("A")

    def test_busy_and_signature_rejection(self):
        self.call("register", "A")
        with desk.locked(self.desk), self.assertRaises(ValueError):
            self.call("update", "B")
        self.wait.side_effect = subprocess.TimeoutExpired("mock wait", 10)
        with self.assertRaises(subprocess.TimeoutExpired):
            self.call("update", "B")
        self.check_active("A")
        self.wait.reset_mock()
        self.host.side_effect = ValueError("mock unsigned")
        with self.assertRaisesRegex(ValueError, "mock unsigned"):
            self.call("update", "B")
        self.wait.assert_not_called()
        self.check_active("A")

    def test_runtime_drift_rejected_before_server_wait(self):
        self.call("register", "A")
        self.wait.reset_mock()
        put(self.root / "Wine/bin/wineserver", b"changed").chmod(0o700)
        with self.assertRaises(ValueError):
            self.call("update", "B")
        self.wait.assert_not_called()
        self.check_active("A")

    def test_approval_save_interrupted_after_commit(self):
        self.call("register", "A")
        original = desk.save
        def cut(path, slots):
            original(path, slots)
            if path == self.path("B"):
                raise Cut()
        with patch.object(desk, "save", cut), self.assertRaises(Cut):
            self.call("update", "B")
        self.assertEqual((self.root / u.STAMP).read_bytes(), u.INHIBIT)
        self.call("recover")
        self.check_active("B")
        self.assertEqual(desk.read(self.path("B")), [self.entry("B"), self.other])

    def test_interrupted_before_install_has_no_second_inhibition(self):
        self.call("register", "A")
        original = desk.save
        def cut(path, slots):
            original(path, slots)
            if path.name == desk.PENDING:
                raise Cut()
        with patch.object(desk, "save", cut), self.assertRaises(Cut):
            self.call("update", "B")
        self.check_active("A")
        with patch.object(u, "replace", side_effect=AssertionError("unnecessary reinstall")):
            self.call("recover")
        self.check_active("A")
        self.assertFalse((self.desk / desk.PENDING).exists())

    def test_invalid_destination_fails_before_commit(self):
        self.call("register", "A")
        self.path("B").write_bytes(b"{")
        with self.assertRaises(ValueError):
            self.call("update", "B")
        self.check_active("A")
        self.assertFalse((self.desk / desk.PENDING).exists())

    def test_keep_original_after_multiple_updates(self):
        self.call("register", "A")
        self.call("update", "B")
        self.f.builds["B"][0].rename(self.desk / "moved-B")
        self.f.builds["A"][0].rename(self.desk / "moved-A")
        self.call("original")
        self.check_active("A")
        self.call("restore")
        self.check_active("B")

    def test_checkout_change_rollback_before_commit(self):
        self.call("register", "A")
        original = u.replace
        def change(*args, **kwargs):
            original(*args, **kwargs)
            if args[2] == "dxgi.dll":
                self.recipe.return_value = dict(self.new, inputs="f"*64)
        with patch.object(u, "replace", change), self.assertRaises(ValueError):
            self.call("update", "B")
        self.assertEqual((self.root / u.STAMP).read_bytes(), u.INHIBIT)
        self.recipe.return_value = self.new
        self.call("recover")
        self.check_active("A")

    def test_package_drift_and_bad_recovery_record(self):
        self.call("register", "A")
        put(self.f.builds["B"][0] / "driver/winemetal.so", b"drift")
        with self.assertRaises(ValueError):
            self.call("update", "B")
        self.check_active("A")
        data = json.loads(self.f.record.read_bytes())
        data["active"]["digest"] = "0"*64
        put(self.f.record, u.encode(data))
        with self.assertRaises(ValueError):
            self.call("recover")
        self.assertEqual((self.root / u.STAMP).read_bytes(), self.f.builds["A"][3])


if __name__ == "__main__":
    unittest.main(verbosity=2)
