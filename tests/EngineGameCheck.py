#!/usr/bin/env python3
"""Check game host packaging and rollback receipts without launching Wine."""
import hashlib
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import build
import receipt


class EngineGameCheck(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="engine, test-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.engine = self.root / "engine"
        self.receipt = self.engine / receipt.NAME
        self.legacy = ["bin/wine", "bin/wineserver", "lib/wine/x86_64-unix/wine",
                       "lib/wine/x86_64-unix/winemac.so", "lib/wine/x86_64-unix/ntdll.so",
                       "lib/wine/x86_64-windows/ntdll.dll"]
        self.wow = ["lib/wine/i386-windows/ntdll.dll", "lib/wine/x86_64-windows/wow64cpu.dll"]
        self.files(self.legacy)

    def files(self, names):
        for name in names:
            path = self.engine / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"fixture")

    def test_installed_only(self):
        for wow in (False, True):
            if wow:
                self.files(self.wow)
            files = self.legacy + (self.wow if wow else [])
            for tree in (receipt.DISPLAY_TREE, receipt.CACHE_TREE):
                data = dict(wine=receipt.VERSION, tree=tree, wow64=wow,
                            files=dict.fromkeys(files, hashlib.sha256(b"fixture").hexdigest()))
                self.receipt.write_text(json.dumps(data))
                self.assertEqual(receipt.verify_build(self.engine, installed=True), data)
                with self.assertRaises(SystemExit):
                    receipt.verify_build(self.engine)

    def test_game_host(self):
        loader = self.root / "target/loader"
        loader.mkdir(parents=True)
        env = dict(PATH=build.SYSTEM, MACOSX_DEPLOYMENT_TARGET="26.0")
        subprocess.run(["/usr/bin/clang", "-arch", "x86_64", "-x", "c", "-c", "-", "-o", loader / "main.o"],
                       input=b"int main(void) { return 0; }", env=env, check=True)
        (loader / "wine_info.plist").write_bytes(plistlib.dumps(dict(LSUIElement="1")))
        build.game_host(self.engine, loader.parent, env)
        app = "lib/wine/x86_64-unix/PoE2Wine.app"
        host = [app + "/Contents/Info.plist", app + "/Contents/MacOS/wine"]
        info = plistlib.loads((self.engine / host[0]).read_bytes())
        self.assertEqual(info["CFBundleIdentifier"], "org.poe2-wine-mac.game")
        self.assertEqual(info["LSMinimumSystemVersion"], "26.0")
        self.assertEqual(info["LSApplicationCategoryType"], "public.app-category.games")
        self.assertIs(info["LSSupportsGameMode"], True)
        self.assertNotIn("LSUIElement", info)
        dns = ["lib/wine/x86_64-unix/dnsapi.so", "lib/wine/x86_64-windows/dnsapi.dll"]
        self.files(dns)
        data = receipt.manifest(self.engine)
        self.assertEqual(set(data["files"]), set(self.legacy + host + dns))
        self.receipt.write_text(json.dumps(data))
        self.assertEqual(receipt.verify_build(self.engine), data)
        with self.assertRaises(SystemExit):
            receipt.verify_build(self.engine, lab_grid=True)
        self.assertEqual(len(set(receipt.LAB_GRID_TREES)), 4)
        for tree in (receipt.LAB_GRID_TREE, receipt.TICKET_GRID_TREE, receipt.QUERY_GRID_TREE,
                     receipt.BASE_GRID_TREE):
            lab = receipt.grid_manifest(self.engine, tree)
            self.assertEqual(lab, dict(data, tree=tree))
            self.receipt.write_text(json.dumps(lab))
            self.assertEqual(receipt.verify_build(self.engine, lab_grid=True), lab)
            for args in ({}, {"installed": True}, {"installed": True, "lab_grid": True}):
                with self.assertRaises(SystemExit):
                    receipt.verify_build(self.engine, **args)
        for tree in (receipt.POE_TREE, receipt.ACTIVATION_TREE, "0" * 40, [], None):
            with self.assertRaises(SystemExit):
                receipt.grid_manifest(self.engine, tree)
        for tree in (receipt.SPACE_TREE, receipt.READERS_TREE, receipt.QUEUE_TREE,
                     receipt.REPLY_TREE, receipt.ACTIVATION_TREE):
            previous = dict(data, tree=tree)
            self.receipt.write_text(json.dumps(previous))
            self.assertEqual(receipt.verify_build(self.engine, installed=True), previous)
            with self.assertRaises(SystemExit):
                receipt.verify_build(self.engine)
        self.files(self.wow)
        with self.assertRaises(SystemExit):
            receipt.manifest(self.engine)
        dns32 = "lib/wine/i386-windows/dnsapi.dll"
        self.files([dns32])
        data = receipt.manifest(self.engine)
        self.assertEqual(set(data["files"]), set(self.legacy + self.wow + host + dns + [dns32]))
        self.receipt.write_text(json.dumps(data))
        self.assertEqual(receipt.verify_build(self.engine, installed=True), data)
        self.receipt.write_text(json.dumps(dict(data, tree=receipt.SPACE_TREE)))
        self.assertEqual(receipt.verify_build(self.engine, installed=True)["files"], data["files"])
        for name in host + dns + [dns32]:
            original = self.engine / name
            saved = original.rename(self.root / "saved")
            original.symlink_to(saved)
            with self.assertRaises(SystemExit):
                receipt.verify_build(self.engine, installed=True)
            saved.replace(original)
        subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", "--identifier", "example.wrong",
                        self.engine / app], check=True, stderr=subprocess.PIPE)
        for tree in receipt.HOST_TREES:
            with self.assertRaises(SystemExit):
                receipt.manifest(self.engine, tree)


if __name__ == "__main__":
    os.umask(0o077)
    unittest.main()
