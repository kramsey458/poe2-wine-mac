"""Bind a locally built Wine engine to the assembled source tree and architecture."""
from __future__ import annotations

import hashlib
import json
import subprocess

from assemble import DISPLAY_TREE, POE_TREE, VERSION, require

RUNTIME = ("bin/wine", "bin/wineserver", "lib/wine/x86_64-unix/wine",
           "lib/wine/x86_64-unix/winemac.so", "lib/wine/x86_64-unix/ntdll.so",
           "lib/wine/x86_64-windows/ntdll.dll")
NAME = "poe-wine.json"


def manifest(engine, tree=POE_TREE):
    files = list(RUNTIME)
    wow = (engine / "lib/wine/i386-windows").exists()
    if wow:
        files += ["lib/wine/i386-windows/ntdll.dll", "lib/wine/x86_64-windows/wow64cpu.dll"]
    results = {}
    for relative in files:
        path = engine / relative
        require(path.is_file() and path.resolve() == path, "Missing Wine file " + relative)
        results[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return dict(wine=VERSION, tree=tree, wow64=wow, files=results)


def record(engine, source):
    # This records a local build. It is not a signature for untrusted downloads.
    env = dict(PATH="/usr/bin:/bin", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")
    git = ["/usr/bin/git", "-C", source]
    actual = subprocess.check_output([*git, "write-tree"], text=True, env=env).strip()
    require(actual == POE_TREE, "Incorrect Wine source snapshot")
    subprocess.run([*git, "diff", "--quiet"], env=env, check=True)
    with (engine / NAME).open("x") as fp:
        json.dump(manifest(engine), fp, indent=2, sort_keys=True)
        fp.write("\n")


def verify_build(engine, *, installed=False):
    path = engine / NAME
    require(path.is_file() and path.resolve() == path and path.stat().st_size < 8192,
            "Missing source build receipt. Build the engine using engine/build.py.")
    data = json.loads(path.read_bytes())
    allowed = (POE_TREE, DISPLAY_TREE) if installed else (POE_TREE,)
    require(isinstance(data, dict) and data.get("tree") in allowed
            and data == manifest(engine, data["tree"]), "This Wine build does not match a supported engine.")
    return data
