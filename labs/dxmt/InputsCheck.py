#!/usr/bin/env python3
"""Offline input checks with synthetic files and mocked tools. Never start Git, Wine or a build."""
from contextlib import ExitStack, redirect_stdout
from io import StringIO
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_inputs
import play


def write(path, data=b"synthetic"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


class Inputs(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.output = stack.enter_context(redirect_stdout(StringIO()))
        self.base = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=HERE)))
        self.source = self.base / "dxmt-upstream"
        self.driver, self.probe, self.llvm = (play.load(HERE / n) for n in ("build.py", "run.py", "llvm.py"))
        self.headers = self.source / self.driver.HEADERS
        self.wine = self.base / "grid-wine"
        self.prefix = self.base / "llvm-local/prefix"
        self.dxc = self.base / check_inputs.DXC_FILE
        self.archive = self.base / (self.llvm.SOURCE + ".tar.xz")
        self.receipt = SimpleNamespace(LAB_GRID_TREES=("synthetic",),
                                       verify_build=Mock(return_value=dict(wow64=False, tree="synthetic")))
        for attr in ("driver", "probe", "receipt"):
            stack.enter_context(patch.object(play, attr, getattr(self, attr), create=True))
        stack.enter_context(patch.object(play, "load", return_value=self.llvm))
        self.driver.git = Mock(side_effect=self.git)
        self.which = stack.enter_context(patch.object(check_inputs.shutil, "which", return_value="/mock/tool"))
        self.arch = stack.enter_context(patch.object(subprocess, "check_output", return_value="x86_64\n"))
        stack.enter_context(patch.object(subprocess, "Popen", side_effect=AssertionError("External call")))

    def git(self, folder, *args):
        self.assertIn(folder, (self.source, self.headers))
        if args == ("rev-parse", "--verify", "HEAD"):
            return (self.driver.DXMT if folder == self.source else self.driver.DIRECTX).encode()
        self.assertEqual(args, ("status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none"))
        return b""

    def files(self, ready=True):
        self.headers.mkdir(parents=True)
        self.probe.DXC = self.probe.digest(write(self.dxc))
        if not ready:
            self.llvm.SHA256 = self.probe.digest(write(self.archive))
            return
        (self.wine / "engine").mkdir(parents=True)
        for name in check_inputs.WINE_LIBRARIES:
            write(self.wine / name)
        for name in ("target/tools/winebuild/winebuild", "llvm/bin/x86_64-w64-mingw32-clang",
                     "llvm/bin/x86_64-w64-mingw32-clang++"):
            write(self.wine / name).chmod(0o700)
        write(self.prefix / "include/llvm/Config/llvm-config.h", b'#define LLVM_VERSION_STRING "15.0.7"\n')
        for name in self.llvm.COMPONENTS:
            write(self.prefix / "lib" / ("lib" + name + ".a"))

    def check(self, ready=True):
        check_inputs.check(play, self.base, ready)

    def failed(self, *messages, ready=True):
        with self.assertRaises(ValueError) as exc:
            self.check(ready)
        for message in messages:
            self.assertIn(message, str(exc.exception))
        self.assertNotIn("inputs verified", self.output.getvalue())

    def test_empty_folder_lists_every_group(self):
        self.which.return_value = None
        self.failed("meson", "ninja", "dxmt-upstream", self.driver.HEADERS,
                    self.dxc.name, "grid-wine/engine", "winebuild", "clang++", "llvm-local/prefix")
        self.driver.git.assert_not_called()
        self.arch.assert_not_called()

    def test_source_stage_needs_both_original_archives(self):
        self.files(False)
        self.check(False)
        self.dxc.write_bytes(b"bad")
        self.archive.write_bytes(b"bad")
        self.failed(self.dxc.name, self.archive.name, "SHA-256", ready=False)
        self.receipt.verify_build.assert_not_called()
        self.arch.assert_not_called()

    def test_ready_checks_both_repositories_and_tools(self):
        self.files()
        self.which.side_effect = lambda name, path=None: None if path or name == "cmake" else "/mock/tool"
        with patch.object(play, "compiler_prefix", wraps=play.compiler_prefix) as compiler:
            self.check()
        self.assertIn("Finder cannot find meson", self.output.getvalue())
        self.assertEqual(self.driver.git.call_count, 4)
        self.receipt.verify_build.assert_called_once_with(self.wine / "engine", lab_grid=True)
        compiler.assert_called_once_with(self.prefix)
        self.arch.assert_called_once_with(["/usr/bin/lipo", "-archs", self.prefix / "lib/libLLVMCore.a"], text=True)
        self.assertFalse(self.archive.exists())

    def test_bad_tree_receipt_and_partial_llvm_are_independent(self):
        self.files()
        self.driver.git.side_effect = [b"wrong", self.driver.DIRECTX.encode(), b"dirty"]
        self.receipt.verify_build.side_effect = SystemExit("Bad Wine receipt.")
        (self.wine / "target/tools/winebuild/winebuild").chmod(0o600)
        write(self.prefix / "include/llvm/Config/llvm-config.h", b"version 17")
        (self.prefix / "lib/libLLVMPasses.a").unlink()
        (self.prefix / "lib/libLLVMTarget.a").unlink()
        self.arch.return_value = "arm64 x86_64"
        self.failed(self.driver.DXMT, "local changes", "Bad Wine receipt", "winebuild",
                    "15.0.7", "libLLVMPasses.a", "libLLVMTarget.a", "x86_64 only")

    def test_failed_git_and_lipo(self):
        self.files()
        self.driver.git.side_effect = subprocess.CalledProcessError(128, "git")
        self.arch.side_effect = subprocess.CalledProcessError(1, "lipo")
        self.failed("dxmt-upstream", self.driver.HEADERS, "lipo could not verify")

    def test_bad_core_is_never_passed_to_lipo(self):
        self.files()
        core = self.prefix / "lib/libLLVMCore.a"
        core.unlink()
        core.symlink_to(self.dxc)
        self.failed("libLLVMCore.a")
        self.arch.assert_not_called()

    def test_linked_checkout_and_archive_rejected(self):
        self.files()
        self.source.rename(self.base / "other")
        self.source.symlink_to(self.base / "other")
        self.dxc.unlink()
        self.dxc.symlink_to(self.prefix / "lib/libLLVMCore.a")
        self.failed("linked checkout", self.dxc.name)
        self.driver.git.assert_not_called()

    def test_partial_wine_target(self):
        self.files()
        crt, nt, debug, mac, native = [self.wine / name for name in check_inputs.WINE_LIBRARIES]
        crt.unlink()
        nt.write_bytes(b"")
        debug.rename(debug.with_suffix(".moved"))
        debug.symlink_to(debug.with_suffix(".moved"))
        mac.unlink()
        native.write_bytes(b"")
        self.failed(crt.name, nt.name, debug.name, mac.name, native.name)

    def test_linked_engine_cannot_reach_receipt_or_tools(self):
        self.files()
        self.wine.rename(self.base / "moved")
        self.wine.symlink_to(self.base / "moved")
        self.failed("linked engine", "original grid-wine folder")
        self.receipt.verify_build.assert_not_called()

    def test_wrong_wine_build_is_rejected(self):
        self.files()
        self.receipt.verify_build.return_value = dict(wow64=True, tree="synthetic")
        self.failed("1 check needs attention", "--lab-grid --win64-only")

    def test_profile_markers_stop_inspection(self):
        self.files()
        (self.prefix / "drive_c").mkdir()
        self.failed("separate compiler prefix")
        self.arch.assert_not_called()
        self.driver.git.reset_mock()
        (self.base / "dosdevices").mkdir()
        self.failed("outside Wine profiles")
        self.driver.git.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
