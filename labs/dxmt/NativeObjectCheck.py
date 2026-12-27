"""CPU only. No DXMT checkout, LLVM archive, link step or object execution."""
import fcntl
import json
import os
import runpy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

HELPER = runpy.run_path(str(Path(__file__).with_name("native_objects.py")))
build = HELPER["build"]
cache_path = HELPER["cache_path"]
dependencies = HELPER["dependencies"]


class NativeObjects(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.cache = self.home / "cache"
        self.llvm = self.home / "LLVM 15"
        (self.llvm / "include").mkdir(parents=True)
        (self.llvm / "include/fallback.h").write_text("#define B 9\n")
        self.files = {
            "left.cpp": '#include "outer.h"\n#include <fallback.h>\nint f(){return A+B;}\n',
            "right.cpp": '#include "outer.h"\nint g(){return A;}\n',
            "alone.cpp": "int h(){return 1;}\n",
            "outer.h": '#include "indirect #$.h"\n',
            "indirect #$.h": "#define A 7\n",
        }
        self.count = 0

    def compile(self, flags=(), reverse=False):
        self.count += 1
        out = self.home / f"out {self.count}"
        src = out / "experiment/src"
        src.mkdir(mode=0o700, parents=True)
        for name, text in self.files.items():
            p = src / name
            p.write_text(text)
            os.utime(p, ns=(1000000000, 1000000000))
        self.out = out
        inc = [src, self.llvm / "include"]
        if reverse:
            inc.reverse()
        args = ["/usr/bin/clang++", "-arch", "arm64", "-std=c++20", "-I", inc[0], "-I", inc[1]]
        units = [(src / name, args + (list(flags) if name == "left.cpp" else []))
                 for name in self.files if name.endswith(".cpp")]
        env = dict(PATH="/usr/bin:/bin:/usr/sbin:/sbin", HOME=str(self.home), LC_ALL="C",
                   MACOSX_DEPLOYMENT_TARGET="26.0", CLANG_MODULE_CACHE_PATH=str(out / "modules"))
        objects, rebuilt = build(self.cache, out, self.llvm, units, env, jobs=3)
        self.assertTrue(all(p.parent == out and p.stat().st_nlink == 1 for p in objects))
        return rebuilt

    def test_26_objects_match_clean(self):
        self.files["alone.cpp"] = "#include <algorithm>\nint h(){return std::max(1, 2); }\n"
        for i in range(23):
            self.files[f"extra{i}.cpp"] = f"int extra{i}(){{return {i};}}\n"
        self.assertEqual(len(self.compile()), 26)
        self.assertEqual(self.compile(), [])
        self.files["extra17.cpp"] = "int extra17(){return 42;}\n"
        self.assertEqual(self.compile(), ["extra17.o"])
        actual = {p.name: p.read_bytes() for p in self.out.glob("*.o")}
        self.cache = self.home / "clean"
        self.assertEqual(len(self.compile()), 26)
        self.assertEqual(actual, {p.name: p.read_bytes() for p in self.out.glob("*.o")})

    def test_transitive_and_local_content(self):
        self.assertEqual(self.compile(), ["left.o", "right.o", "alone.o"])
        previous = (self.out / "left.o").read_bytes()
        self.assertEqual(self.compile(), [])
        self.assertEqual(previous, (self.out / "left.o").read_bytes())
        self.files["indirect #$.h"] = "#define A 8\n"
        self.assertEqual(self.compile(), ["left.o", "right.o"])
        self.assertNotEqual(previous, (self.out / "left.o").read_bytes())
        self.files["alone.cpp"] = "int h(){return 50;}\n"
        self.assertEqual(self.compile(), ["alone.o"])
        (self.llvm / "include/fallback.h").write_text("#define B 3\n")
        self.assertEqual(self.compile(), ["left.o"])
        self.assertEqual(self.compile(flags=["-O2"]), ["left.o"])

    def test_new_shadow_and_include_order(self):
        self.compile()
        self.files["fallback.h"] = "#define B 0\n"
        self.assertEqual(len(self.compile()), 3)
        previous = (self.out / "left.o").read_bytes()
        self.assertEqual(len(self.compile(reverse=True)), 3)
        self.assertNotEqual(previous, (self.out / "left.o").read_bytes())

    def test_apostrophe_and_has_include(self):
        self.files["alone.cpp"] = """#include "he'ade'r.h"
#if __has_include("optional.h")
int h(){return V+1;}
#else
int h(){return V;}
#endif
"""
        self.files["header.h"] = self.files["he'ade'r.h"] = "#define V 7\n"
        self.compile()
        self.files["he'ade'r.h"] = "#define V 11\n"
        self.assertEqual(self.compile(), ["alone.o"])
        old = (self.out / "alone.o").read_bytes()
        self.files["optional.h"] = ""
        self.assertEqual(len(self.compile()), 3)
        self.assertNotEqual((self.out / "alone.o").read_bytes(), old)
        with self.assertRaises(ValueError):
            dependencies(b"tu: file\tname.h\n")

    def test_corruption_and_failure(self):
        self.compile()
        entry = self.cache / "left.o.entry"
        entry.write_bytes(entry.read_bytes() + b"corrupt")
        self.assertEqual(self.compile(), ["left.o"])
        original = self.files["left.cpp"]
        self.files["left.cpp"] = "#error stop\n"
        with self.assertRaisesRegex(ValueError, "Compiler error"):
            self.compile()
        self.files["left.cpp"] = original
        self.assertEqual(self.compile(), [])
        entry.unlink()
        entry.symlink_to(self.out / "left.o")
        with self.assertRaisesRegex(ValueError, "Unsafe cache entry"):
            self.compile()

    def test_lock_and_private_cache(self):
        self.cache.mkdir(mode=0o700)
        fd = os.open(self.cache, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                self.compile()
        finally:
            os.close(fd)
        self.cache.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "private"):
            self.compile()

    def test_escape_in_stamp_is_never_followed(self):
        self.compile()
        record = self.cache / "left.o.entry"
        line, obj = record.read_bytes().split(b"\n", 1)
        key, deps, proof = json.loads(line)
        marker = self.home / "marker"
        marker.write_bytes(b"test marker")
        real_read = Path.read_bytes

        def checked_read(path):
            if path.name == "marker":
                self.fail(f"Followed invalid dependency: {path}")
            return real_read(path)

        with patch.object(Path, "read_bytes", checked_read):
            for bad in (str(marker), "experiment/../../marker",
                        str(self.llvm / "include/../../marker")):
                record.write_bytes(json.dumps([key, deps + [bad], proof]).encode() + b"\n" + obj)
                self.assertEqual(self.compile(), ["left.o"])
        os.link(record, self.home / "linked")
        with self.assertRaisesRegex(ValueError, "Unsafe cache entry"):
            self.compile()

    def test_cache_placement(self):
        for target in (self.llvm, self.llvm / "cache", self.home):
            with self.assertRaisesRegex(ValueError, "separate"):
                cache_path(target, self.llvm)
        self.assertFalse((self.llvm / "cache").exists())
        self.cache.symlink_to(self.llvm, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "Linked object cache"):
            self.compile()

    def test_invalid_dependency_list(self):
        self.compile()
        entry = self.cache / "left.o.entry"
        line, data = entry.read_bytes().split(b"\n", 1)
        key, deps, proof = json.loads(line)
        for broken in (None, [""], deps + [42], [1, 2], deps[:-1]):
            entry.write_bytes(json.dumps([key, broken, proof]).encode() + b"\n" + data)
            self.assertEqual(self.compile(), ["left.o"])

    def test_clang_continuation(self):
        self.assertEqual(dependencies(b"tu: a.cpp \\\n  d\\ ir/h\\#$$.h\n"), ["a.cpp", "d ir/h#$.h"])


if __name__ == "__main__":
    unittest.main()
