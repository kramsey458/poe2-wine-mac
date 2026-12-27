"""Run with python3 -IB test_upgrade.py. Synthetic local data only."""
import fcntl
import json
import os
from pathlib import Path
import shutil
import sys
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import upgrade as u

WINE = {"tree": "synthetic-grid", "wine": "test", "wow64": False, "files": {"host": "a" * 64}}
NAMES = ("dxgi.dll", "d3d12.dll", "winemetal.dll", "winemetal.so", "d3d11.dll")
PATHS = [("Wine/lib/wine/x86_64-unix", "winemetal.so")] + [
    (p, n) for p in ("Wine/lib/wine/x86_64-windows", "Prefix/drive_c/windows/system32")
    for n in NAMES[:3]]


def put(p, value):
    p.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    p.write_bytes(value)
    p.chmod(0o600)
    return p


class Cut(BaseException):
    pass


class Fixture:
    def __init__(self, parent):
        d = parent / os.urandom(8).hex()
        d.mkdir(mode=0o700)
        self.root, self.desk = d / "session", d / "desk"
        for p in (self.root, self.desk):
            p.mkdir(mode=0o700)
        put(self.root / "session.lock", b"")
        self.builds = {}
        for tag in ("A", "B"):
            package = d / ("build-" + tag)
            package.mkdir(mode=0o700)
            files = {name: (tag + "-" + name).encode() for name in NAMES}
            for name, data in files.items():
                dest = package / "driver"
                if name.endswith(".dll"):
                    dest = dest / "obj/src" / name[:-4]
                put(dest / name, data)
            recipe = dict(format="local-dxmt-2", dxmt="d"*40, directx="a"*40, inputs=u.sha(tag.encode()))
            raw = u.encode(dict(recipe, wine=WINE, dxc="f"*64, cases=["draw","companion","dxil"],
                                sha256={name: u.sha(data) for name, data in files.items()}))
            put(package / u.STAMP, raw)
            self.builds[tag] = (package, u.sha(raw), u.sha(u.encode(recipe)), raw, files)
        self.idle, self.manifest = True, WINE
        self.selected = self.builds["A"][1:3]
        for folder, name in PATHS:
            put(self.root / folder / name, self.builds["A"][4][name])
        put(self.root / u.STAMP, self.builds["A"][3])
        self.record = self.desk / u.record_name(self.root)

    def publish(self, recipe, root, digest):
        if root != self.root:
            raise AssertionError("wrong session")
        self.selected = digest, recipe

    def verify(self, path, digest):
        package, wanted, _, raw, _ = self.builds["B"]
        if path != package / u.STAMP or digest != wanted or path.read_bytes() != raw:
            raise ValueError("candidate recipe mismatch")
        return json.loads(raw)

    def run(self, action, **changes):
        options = dict(attest=lambda root: (self.manifest, self.idle), publish=self.publish,
                       verify_current=self.verify)
        if action in ("register", "update"):
            package, digest, key, _, _ = self.builds["A" if action == "register" else "B"]
            options.update(package_path=package, trusted=digest, approved_recipe=key)
        options.update(changes)
        return u.transact(self.desk, self.root, action, **options)

    def matches(self, tag):
        _, digest, key, raw, files = self.builds[tag]
        return (self.selected == (digest, key) and self.record.exists()
                and json.loads(self.record.read_bytes())["pending"] is None
                and (self.root / u.STAMP).read_bytes() == raw
                and all((self.root / folder / name).read_bytes() == files[name] for folder, name in PATHS))


class Tests(unittest.TestCase):
    def setUp(self):
        self.parent = HERE / ("fixture-" + os.urandom(12).hex())
        self.parent.mkdir(mode=0o700)
        self.addCleanup(shutil.rmtree, self.parent)

    def test_register_update_restore(self):
        f = Fixture(self.parent)
        protected = {"Home", "Prefix/system.reg", "Prefix/drive_c/users",
                     "Prefix/drive_c/windows/system32/d3d11.dll"}
        for name in protected:
            (f.root / name).symlink_to("do-not-follow")
        with self.assertRaises(ValueError):
            f.run("register", approved_recipe="0"*64)
        self.assertFalse(f.record.exists())
        f.run("register")
        with self.assertRaises(ValueError):
            f.run("register")
        for action, tag in (("update","B"), ("restore","A"), ("restore","B"), ("recover","B")):
            f.run(action)
            self.assertTrue(f.matches(tag))
        self.assertTrue(all(os.readlink(f.root / name) == "do-not-follow" for name in protected))

    def cut(self, f, action, at):
        real = u.replace
        events = []
        def interrupt(*args, **kwargs):
            real(*args, **kwargs)
            events.append(args[2])
            if len(events) == at:
                raise Cut
        with patch.object(u, "replace", interrupt), self.assertRaises(Cut):
            f.run(action)

    def test_all_durable_cuts(self):
        # Model interruption immediately after each atomic replacement.
        # Keep fsync in the other tests. This matrix tests ordering only.
        with patch.object(u.os, "fsync", os.fstat):
            for action, before, after in (("update","A","B"), ("restore","B","A")):
                for cut in range(1, 13):
                    with self.subTest(action=action, cut=cut):
                        f = Fixture(self.parent)
                        f.run("register")
                        if action == "restore":
                            f.run("update")
                        self.cut(f, action, cut)
                        if 2 <= cut <= 10:
                            self.assertEqual((f.root / u.STAMP).read_bytes(), u.INHIBIT)
                        if cut < 12:
                            with self.assertRaises(ValueError):
                                f.run("update")
                            self.cut(f, "recover", 1)
                        f.run("recover")
                        self.assertTrue(f.matches(before if cut < 10 else after))

    def test_no_unverified_switch(self):
        f = Fixture(self.parent)
        f.run("register")
        for opts in (dict(trusted="0"*64), dict(verify_current=None),
                     dict(attest=lambda root: (WINE, False)),
                     dict(attest=lambda root: (dict(WINE, wine="changed"), True))):
            with self.assertRaises(ValueError):
                f.run("update", **opts)
            self.assertTrue(f.matches("A"))
        with (f.root / "session.lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError):
                f.run("update")
        put(f.builds["B"][0] / "driver/obj/src/d3d11/d3d11.dll", b"untested")
        with self.assertRaises(ValueError):
            f.run("update")
        self.assertTrue(f.matches("A"))

    def test_recovery_uses_only_active_package(self):
        f = Fixture(self.parent)
        f.run("register")
        self.cut(f, "update", 7)
        f.builds["B"][0].rename(self.parent / "unavailable")
        f.run("recover")
        self.assertTrue(f.matches("A"))

    def test_failed_selection_stays_inhibited(self):
        f = Fixture(self.parent)
        f.run("register")
        def fail(*args):
            raise OSError("simulated approval interruption")
        with self.assertRaises(OSError):
            f.run("update", publish=fail)
        self.assertEqual((f.root / u.STAMP).read_bytes(), u.INHIBIT)
        f.run("recover")
        self.assertTrue(f.matches("B"))

    def test_corrupt_record_and_replaced_lock_refused(self):
        f = Fixture(self.parent)
        f.run("register")
        raw = f.record.read_bytes()
        for pending in ({}, {"stamp": "0"*64, "files": {}}):
            put(f.record, u.encode(dict(json.loads(raw), pending=pending)))
            with self.assertRaises(ValueError):
                f.run("recover")
        put(f.record, raw)
        (f.root / "session.lock").rename(f.desk / "old-lock")
        put(f.root / "session.lock", b"")
        with self.assertRaises(ValueError):
            f.run("update")
        self.assertTrue(f.matches("A"))

    def test_checkout_drift_before_commit_recovers_previous(self):
        f = Fixture(self.parent)
        f.run("register")
        def changed(path, digest):
            if (f.root / u.STAMP).read_bytes() == u.INHIBIT:
                raise ValueError("checkout changed")
            return f.verify(path, digest)
        with self.assertRaisesRegex(ValueError, "checkout changed"):
            f.run("update", verify_current=changed)
        self.assertEqual((f.root / u.STAMP).read_bytes(), u.INHIBIT)
        f.run("recover")
        self.assertTrue(f.matches("A"))

    def test_missing_active_package_and_unrecognized_mixed_bytes(self):
        f = Fixture(self.parent)
        f.run("register")
        self.cut(f, "update", 4)
        package = f.builds["A"][0]
        parked = package.rename(self.parent / "unavailable")
        with self.assertRaises(OSError):
            f.run("recover")
        parked.rename(package)
        put(f.root / PATHS[0][0] / PATHS[0][1], b"not approved")
        with self.assertRaises(ValueError):
            f.run("recover")
        self.assertEqual((f.root / u.STAMP).read_bytes(), u.INHIBIT)

    def test_changed_directory_during_attestation(self):
        f = Fixture(self.parent)
        f.run("register")
        def redirect(root):
            p = root / PATHS[0][0]
            p.rename(f.desk / "unlinked")
            p.mkdir(mode=0o700)
            return WINE, True
        with self.assertRaises(ValueError):
            f.run("update", attest=redirect)
        self.assertIsNone(json.loads(f.record.read_bytes())["pending"])

    def test_reject_links_or_unknown_bytes(self):
        for how in ("symlink", "hardlink", "unknown", "ancestor"):
            f = Fixture(self.parent)
            f.run("register")
            dest = f.root / PATHS[-1][0] / PATHS[-1][1]
            sentinel = put(f.desk / "sentinel", dest.read_bytes())
            if how == "ancestor":
                real = dest.parent.rename(f.desk / "elsewhere")
                dest.parent.symlink_to(real)
            else:
                dest.unlink()
                if how == "symlink":
                    dest.symlink_to(sentinel)
                elif how == "hardlink":
                    os.link(sentinel, dest)
                else:
                    put(dest, b"unrelated")
            with self.assertRaises((ValueError, OSError)):
                f.run("update")
            self.assertEqual(sentinel.read_bytes(), f.builds["A"][4][dest.name])
            self.assertIsNone(json.loads(f.record.read_bytes())["pending"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
