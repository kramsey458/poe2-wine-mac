#!/usr/bin/env python3
"""Reproduce the macOS x64 Wine source tree, stopping on any unreviewed merge."""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time

BASE = "wine-11.23"
VERSION = "wine-12.0-rc3"
WINE = "https://github.com/wine-mirror/wine.git"
MAC = "https://github.com/dappermint/winecx.git"
PATCHES = "https://raw.githubusercontent.com/dappermint/winecx-gptk/runtime-v4.9.1/patches/"
PINS = {
    BASE: "6a4bd25bb98dd0a840bef4a5ee8e8f4e07f3a987",
    VERSION: "c8cb72863a2413b76c292ed9f2bd79cfcd1ecb32",
    "cx1123": "aa8cf4ad623fcd7ae7b822bbba7a147bd96b4f27",
}
FIXES = {
    "0001-ntdll-kernelbase-keep-the-fiber-pointer-at-gs-0x20-on-macOS.patch":
        "d36bfa79c78b0fac47e24aa77d397d73548620a87ae74f4914b58b1194ddd861",
    "0003-ntdll-translate-the-received-TOS-and-TTL-control-messages-on-macOS.patch":
        "52d5c1b13e72e633d473c7babc9ec9644a9c852fe849fdf901bd30cea90ce51f",
    "0005-winecoreaudio-move-shared-render-streams-to-the-new-default-output-device.patch":
        "ff4830eff6ca4d61f4854a1de66f009c24c9a69009f7722602ec3a39f33213ec",
    "0007-ntdll-exit-when-wineserver-is-gone-during-msync-waits.patch":
        "da815710a4875f02db29314c39b9c2535a0b009a5e7d5b91dcf3d88cd2322fa0",
}
# Preserve upstream's app identity, stay 64-bit and leave Steam out of the build.
DRIVER = """configure configure.ac include/config.h.in include/wine/gdi_driver.h
include/wine/server_protocol.h loader/wine.inf.in dlls/winemac.drv dlls/ntdll/unix
dlls/ntdll/unwind.c dlls/winecoreaudio.drv dlls/win32u dlls/winebus.sys dlls/mountmgr.sys
dlls/dwrite/font.c dlls/opengl32 dlls/winex11.drv dlls/wow64cpu dlls/wow64win server tools/makedep.c""".split()
SUPPORT = """dlls/ntdll :!dlls/ntdll/unix/ :!dlls/ntdll/unwind.c include/ntuser.h include/winbase.h
include/fibersapi.h include/ddk/d3dkmthk.h include/appmodel.h include/msvcrt/string.h dlls/wow64/
dlls/kernel32/heap.c dlls/kernel32/kernel32.spec dlls/kernelbase/ dlls/d3d12core/ include/d3d12.idl
dlls/dxgi/adapter.c""".split()
MAC_TREE = "2c90a5887734985e17a13feed53ba1d180046405"
DISPLAY_TREE = "bb13fd16c87b26a418f7dec5e273f84e3746925a"
CACHE_TREE = "ecfb0dbb176e3e33565890d03a3eac7e906d65b1"
DNS_TREE = "2298345258aa92b7a923d0229c3eefe4384924d2"
SPACE_TREE = "552093d89434e35ecc0435b0b95804cf16b7de9b"
READERS_TREE = "11f91bea0c6ba7b03cd64a13770048a73c431922"
QUEUE_TREE = "a6b5ec499d4311122d2470c4a8a0d1bc28cb089e"
REPLY_TREE = "6dbdcb236fef0b13c90a9bf9b1bd54f20d89ebe3"
ACTIVATION_TREE = "d7962be4b223545e99aa4f631f80ad027b42a609"
POE_TREE = "02e4d88c8434449c1479c1387600c190c7d14a0b"
BASE_GRID_TREE = "693db70d4ef8b23422ee686aaf1e8aee34bffbb3"
QUERY_GRID_TREE = "954a8953931ea96fc5de936f0e446a7353097b26"
TICKET_GRID_TREE = "536d13ff8636bcc99af5bad7bcb8243a69890e90"
LAB_GRID_TREE = "9a186ffc4fc40b609e628bd61f3a8b16f5fa3f54"
RESOLVE = {
    "dlls/winemac.drv/Makefile.in": lambda ours, theirs: ours + theirs,
    "dlls/winemac.drv/cocoa_window.m": lambda _, theirs:
        theirs.replace("CAContextSwapChain alloc", "WineCAContextSwapChain alloc"),
    "dlls/winex11.drv/x11drv_main.c": lambda ours, _: ours,
    "include/wine/server_protocol.h": lambda _, theirs: theirs.replace("1816", "1817"),
}


def require(ok, message):
    if not ok:
        raise SystemExit(message)


# A slow but healthy transfer can use the full budget. A dropped connection
# only loses bytes if the publisher cannot serve the remainder of that file.
DOWNLOAD_SECONDS = 3600
STALL_SECONDS = 120
MAX_BYTES = 2 << 30


def download(url, tmp, expected):
    deadline = time.monotonic() + DOWNLOAD_SECONDS
    reset, idle = False, 0
    for attempt in range(12):
        left = deadline - time.monotonic()
        require(left > 0, "Source download timed out.")
        saved = tmp.stat().st_size
        require(saved < MAX_BYTES, "Source archive is too large.")
        # Keep retries in one place. curl's automatic retries can discard
        # partial output and restart the per-attempt time limit.
        cmd = ["/usr/bin/curl", "-q", "--proto", "=https", "-fsSL", "--connect-timeout", "30",
               "--max-time", str(max(1, int(left))), "--speed-limit", "1", "--speed-time", str(STALL_SECONDS),
               "--max-filesize", str(MAX_BYTES - saved), "-w", "%{http_code}", "-o", tmp]
        if saved:
            cmd += ["-C", "-"]
        try:
            result = subprocess.run([*cmd, url], stdout=subprocess.PIPE, timeout=left)
        except subprocess.TimeoutExpired:
            raise SystemExit("Source download timed out.") from None
        status = result.stdout.strip()
        code = result.returncode
        size = tmp.stat().st_size
        require(size <= MAX_BYTES, "Source archive is too large.")
        if not code or status == b"416":
            if digest(tmp) == expected:
                return
        if saved and (code in (0, 33) or status == b"416" or (status == b"200" and code == 63)):
            # Ignored range, changed file, or corrupt splice. Try one clean
            # start. A later interruption can still resume the clean copy.
            require(not reset, "Source did not resume cleanly.")
            reset, idle = True, 0
            os.truncate(tmp, 0)
        else:
            require(code, "Source SHA-256 mismatch.")
            if code == 22:
                if status not in (b"408", b"429", b"500", b"502", b"503", b"504"):
                    result.check_returncode()
            elif code not in (5, 6, 7, 16, 18, 28, 35, 52, 55, 56, 92):
                result.check_returncode()
            idle = 0 if size > saved else idle + 1
        pause = min(1 << max(0, idle - 1), 8)
        require(idle < 4 and attempt < 11 and time.monotonic() + pause < deadline, "Source download interrupted.")
        time.sleep(pause)


def fetch(cache, name, url, expected, offline=False):
    # Several publishers reuse archive names across versions. A new digest must
    # never overwrite a valid earlier version in the same cache.
    folder = cache / expected
    path = folder / name
    legacy = cache / name
    if not path.exists() and legacy.is_file() and not legacy.is_symlink():
        if digest(legacy) == expected:
            return legacy
    if not path.exists():
        require(not offline, "Missing offline source " + name)
        folder.mkdir(mode=0o700, exist_ok=True, parents=True)
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as file:
            tmp = Path(file.name)
        try:
            download(url, tmp, expected)
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)
    verify(path, expected)
    return path


def digest(path, max_bytes=None):
    """Hash a regular file with one bounded buffer, including large Wine libraries."""
    invalid = "Expected a regular file " + path.name
    require(path.is_file() and not path.is_symlink(), invalid)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb", buffering=0) as file:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and os.path.samestat(info, path.lstat()), invalid)
        require(max_bytes is None or info.st_size <= max_bytes, "File too large " + path.name)
        h = hashlib.sha256()
        block = memoryview(bytearray(min(info.st_size + 1, 256 << 10)))
        total = 0
        while count := file.readinto(block):
            total += count
            require(total <= info.st_size, "File grew while hashing " + path.name)
            h.update(block[:count])
        require(total == info.st_size, "File shrank while hashing " + path.name)
        return h.hexdigest()


def verify(path, expected):
    require(digest(path) == expected, "Bad SHA-256 for " + path.name)


def assemble(src, cache, mirror=None, offline=False, *, lab_grid=False):
    require(not offline or (mirror and mirror.startswith("file:///")), "Offline mode needs a local --mirror.")
    src.mkdir()
    cache.mkdir(parents=True, exist_ok=True)
    env = dict(PATH="/usr/bin:/bin:/usr/sbin:/sbin", LC_ALL="C", GIT_CONFIG_GLOBAL="/dev/null",
               GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")

    def git(*args, **kw):
        return subprocess.run(["/usr/bin/git", "-c", "http.version=HTTP/1.1", *args], cwd=src,
                              env=env, stdout=subprocess.PIPE, check=kw.pop("check", True), **kw).stdout

    def identifier(ref):
        return git("rev-parse", ref + "^{}").decode().strip()

    git("init", "-q", "--initial-branch=local")
    git("fetch", "-q", "--depth=1", "--no-tags", mirror or WINE,
        *["refs/tags/" + name + ":refs/tags/" + name for name in (BASE, VERSION)])
    git("fetch", "-q", "--depth=1", "--no-tags", mirror or MAC, PINS["cx1123"] + ":refs/heads/cx1123")
    for ref, commit in PINS.items():
        require(identifier(ref) == commit, "Unexpected source commit for " + ref)
    git("checkout", "-q", "-b", "local12", VERSION)

    def transplant(paths, conflicts=False):
        patch = git("diff", "--binary", BASE, "cx1123", "--", *paths)
        git("apply", "--3way", "--whitespace=nowarn", input=patch, check=not conflicts)

    transplant(DRIVER, conflicts=True)
    conflicts = git("diff", "--name-only", "--diff-filter=U").decode().splitlines()
    require(set(conflicts) == set(RESOLVE), "The Mac driver no longer has the reviewed conflict set")
    for rel, resolve in RESOLVE.items():
        path = src / rel
        text = path.read_text()
        hit = re.search(r"(?ms)^<<<<<<< ours\n(.*?)^=======\n(.*?)^>>>>>>> theirs\n", text)
        require(hit and text.count("<<<<<<<") == 1, "Unrecognized conflict in " + rel)
        path.write_text(text[:hit.start()] + resolve(*hit.groups()) + text[hit.end():])
    for name in ("configure", "configure.ac"):
        path = src / name
        path.write_bytes(b"".join(line for line in path.read_bytes().splitlines(True) if b"lsteamclient" not in line))
    git("add", "--", "configure", "configure.ac", *RESOLVE)
    transplant(SUPPORT)
    for name, sha in FIXES.items():
        git("apply", "--index", fetch(cache, name, PATCHES + name, sha, offline))
    path = src / "dlls/ntdll/unix/socket.c"
    path.write_text(path.read_text().replace("fill_control_message( WS_IPPROTO_IP, WS_IP_TTL",
                                             "fill_win_control_message( WS_IPPROTO_IP, WS_IP_TTL"))
    git("add", "--", path)
    tree = git("write-tree").decode().strip()
    require(tree == MAC_TREE, "Unexpected integrated Mac source tree " + tree)
    print("Mac base", tree, flush=True)
    git("apply", "--index", Path(__file__).resolve().with_name("poe2.patch"))
    tree = git("write-tree").decode().strip()
    require(tree == DISPLAY_TREE, "Unexpected display and synchronization tree " + tree)
    git("apply", "--index", Path(__file__).resolve().with_name("file-reserve.patch"))
    tree = git("write-tree").decode().strip()
    require(tree == CACHE_TREE, "Unexpected file mapping tree " + tree)
    git("apply", "--index", Path(__file__).resolve().with_name("lazy-dns.patch"))
    tree = git("write-tree").decode().strip()
    require(tree == DNS_TREE, "Unexpected DNS source tree " + tree)
    git("apply", "--index", Path(__file__).resolve().with_name("game-space.patch"))
    tree = git("write-tree").decode().strip()
    require(tree == SPACE_TREE, "Unexpected Game Space source tree " + tree)
    git("apply", "--index", Path(__file__).resolve().with_name("display-readers.patch"))
    tree = git("write-tree").decode().strip()
    require(tree == READERS_TREE, "Unexpected frame and cache recovery tree " + tree)
    git("apply", "--index", Path(__file__).resolve().with_name("frame-queue.patch"))
    tree = git("write-tree").decode().strip()
    require(tree == REPLY_TREE, "Unexpected Wine frame queue tree " + tree)
    git("apply", "--index", Path(__file__).resolve().with_name("activation.patch"))
    tree = git("write-tree").decode().strip()
    require(tree == ACTIVATION_TREE, "Unexpected activation source tree " + tree)
    if lab_grid:
        patch = Path(__file__).resolve().parents[1] / "labs/dxmt/wine-grid.patch"
        git("apply", "--index", "--whitespace=error", patch)
        tree = git("write-tree").decode().strip()
        require(tree == BASE_GRID_TREE, "Unexpected DXMT display grid source tree " + tree)

    # The display patch is independent of the reserved-file fast path.
    git("apply", "--index", "--whitespace=error", Path(__file__).resolve().with_name("query-tail.patch"))
    tree = git("write-tree").decode().strip()
    if lab_grid:
        require(tree == QUERY_GRID_TREE, "Unexpected DXMT file view source tree " + tree)
        git("apply", "--index", "--whitespace=error", Path(__file__).resolve().with_name("read-tickets.patch"))
        tree = git("write-tree").decode().strip()
        require(tree == TICKET_GRID_TREE, "Unexpected DXMT read completion source tree " + tree)
        git("apply", "--index", "--whitespace=error", Path(__file__).resolve().with_name("ready-batches.patch"))
        tree = git("write-tree").decode().strip()
        require(tree == LAB_GRID_TREE, "Unexpected DXMT ready batch source tree " + tree)
        print("DXMT display grid", tree, flush=True)
    else:
        require(tree == POE_TREE, "Unexpected PoE 2 source tree " + tree)
        print("PoE 2", tree, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="New empty build location, created here")
    parser.add_argument("downloads", type=Path)
    parser.add_argument("--mirror", type=Path, help="Local repository containing all three pinned commits")
    parser.add_argument("--offline", action="store_true", help="Use only --mirror and the local patch cache")
    args = parser.parse_args()
    os.umask(0o077)
    assemble(args.source.resolve(), args.downloads.resolve(), args.mirror.resolve().as_uri() if args.mirror else None,
             args.offline)
