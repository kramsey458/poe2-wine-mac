#!/usr/bin/env python3
"""Test streaming verification without requiring Wine, a release or a network."""
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import tracemalloc
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
from assemble import digest


class DigestCheck(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "data"

    def test_boundaries(self):
        for size in (0, 1, 65536, 262143, 262144, 262145, 1048577):
            with self.subTest(size=size):
                content = (bytes(range(256)) * (size // 256 + 1))[:size]
                self.file.write_bytes(content)
                self.assertEqual(digest(self.file, size), hashlib.sha256(content).hexdigest())
                if size:
                    with self.assertRaises(SystemExit):
                        digest(self.file, size - 1)

    def test_paths(self):
        target = self.file.with_name("target")
        target.touch()
        self.file.symlink_to(target)
        with self.assertRaises(SystemExit):
            digest(self.file)
        self.file.unlink()
        os.mkfifo(self.file)
        with self.assertRaises(SystemExit):
            digest(self.file)

    def test_large_file(self):
        h = hashlib.sha256()
        block = bytes(1 << 20)
        with self.file.open("wb") as stream:
            for _ in range(16):
                stream.write(block)
                h.update(block)
        tracemalloc.start()
        try:
            self.assertEqual(digest(self.file), h.hexdigest())
            self.assertLess(tracemalloc.get_traced_memory()[1], 1 << 20)
        finally:
            tracemalloc.stop()


if __name__ == "__main__":
    unittest.main()
