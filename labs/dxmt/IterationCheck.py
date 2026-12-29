"""Strict regressions for iterate.py. No build tools, live workspaces or subprocesses."""
from contextlib import ExitStack, redirect_stdout
import importlib.util
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "iterate.py"
SRC = "src/command.cpp"
DLL = "obj/src/d3d12/d3d12.dll"
TOOLS = "meson ninja x86_64-w64-mingw32-clang x86_64-w64-mingw32-clang++ cc c++ clang clang++ ld ar"


def put(path, data=b"v1", timestamp=None):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_bytes(data)
    if timestamp is not None:
        os.utime(path, ns=(timestamp, timestamp))
    return path


class Iteration(unittest.TestCase):
    def setUp(self):
        contexts = ExitStack()
        self.addCleanup(contexts.close)
        enter = contexts.enter_context
        self.tmp = Path(enter(tempfile.TemporaryDirectory())).resolve()
        self.workspace = self.tmp / "cache"
        self.cache = self.workspace / "driver"
        self.llvm = self.tmp / "llvm"
        self.wine = self.tmp / "wine"
        self.upstream = self.tmp / "upstream"
        self.upstream.mkdir()
        self.tools = self.tmp / "bin"
        for name in TOOLS.split():
            put(self.tools / name).chmod(0o700)
        put(self.llvm / "include/llvm/Config/llvm-config.h", b'#define LLVM_VERSION_STRING "15.0.7"')
        put(self.llvm / "lib/libLLVMCore.a")
        put(self.llvm / "lib/libLLVMSupport.a")
        put(self.wine / "tools/winebuild/winebuild").chmod(0o700)
        enter(patch.dict(os.environ, {"PATH": str(self.tools), "HOME": str(self.tmp)}, clear=True))
        enter(patch.object(subprocess, "Popen", side_effect=AssertionError("external process blocked")))
        self.run_stub = enter(patch.object(subprocess, "run", side_effect=AssertionError("external command blocked")))
        enter(redirect_stdout(StringIO()))
        # Load only the script under review. Every driver operation is synthetic.
        script = put(self.tmp / "lab/iterate.py", SCRIPT.read_bytes())
        put(script.parent / "build.py", b"# fixture only")
        driver = types.ModuleType("build")
        driver.DXMT, driver.DIRECTX = "dxmt", "headers"
        driver.DLLS = ("winemetal", "dxgi", "d3d12")
        def regular(path):
            if not path.is_file() or path.is_symlink():
                raise ValueError("not a regular file")
        driver.WINDOWS_PATCHES, driver.SOURCE_PATCHES = (), ("initial",)
        driver.PATCH_DIR = script.parent / "patches"
        put(driver.PATCH_DIR / "initial.patch")
        put(script.parent / "present_lead.hpp")
        put(script.parent / "shader_cache.hpp")
        put(script.parent / "stage_store.h")
        put(script.parent / "converter_id.py")
        put(script.parent / "narrow_varyings.hpp")
        put(script.parent / "depth_first.hpp")
        put(script.parent / "count_pixels.hpp")
        put(script.parent / "quad_corners.hpp")
        put(script.parent / "commit_window.hpp")
        self.applied = 0
        driver.copy_pinned = self.copy_pinned
        driver.apply_series = self.apply_series
        driver.runtime_msl = self.runtime_msl
        driver.regular = regular
        driver.build = self.fake_build
        spec = importlib.util.spec_from_file_location("fixture_iterate", script)
        self.it = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"build": driver}), patch.object(sys, "path", list(sys.path)):
            spec.loader.exec_module(self.it)
        self.source = b"revision-A"
        self.hook = None

    def copy_pinned(self, upstream, folder, commit):
        self.assertEqual((upstream, commit), (self.upstream, "dxmt"))
        put(folder / SRC, b"unpatched")

    def apply_series(self, folder, from_source):
        self.assertTrue(from_source)
        self.applied += 1
        put(folder / SRC, b"base")

    def runtime_msl(self, folder, bundled_bridge):
        self.assertFalse(bundled_bridge)
        self.assertEqual((folder / SRC).read_bytes(), b"base")
        put(folder / SRC, self.source, 1_600_000_000_000_000_000)

    def fake_build(self, cache, wine, jobs, llvm, companion):
        self.assertTrue(companion)
        self.assertEqual((cache, wine, llvm), (self.cache, self.wine, self.llvm))
        source = cache / "experiment" / SRC
        if self.hook:
            self.hook(source)
        # Deliberately model a timestamp-only dependency check, not Ninja's log.
        for name in (*self.it.driver.DLLS, "d3d11"):
            target = cache / f"obj/src/{name}/{name}.dll"
            t = source.stat().st_mtime_ns
            if not target.exists() or target.stat().st_mtime_ns < t:
                put(target, b"Wine builtin DLL\0" + source.read_bytes(), t)
        # Match build.py's bridge copy but skip signing and all external commands.
        bridge = put(cache / "obj/src/winemetal/unix/winemetal.so", b"fixture bridge")
        shutil.copy2(bridge, cache / "winemetal.so")

    def build(self, name="cold"):
        out = self.tmp / name
        args = types.SimpleNamespace(llvm=self.llvm, upstream=self.upstream, wine_build=self.wine,
                                     output=out, patch=[], jobs=1)
        with self.it.exclusive(self.workspace):
            self.it.build(self.workspace, args)
        return out

    def fresh_or_refused(self):
        try:
            out = self.build("retry")
        except (ValueError, FileNotFoundError):
            self.assertFalse((self.tmp / "retry").exists())
            return
        self.assertEqual((out / DLL).read_bytes(), b"Wine builtin DLL\0" + self.source,
                         "trial has a stale or partial DLL")

    def test_normal_warm_rebuild_and_immutable_snapshot(self):
        first = self.build()
        self.source = b"revision-B"
        next_trial = self.build("warm")
        self.assertTrue((first / DLL).read_bytes().endswith(b"revision-A"))
        self.assertTrue((next_trial / DLL).read_bytes().endswith(b"revision-B"))
        self.assertEqual(json.loads((next_trial / "trial.json").read_bytes())["changed"], 1)
        same = self.build("same")
        self.assertEqual(json.loads((same / "trial.json").read_bytes())["changed"], 0)

        self.assertEqual(self.applied, 1)

    def test_stale_baseline_refused(self):
        self.build()
        (self.workspace / "baseline" / SRC).write_bytes(b"unexpected")
        with self.assertRaises(ValueError):
            self.build("retry")

    def test_patch_recipe_change_refused(self):
        self.check_tool_change(self.it.driver.PATCH_DIR / "initial.patch")

    def test_interrupted_output_cannot_be_reused(self):
        self.build()
        self.source = b"revision-B"
        def interrupt(source):
            put(self.cache / DLL, b"Wine builtin DLL\0partial", source.stat().st_mtime_ns + 1)
            raise KeyboardInterrupt
        self.hook = interrupt
        with self.assertRaises(KeyboardInterrupt):
            self.build("interrupted")
        self.assertFalse((self.tmp / "interrupted").exists())
        self.hook = None
        self.fresh_or_refused()

    def test_newer_stale_output_cannot_mask_source_edit(self):
        self.build()
        future = time.time_ns() + 60_000_000_000
        os.utime(self.cache / DLL, ns=(future, future))
        self.source = b"revision-B"
        self.fresh_or_refused()

    def test_external_dll_edit_is_rejected_or_repaired(self):
        self.build()
        put(self.cache / DLL, b"Wine builtin DLL\0altered")
        self.fresh_or_refused()

    def test_cached_source_edit_refused(self):
        self.build()
        put(self.cache / "experiment" / SRC, b"local edit")
        with self.assertRaises(ValueError):
            self.build("retry")
        self.assertFalse((self.tmp / "retry").exists())

    def test_export_interruption_leaves_no_snapshot(self):
        copy = shutil.copy2
        def interrupt(src, dst):
            if Path(dst).name == "d3d12.dll":
                raise OSError("copy interrupted")
            return copy(src, dst)
        with patch.object(shutil, "copy2", side_effect=interrupt):
            with self.assertRaisesRegex(OSError, "copy interrupted"):
                self.build()
        self.assertFalse((self.tmp / "cold").exists())

    def check_bridge_link(self, kind):
        self.build()
        dest = self.cache / "winemetal.so"
        sentinel = put(self.tmp / "keep", b"keep")
        dest.unlink()
        if kind == "symlink":
            dest.symlink_to(sentinel)
        else:
            os.link(sentinel, dest)
        try:
            self.build(kind)
        except ValueError:
            pass
        self.assertEqual(sentinel.read_bytes(), b"keep", "bridge copy followed " + kind)

    def test_bridge_destination_symlink(self):
        self.check_bridge_link("symlink")

    def test_bridge_destination_hardlink(self):
        self.check_bridge_link("hardlink")

    def check_tool_change(self, path):
        self.build()
        path.write_bytes(b"replacement")
        with self.assertRaises(ValueError):
            self.build("retry")

    def test_ninja_change_refused(self):
        self.check_tool_change(self.tools / "ninja")

    def test_native_compiler_change_refused(self):
        self.check_tool_change(self.tools / "clang++")

    def test_llvm_archive_change_refused(self):
        self.check_tool_change(self.llvm / "lib/libLLVMSupport.a")

    def test_sdk_change_refused(self):
        self.build()
        os.environ["SDKROOT"] = str(self.tmp / "sdk-two")
        with self.assertRaises(ValueError):
            self.build("retry")

    def test_tool_changed_during_build_refused(self):
        self.hook = lambda source: (self.tools / "ninja").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.build()
        self.assertFalse((self.tmp / "cold").exists())

    def test_interrupted_cold_build_is_unusable(self):
        def interrupt(source):
            raise KeyboardInterrupt
        self.hook = interrupt
        with self.assertRaises(KeyboardInterrupt):
            self.build()
        self.hook = None
        self.fresh_or_refused()

    def test_shared_build_lane(self):
        lane = self.tmp / "lane"
        with self.it.exclusive(lane, shared=True):
            with self.it.exclusive(lane, shared=True):
                with self.assertRaises(ValueError):
                    with self.it.exclusive(lane):
                        self.fail("measurement started during a compile")

    def test_object_link_refused(self):
        self.build()
        target = self.cache / "obj/left.o"
        target.symlink_to(self.tmp / "outside")
        with self.assertRaises(ValueError):
            self.build("retry")

    def test_measure_scope(self):
        self.build()
        observed = []
        def foreground(cmd, check, pass_fds):
            self.assertEqual(len(pass_fds), 2)
            with self.assertRaises(ValueError):
                with self.it.exclusive(self.tmp / ".dxmt-lane", shared=True):
                    self.fail("another compiler entered the measurement lane")
            self.assertEqual(cmd, ["synthetic-trial"])
            self.assertTrue(check)
            with self.assertRaises(ValueError):
                with self.it.exclusive(self.workspace):
                    self.fail("same workspace entered during measurement")
            with self.it.exclusive(self.tmp / "other-workspace"):
                observed.append("different workspace entered")
        self.run_stub.side_effect = foreground
        with patch.object(sys, "argv", ["iterate.py", "--workspace", str(self.workspace),
                                       "measure", "--", "synthetic-trial"]):
            self.it.main()
        self.assertEqual(observed, ["different workspace entered"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
