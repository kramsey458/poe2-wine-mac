"""Verify and import local Apple evaluation components into a new engine."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess

# A release is an inseparable set of framework, support library and PE/Unix
# bridges for one architecture. Do not mix an older bridge into a newer kit.
VERSION = "4.0b4"
BRIDGES = {
    "d3d10": "ef638db45fd7ca5e17da00cc2cf694bcd1f3d13a2ebc5ce3ff8f1c208b2db5f9",
    "d3d11": "ea1c3fbb49a4f2dec7568acd33340eeb018fb0ac1f6f03373846d962dd194185",
    "d3d12": "e46c65863f03947090d80f50d44ec70af6ec6189bd30f8da369e2069e6049eb3",
    "d3d12core": "cfc6ccf82ed332e795565a721c8cf48a854ad268fa96cfd0688953318833865b",
    "dxgi": "ad8cc082eb733f868cce2fe5ec7213385b3fd420f2fb513faca70dfd7ec384a2",
    "nvapi64": "def0c80b7bccce6463115dd320d3992c5c1e2f36a77affcc9cb48c1f7c1c12e9",
    "nvngx": "4b487e06d38bea1feaa3ac3db6fbfc15b03e583e67a944a13cf4470fbeeb4d11",
}
SIGNED = {
    "D3DMetal.framework": ("com.apple.D3DMetal", "beb7b420cc60d0b1691158e7fc9875821391129d5984e0567268a1bb5de6a083"),
    "libd3dshared.dylib": ("com.apple.libd3dshared", "359b318b6496b158289904fd672f45d975922bf26ab4f0a4ecf90e53d4f873ac"),
}
SHARED = "../../external/libd3dshared.dylib"
NOTICES = {
    "Acknowledgements.rtf": "6f3aa835f6d0d06f89997d0a346a209e39a8105521fd939e096c5b24dc0cb0a6",
    "License.rtf": "5abb2d059be217663b00e8fd37e14411d374e11d17e3b744eebd49b8d17118c8",
}


def checked(path, sha):
    if not path.is_file() or path.resolve() != path or path.stat().st_size > 256 * 1024 * 1024:
        raise ValueError("Missing local file " + path.name)
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    if digest.hexdigest() != sha:
        raise ValueError(f"Unexpected {path.name}. Choose all files from Apple {VERSION}.")


def verify(lib, original):
    for name, digest in NOTICES.items():
        checked((lib.parent.parent if original else lib / "external") / name, digest)
    for filename, (identity, expected) in SIGNED.items():
        item = lib / "external" / filename
        if item.resolve() != item:
            raise ValueError("Use an unmodified Apple evaluation environment")
        binary = item / "Versions/A/D3DMetal" if item.suffix == ".framework" else item
        checked(binary, expected)
        subprocess.run(["/usr/bin/codesign", "--verify", "--strict", "-R=anchor apple and identifier " +
                        json.dumps(identity), item], check=True)
    info = lib / "external/D3DMetal.framework/Versions/A/Resources/Info.plist"
    if plistlib.loads(info.read_bytes()).get("CFBundleVersion") != VERSION:
        raise ValueError("This release supports Apple " + VERSION)
    for name, digest in BRIDGES.items():
        variant = "nvngx-on-metalfx" if original and name == "nvngx" else name
        checked(lib / f"wine/x86_64-windows/{variant}.dll", digest)
        link = lib / f"wine/x86_64-unix/{variant}.so"
        if not link.is_symlink() or os.readlink(link) != SHARED:
            raise ValueError("Unexpected Unix bridge for " + name)


def stage(lib, engine, *, original=True):
    verify(lib, original=original)
    target = engine / "lib"
    if any(item.resolve() != item for item in (target, target / "wine/x86_64-windows", target / "wine/x86_64-unix")):
        raise ValueError("Expected a local Wine build")
    (target / "external").mkdir()
    for name in NOTICES:
        notices = lib.parent.parent if original else lib / "external"
        shutil.copyfile(notices / name, target / "external" / name)
    for name in SIGNED:
        subprocess.run(["/usr/bin/ditto", lib / "external" / name, target / "external" / name], check=True)
    for name in BRIDGES:
        source_name = "nvngx-on-metalfx" if original and name == "nvngx" else name
        dest = target / f"wine/x86_64-windows/{name}.dll"
        if dest.is_symlink() or dest.exists() != (name not in ("nvapi64", "nvngx")):
            raise ValueError("Unexpected Wine component " + name)
        shutil.copyfile(lib / f"wine/x86_64-windows/{source_name}.dll", dest)
        (target / f"wine/x86_64-unix/{name}.so").symlink_to(SHARED)
    verify(target, original=False)
