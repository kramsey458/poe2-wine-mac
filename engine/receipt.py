"""Bind a locally built Wine engine to the assembled source tree and architecture."""
from __future__ import annotations

import json
import os
import plistlib
import subprocess

from assemble import (ACTIVATION_TREE, BASE_GRID_TREE, CACHE_TREE, DISPLAY_TREE, LAB_GRID_TREE, POE_TREE,
                      QUERY_GRID_TREE, QUEUE_TREE, READERS_TREE, REPLY_TREE, SPACE_TREE, TICKET_GRID_TREE, VERSION,
                      digest, require)

RELEASE = "0.6.3"
# The pinned grid engines share a file set. An existing profile stays on its
# own exact Wine build, including the file hashes, across renderer updates.
TICKET_TREES = (LAB_GRID_TREE, TICKET_GRID_TREE)
LAB_GRID_TREES = (*TICKET_TREES, QUERY_GRID_TREE, BASE_GRID_TREE)
HOST_TREES = (POE_TREE, ACTIVATION_TREE, REPLY_TREE, QUEUE_TREE, READERS_TREE, SPACE_TREE)
GAME_APP = "lib/wine/x86_64-unix/PoE2Wine.app"
GAME_ID = "org.poe2-wine-mac.game"
GAME_INFO = dict(CFBundleIdentifier=GAME_ID, CFBundleExecutable="wine", CFBundlePackageType="APPL",
                 LSMinimumSystemVersion="26.0", LSApplicationCategoryType="public.app-category.games")
RUNTIME = ("bin/wine", "bin/wineserver", "lib/wine/x86_64-unix/wine",
           "lib/wine/x86_64-unix/winemac.so", "lib/wine/x86_64-unix/ntdll.so",
           "lib/wine/x86_64-windows/ntdll.dll")
NAME = "poe-wine.json"


def verify_host(app):
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    require(isinstance(info, dict) and all(info.get(key) == value for key, value in GAME_INFO.items())
            and info.get("LSSupportsGameMode") is True and "LSUIElement" not in info
            and os.access(app / "Contents/MacOS/wine", os.X_OK), "Invalid Wine game host.")
    result = subprocess.run(["/usr/bin/codesign", "--verify", "--strict", "--deep",
                             "-R=identifier " + json.dumps(GAME_ID), app], stderr=subprocess.PIPE)
    require(not result.returncode, "Invalid Wine game host signature.")


def manifest(engine, tree=POE_TREE):
    files = list(RUNTIME)
    wow = (engine / "lib/wine/i386-windows").exists()
    if wow:
        files += ["lib/wine/i386-windows/ntdll.dll", "lib/wine/x86_64-windows/wow64cpu.dll"]
    # Installed 0.1 and 0.2 launchers still pin the original file list for rollback.
    if tree in HOST_TREES or tree in LAB_GRID_TREES:
        files += [GAME_APP + "/Contents/Info.plist", GAME_APP + "/Contents/MacOS/wine",
                  "lib/wine/x86_64-unix/dnsapi.so", "lib/wine/x86_64-windows/dnsapi.dll"]
        if wow:
            files.append("lib/wine/i386-windows/dnsapi.dll")
    results = {}
    for relative in files:
        path = engine / relative
        require(path.is_file() and path.resolve() == path, "Missing Wine file " + relative)
        results[relative] = digest(path)
    if tree in HOST_TREES or tree in LAB_GRID_TREES:
        verify_host(engine / GAME_APP)
    return dict(wine=VERSION, tree=tree, wow64=wow, files=results)


def grid_manifest(engine, tree):
    require(tree in LAB_GRID_TREES, "Unrecognized lab Wine source tree.")
    return manifest(engine, tree)


def record(engine, source, *, lab_grid=False):
    # This records a local build. It is not a signature for untrusted downloads.
    env = dict(PATH="/usr/bin:/bin", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")
    git = ["/usr/bin/git", "-C", source]
    actual = subprocess.check_output([*git, "write-tree"], text=True, env=env).strip()
    require(actual == (LAB_GRID_TREE if lab_grid else POE_TREE), "Incorrect Wine source snapshot")
    subprocess.run([*git, "diff", "--quiet"], env=env, check=True)
    data = manifest(engine, actual)
    with (engine / NAME).open("x") as fp:
        json.dump(data, fp, indent=2, sort_keys=True)
        fp.write("\n")


def verify_build(engine, *, installed=False, lab_grid=False):
    path = engine / NAME
    require(path.is_file() and path.resolve() == path and path.stat().st_size < 8192,
            "Missing source build receipt. Build the engine using engine/build.py.")
    data = json.loads(path.read_bytes())
    # A lab build must never be promoted by a normal setup or rollback.
    require(not (lab_grid and installed), "A lab engine cannot be installed by the release launcher.")
    allowed = LAB_GRID_TREES if lab_grid else (POE_TREE,)
    if installed:
        allowed = HOST_TREES + (CACHE_TREE, DISPLAY_TREE)
    require(isinstance(data, dict) and data.get("tree") in allowed
            and data == manifest(engine, data["tree"]), "This Wine build does not match a supported engine.")
    return data
