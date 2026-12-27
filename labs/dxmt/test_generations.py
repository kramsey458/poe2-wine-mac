"""Offline verification of keep_package. Uses only generated files under this folder."""
from contextlib import ExitStack
import errno
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
if "--inline" in sys.argv:
    sys.argv.remove("--inline")
    import upgrade as g
    u = g
else:
    import generations as g
    u = g.u


class Cut(BaseException):
    pass


def output(package, name):
    driver = package / "driver"
    return driver / name if name == u.SO else driver / "obj/src" / name[:-4] / name


def build(path, tag=b"A", big=False):
    path.mkdir(mode=0o700)
    files = {}
    for n in u.BUILT:
        data = tag + n.encode() + (b"q" * (2**21 + 3) if big and n == u.SO else b"")
        p = output(path, n)
        p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        p.write_bytes(data)
        files[n] = u.sha(data)
    wine = dict(wine="fixture", tree="tree", wow64=False, files={"host":"c"*64})
    stamp = u.encode(dict(format="local-dxmt-2", dxmt="a"*40, directx="b"*40, inputs="e"*64,
                          sha256=files, wine=wine, cases=["draw","companion","dxil"], dxc="f"*64))
    (path / u.STAMP).write_bytes(stamp)
    (path / "unused-build-log").write_bytes(b"excluded")
    return u.sha(stamp)


class Store(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=HERE)
        self.addCleanup(temp.cleanup)
        self.lab = Path(temp.name)
        self.addCleanup(self.unlock)
        self.desk = self.lab / "desk"
        trial = self.desk / "trial"
        trial.mkdir(mode=0o700, parents=True)
        self.root = trial / "session"
        self.root.mkdir(mode=0o700)
        self.package = trial / "driver-build"
        self.trusted = build(self.package)
        self.store = self.desk / g._STORE
        self.final = self.store / self.trusted

    def unlock(self):
        for folder, _, _ in os.walk(self.lab, followlinks=False):
            os.chmod(folder, 0o700)

    def keep(self, **overrides):
        args = dict(folder=self.desk, root=self.root, package_path=self.package, trusted=self.trusted)
        return g.keep_package(**dict(args, **overrides))

    def verify(self, package, digest):
        with ExitStack() as stack:
            raw, data, key, fds = u.package(stack, self.root, dict(path=str(package), digest=digest))
            self.assertEqual(u.sha(raw), digest)
            self.assertEqual(set(fds), set(u.BUILT))
        objects = {p for p in package.rglob("*") if p.is_file()}
        self.assertEqual(objects, {package / u.STAMP, *(output(package, n) for n in u.BUILT)})
        for path in (package, *package.rglob("*")):
            self.assertEqual(stat.S_IMODE(path.lstat().st_mode), 0o500 if path.is_dir() else 0o400)
        self.assertFalse(list(self.root.iterdir()))

    def test_layout_reuse_and_two_releases(self):
        def originals():
            return {p:(p.stat().st_ino, p.stat().st_mtime_ns, p.read_bytes())
                    for p in self.package.rglob("*") if p.is_file()}
        before = originals()
        self.assertEqual(self.keep(), self.final)
        self.verify(self.final, self.trusted)
        self.assertEqual(originals(), before)
        original_id = self.final.stat().st_ino
        self.package.rename(self.lab / "archived")
        with patch.object(g, "_store_file", side_effect=AssertionError("rewrote an existing copy")):
            self.assertEqual(self.keep(), self.final)
        self.assertEqual(original_id, self.final.stat().st_ino)
        second = build(self.package,b"B",big=True)
        self.verify(self.keep(trusted=second), second)
        self.verify(self.final, self.trusted)

    def test_transaction_with_both_build_directories_gone(self):
        a = self.keep()
        self.package.rename(self.lab / "archived-A")
        second = build(self.package, b"B")
        b = self.keep(trusted=second)
        self.package.rename(self.lab / "archived-B")
        raw = (a / u.STAMP).read_bytes()
        data = u.parse(raw)
        key = u.sha(u.encode({k:data[k] for k in u.RECIPE}))
        (self.root / "session.lock").touch(mode=0o600)
        (self.root / u.STAMP).write_bytes(raw)
        paths = [("Wine/lib/wine/x86_64-unix", u.SO)]
        paths.extend((d, n) for n in u.PE for d in ("Wine/lib/wine/x86_64-windows", "Prefix/drive_c/windows/system32"))
        for directory, name in paths:
            target = self.root / directory / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(output(a, name).read_bytes())
        def verify(path, digest):
            self.assertEqual((path,digest),(b / u.STAMP, second))
            self.assertEqual(u.sha(path.read_bytes()),digest)
            return u.parse(path.read_bytes())
        def transaction(action, **kwargs):
            return u.transact(self.desk, self.root, action, attest=lambda root:(data["wine"], True),
                              publish=lambda *unused:None, **kwargs)
        transaction("register", package_path=a, trusted=self.trusted, approved_recipe=key)
        self.assertEqual(transaction("update", package_path=b, trusted=second, verify_current=verify), second)
        self.assertEqual(transaction("restore"), self.trusted)
        self.assertEqual((self.root / u.STAMP).read_bytes(),raw)
        for directory, name in paths:
            self.assertEqual((self.root / directory / name).read_bytes(),output(a, name).read_bytes())

    def test_sync_before_exclusive_promotion(self):
        calls = []
        sync, promote = os.fsync, g._promote_package
        def syncing(fd):
            calls.append(os.fstat(fd).st_ino)
            sync(fd)
        def promoting(parent, tmp, name):
            stage = self.store / tmp
            for path in (stage, *stage.rglob("*")):
                self.assertIn(path.stat().st_ino, calls)
            self.assertIn(self.desk.stat().st_ino, calls)
            self.assertIn(self.store.stat().st_ino, calls)
            calls.clear()
            promote(parent, tmp, name)
        with patch.object(os, "fsync", syncing), patch.object(g, "_promote_package", promoting):
            self.keep()
        self.assertIn(self.store.stat().st_ino, calls)

    def test_source_link_and_companion_checks(self):
        for bad in ("missing", "../x", self.trusted.upper(), "0"*64):
            with self.assertRaises(ValueError):
                self.keep(trusted=bad)
        obj = output(self.package, "d3d11.dll")
        other = obj.rename(self.lab / "other")
        obj.symlink_to(other)
        with self.assertRaises(OSError):
            self.keep()
        obj.unlink()
        os.link(other, obj)
        with self.assertRaises(ValueError):
            self.keep()
        obj.unlink()
        obj.write_bytes(b"new companion")
        with self.assertRaises(ValueError):
            self.keep()
        self.assertFalse(self.store.exists())

    def test_canonical_private_and_separate_directories(self):
        link = self.lab / "linked"
        link.symlink_to(self.package)
        with self.assertRaises(ValueError):
            self.keep(package_path=link)
        self.root.chmod(0o755)
        with self.assertRaises(ValueError):
            self.keep()
        self.root.chmod(0o700)
        for args in (dict(folder=self.root), dict(root=self.desk), dict(folder=self.package)):
            with self.assertRaises(ValueError):
                self.keep(**args)
        self.assertFalse((self.package / g._STORE).exists())
        self.desk.chmod(0o755)
        with self.assertRaises(ValueError):
            self.keep()
        self.assertFalse(self.store.exists())

    def test_filesystem_aliases_are_not_separate_directories(self):
        alias = self.root.with_name("SESSION")
        if not alias.exists():
            self.skipTest("case-sensitive scratch volume")
        self.assertTrue(alias.samefile(self.root))
        with self.assertRaises(ValueError):
            self.keep(folder=alias)
        self.assertFalse(list(self.root.iterdir()))
        store = self.desk / g._STORE.upper()
        store.mkdir(mode=0o700)
        nested = store / "session"
        nested.mkdir(mode=0o700)
        with self.assertRaises(ValueError):
            self.keep(root=nested)
        self.assertEqual(list(store.iterdir()), [nested])
        with self.assertRaises(ValueError):
            self.keep(folder=self.package.with_name("DRIVER-BUILD"))
        self.assertFalse((self.package / g._STORE).exists())

    def test_other_volume_rejected(self):
        fstat = os.fstat
        def foreign(fd):
            s = fstat(fd)
            if os.path.samestat(s, self.root.stat()):
                item = list(s)
                item[stat.ST_DEV] += 1
                return os.stat_result(item)
            return s
        with patch.object(os, "fstat", foreign), self.assertRaisesRegex(ValueError,"one local volume"):
            self.keep()
        self.assertFalse(self.store.exists())

    def test_corrupt_complete_destination_never_repaired(self):
        self.keep()
        obj = output(self.final, "dxgi.dll")
        obj.chmod(0o600)
        obj.write_bytes(b"unexpected")
        obj.chmod(0o400)
        with self.assertRaisesRegex(ValueError,"Build output changed"):
            self.keep()
        self.assertEqual(obj.read_bytes(),b"unexpected")

    def test_partial_directory_and_alias_never_overwritten(self):
        self.store.mkdir(mode=0o700)
        self.final.mkdir(mode=0o500)
        with self.assertRaises(ValueError):
            self.keep()
        self.assertEqual(list(self.final.iterdir()), [])
        self.final.rmdir()
        self.final.symlink_to(self.package)
        with self.assertRaises(OSError):
            self.keep()
        self.assertTrue(self.final.is_symlink())
        self.final.unlink()
        self.store.rmdir()
        self.store.symlink_to(self.root)
        with self.assertRaises(OSError):
            self.keep()
        self.assertFalse(list(self.root.iterdir()))

    def test_extra_destination_file_rejected(self):
        self.keep()
        self.final.chmod(0o700)
        (self.final / "extra").write_bytes(b"retained")
        self.final.chmod(0o500)
        with self.assertRaisesRegex(ValueError, "Unexpected retained directory"):
            self.keep()
        self.assertEqual((self.final / "extra").read_bytes(),b"retained")

    def test_changed_after_source_verification(self):
        original = u.package
        def changed(stack, root, ref):
            result = original(stack, root, ref)
            output(self.package,"winemetal.so").write_bytes(b"different")
            return result
        with patch.object(u, "package", changed), self.assertRaisesRegex(ValueError,"changed during retention"):
            self.keep()
        self.assertEqual(list(self.store.iterdir()),[])

    def test_conflicting_empty_directory_at_promotion(self):
        original = g._promote_package
        def conflict(parent, tmp, name):
            os.mkdir(name, 0o700, dir_fd=parent)
            original(parent, tmp, name)
        with patch.object(g, "_promote_package", conflict), self.assertRaises(FileExistsError):
            self.keep()
        self.assertEqual(list(self.final.iterdir()), [])
        self.assertEqual(list(self.store.iterdir()), [self.final])

    def test_failed_fsync_and_interrupted_stage(self):
        self.store.mkdir(mode=0o700)
        abandoned = self.store / ".stage-before-restart"
        abandoned.mkdir(mode=0o700)
        sync = os.fsync
        def fail(fd):
            if stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError(errno.ENOSPC, "fake disk full")
            sync(fd)
        with patch.object(os, "fsync", fail), self.assertRaises(OSError):
            self.keep()
        with patch.object(g, "_promote_package", side_effect=Cut), self.assertRaises(Cut):
            self.keep()
        self.assertEqual(list(self.store.iterdir()), [abandoned])
        self.verify(self.keep(), self.trusted)
        self.assertTrue(abandoned.exists())

    def test_interruption_between_rename_and_sync_keeps_winner(self):
        promote = g._promote_package
        def cut(parent, tmp, name):
            promote(parent, tmp, name)
            raise Cut()
        with patch.object(g, "_promote_package", cut), self.assertRaises(Cut):
            self.keep()
        self.verify(self.final, self.trusted)
        self.verify(self.keep(), self.trusted)


if __name__ == "__main__":
    os.umask(0o077)
    unittest.main(verbosity=2)
