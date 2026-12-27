#!/usr/bin/env python3
"""Inject installer failures with disposable files. No apps or Wine processes."""
from contextlib import nullcontext
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import install


class InstallRollbackCheck(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.app, self.new = self.root / "App", self.root / "Candidate"
        self.old = (self.root / "Engine", "0.1.0")
        self.target = (self.root / "Engine-1234567890abcdef", install.VERSION)
        self.link = self.root / (self.target[0].name + ".rollback")
        self.app.write_text("old")
        self.new.write_text("new")
        self.failure = ""
        self.swaps = 0
        for mock in (patch.multiple(install, APP=self.app, RELEASES=self.root, HOME=self.root, active=self.active,
                                    idle=lambda _: nullcontext(), publish=self.publish),
                     patch.object(install.subprocess, "run", self.command)):
            mock.start()
            self.addCleanup(mock.stop)

    def command(self, args, **kwargs):
        if args[0] == "/usr/bin/ditto":
            args[-1].write_bytes(b"archive")
        elif args[0] != "/usr/bin/unzip" and args[-1] != "--check":
            self.fail("Unexpected command")

    def active(self, path):
        if path == self.app and self.failure in {"check", "revert"}:
            raise SystemExit("check failed")
        return self.old if path.read_text() == "old" else self.target

    def publish(self, source, dest, swap=False):
        self.assertEqual(dest.exists(), swap)
        if dest == self.app:
            self.swaps += 1
            if self.failure == "swap" or (self.failure == "revert" and self.swaps == 2):
                raise OSError("swap failed")
        if swap:
            other = dest.rename(self.root / "exchange")
        source.rename(dest)
        if swap:
            other.rename(source)
        if self.failure == "signal" and dest == self.app and self.swaps == 1:
            raise KeyboardInterrupt

    def test_recover_record_and_app(self):
        for action, error in (("swap", OSError), ("check", SystemExit), ("signal", KeyboardInterrupt)):
            for earlier in (False, True):
                with self.subTest(action=action, earlier=earlier):
                    self.failure, self.swaps = action, 0
                    self.link.unlink(missing_ok=True)
                    if earlier:
                        self.link.write_bytes(b"prior record")
                    with self.assertRaises(error):
                        install.activate(self.new, self.old)
                    self.assertEqual(self.app.read_text(), "old")
                    self.assertEqual(self.new.read_text(), "new")
                    self.assertEqual(self.link.exists(), earlier)
                    if earlier:
                        self.assertEqual(self.link.read_bytes(), b"prior record")

    def test_failed_revert_keeps_new_reverse_link(self):
        self.failure = "revert"
        self.link.write_bytes(b"prior record")
        with self.assertRaises(OSError):
            install.activate(self.new, self.old)
        self.assertEqual(self.app.read_text(), "new")
        name, digest = self.link.read_text().split()
        self.assertEqual(hashlib.sha256((self.root / name).read_bytes()).hexdigest(), digest)

    def test_staging_read_error_preserves_previous_release(self):
        self.link.write_text("prior")
        with patch.object(install, "digest", side_effect=OSError("I/O failure")):
            with self.assertRaisesRegex(OSError, "I/O failure"):
                install.activate(self.new, self.old)
        self.assertEqual(self.app.read_text(), "old")
        self.assertEqual(self.link.read_text(), "prior")
        self.assertEqual(list(self.root.glob("*.zip")), [])
        self.assertEqual(self.swaps, 0)

    def test_old_cache_stays_in_place(self):
        legacy = self.root / "poe-wine-build/engine"
        fresh = self.root / ("poe-wine-build-" + install.POE_TREE[:12]) / "engine"
        for folder in (legacy, fresh):
            folder.mkdir(parents=True)
            (folder / install.receipt.NAME).write_bytes(b"original")
        with patch.object(install.receipt, "verify_build",
                          side_effect=[{"tree": install.receipt.CACHE_TREE}, {"tree": install.POE_TREE}]) as verify:
            self.assertEqual(install.build_engine(None)[0], fresh)
            verify.assert_called_with(fresh)
        self.assertEqual((legacy / install.receipt.NAME).read_bytes(), b"original")


if __name__ == "__main__":
    unittest.main()
