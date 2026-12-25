#!/usr/bin/env python3
"""Exercise the two import paths locally with synthetic files. No game or network."""
from pathlib import Path
import os
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import client
from install import publish


def pe(path, architecture):
    header = bytearray(64)
    header[:2] = b"MZ"
    struct.pack_into("<I", header, 60, len(header))
    path.write_bytes(header + b"PE\0\0" + struct.pack("<H", architecture))


class ImportCheck(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.original = self.root / "Source"
        self.original.mkdir()
        pe(self.original / "PathOfExile.exe", 0x8664)
        (self.original / "Content.ggpk").write_bytes(b"example archive")
        self.staging = self.root / "Staging"
        client.profile(self.staging, "tester", 2560, 1440)
        self.drive = self.staging / "Prefix/drive_c"

    def test_move_and_import(self):
        (self.original / "logs").mkdir()
        (self.original / "logs/LatestClient.txt").write_text("old launch")
        for file in ["local.dll", "preferences.ini", "credentials.json", "Extra.ahk"]:
            (self.original / file).write_text("skip")
        client.import_client(self.original, self.drive)
        profile = self.root / "Local"
        publish(self.staging, profile)
        docs = profile / self.drive.relative_to(self.staging) / "users/tester/Documents"
        self.assertEqual(docs.resolve(strict=True), profile / "Home/Documents")
        folder = profile / "Prefix/drive_c" / client.GAME
        self.assertEqual({f.name for f in folder.iterdir()}, {"PathOfExile.exe", "Content.ggpk", "logs"})
        self.assertFalse(list((folder / "logs").iterdir()))
        (folder / "Content.ggpk").write_text("patch in progress")
        self.assertEqual((self.original / "Content.ggpk").read_bytes(), b"example archive")
        config = (profile / "Home" / client.CONFIG).read_text(encoding="utf-8-sig")
        self.assertIn("renderer_type=DirectX12", config)
        self.assertNotIn("[LOGIN]", config)

    def test_refuse_overwrite(self):
        with self.assertRaises(OSError):
            publish(self.staging, self.original)
        self.assertTrue(self.staging.exists())
        self.assertTrue((self.original / "Content.ggpk").is_file())

    def test_linked_library(self):
        (self.original / "fmod.dll").symlink_to(self.original / "Content.ggpk")
        with self.assertRaises(ValueError):
            client.import_client(self.original, self.drive)

    def test_installer(self):
        installer = self.original / client.INSTALLER.name
        installer.write_text("not an application")
        with self.assertRaises(ValueError):
            client.identify(installer)
        pe(installer, 0x14c)
        client.import_client(installer, self.drive)
        self.assertEqual(client.machine(self.drive / client.INSTALLER), 0x14c)
        self.assertFalse((self.drive / client.GAME).exists())


if __name__ == "__main__":
    os.umask(0o077)
    unittest.main()
