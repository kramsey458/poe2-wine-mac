#!/usr/bin/env python3
"""Switch only the DX12 graphics modules of one existing, approved lab session."""
import argparse
import importlib.util
import os
from pathlib import Path
import pwd
import subprocess
import sys
import tempfile
from contextlib import ExitStack

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
# Only reviewed recipes. Never take keys from a package or CLI. The first one is this checkout's own, so that
# every later version can update a profile that was built from it. RefreshCheck prints the line to add.
LEGACY = "b547756c91b80bb93dc11a7de3c7a10d35aee8d9ddfd5cb86366c97be81f5d3f"
PREDECESSORS = (
    "51bd86011d5198d36ea5168440c6b8535a7c2528b954b122732d69e278d7caaf",  # fight settings on by default
    "8dd40dabcc7d1b27b254b699c0d52715ddd829e00375fa6537924b7d886f0fa6",  # fight settings off by default
    "f3c7cf07c7409f82fec99a9edcb5d7f9f5113ce6386ed15b6e8758b8a0ff5862",  # heap payloads and queued completions
    "6cec3d4bee97d21d76351ad564295dfb786791dfa3aeb9c073e15d1b89273d42",  # 0.24.0
    "4c79371955bd4bdafb3089d62ee4e2b973878c1fa264cd562772cd2fc104a101",  # draw offsets
    "95298f2d3bc9358c111d1c1e216b7a51572b5bc91332767e743446b88d2d87e7",  # buffer views
    "f6f4c20ea9325dc70d2504cff89c90b1c78ed6fc54e02901a801e9bb42db95ba",  # texture views
    "ea70fdac41c32c4ad3f9a99ff0c4a101ce69d31656e2774cb8d737dae0ab603d",  # draw bindings
    "15b8ffd62dc819953edc9c40aa1f9578238f9af6d65c09a8775d202cb6d87a78",  # 0.23.0
    "a1630a2b1cb42e2274a7d3819cc7dd37e077f5134bf528bd4ed234f1fb193e11",  # empty Metal attachments
    "58c5913df3ee7e4247198278584003fd544d3c287f107094fb0e66f0a7ddc6bb",  # texture layouts
    "0ee6a9f09f85e28491b15aa171b3dcc741573917e1200cf78cc4bf00dde4043e",  # depth states
    "54480df8dfede4a110b932d4aa04084f5f3dfd5340a8aefd442dd1edda91e88e",  # command allocators
    "c0b41b31f0ce3cba63fc29f135da2bf19819ea9872a3e8c495592a2bac4f8809",  # 0.22.0
    "1dcb1c1ab3c06535a095191338cebb095903de300012174e92472e66e2a39823",  # shared shader readers
    "baa051815a5bba206bc9a1625a4457cee981f5b661d8789c4cf98c411a5b2d92",  # vertex dependency probes
    "3aeae631d11d80eeb9a758e5b431d5b8ca4acd8447a233eda71d319d51d2e864",  # 0.21.0
    "c6e96ee92fe5421997f494372db4abcd8832176c6f528a0bf93f5040cbb4d20c",  # 0.20.0
    "8444c64b154d459be1d5adeb37fff9261d5344fb38439fb37b74b7ee6be849d6",  # 0.19.5
    "55972da915383acebac30d06fbb6479d75d1be7eda1cb99c0bb340dbf84bebe8",  # 0.19.4
    "b470ae794283e3907bd26499514923f06e135802a4cf4cb3e72ea0c3e78947d6",  # 0.19.0 through 0.19.3
    LEGACY,  # 0.17 and 0.18
)


def local_module(name):
    path = HERE / (name + ".py")
    if path.resolve(strict=True) != path or not path.is_file():
        raise ValueError("Expected the local renderer controller sources.")
    spec = importlib.util.spec_from_file_location("renderer_" + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


desk, play, upgrade = (local_module(n) for n in ("desk", "play", "upgrade"))
generations = local_module("generations")
for name in ("assemble", "receipt"):
    if name in sys.modules:
        desk.need(Path(sys.modules[name].__file__).resolve() == REPO / "engine" / (name + ".py"),
                  "Another engine checkout is loaded.")
play.bind(REPO)


def recipe_key():
    return upgrade.sha(play.encode(play.recipe()))


def select(folder, key, root, digest, *, check_only=False):
    """Publish under the winning recipe. Previous remains a different profile."""
    path = folder / (key + ".json")
    old = desk.read(path)
    item = desk.entry(str(root), digest)
    wanted = [item] + [i for i in old if i["profile"] != str(root)][:1]
    desk.need(len(desk.encode(wanted)) <= 16384, "Choose a shorter profile path.")
    if not check_only and old != wanted:
        desk.save(path, wanted)


def attest_idle(folder, root, expected):
    """Verify the installed grid Wine host before using its wait-only server."""
    engine, prefix = root / "Wine", root / "Prefix"
    for directory in (engine, prefix):
        play.directory(directory)
    for path in ("lib/external", "lib/wine/i386-windows",
                 "lib/wine/x86_64-windows/nvapi64.dll", "lib/wine/x86_64-windows/nvngx.dll"):
        desk.need(not os.path.lexists(engine / path), "Only an unmodified x64 grid runtime is eligible.")
    receipt = play.receipt
    # Match a pinned grid tree and all its mandatory host files. The
    # approved build cannot supply paths, module names or executables.
    manifest = receipt.grid_manifest(engine, expected["tree"])
    desk.need(manifest == expected and manifest["wow64"] is False,
              "Installed Wine or its signed host differs from the approved build.")
    server = engine / "bin/wineserver"
    desk.need(server.stat().st_uid == os.getuid() and server.stat().st_nlink == 1
              and not server.stat().st_mode & 0o022 and os.access(server, os.X_OK)
              and play.probe.digest(server) == manifest["files"]["bin/wineserver"],
              "Unexpected Wine server.")
    identity = prefix.stat()
    # Same prefix identity as launch, without reading the account's Home or setup files.
    with tempfile.TemporaryDirectory(prefix=".idle-", dir=folder) as scratch:
        env = dict(PATH=play.probe.SYSTEM, HOME=scratch, CFFIXED_USER_HOME=scratch,
                   TMPDIR=scratch + "/", LANG="en_US.UTF-8", WINESERVER=str(server),
                   WINEPREFIX=str(prefix), WINEMSYNC="1", WINEDEBUG="-all")
        play.wait_idle(root, env, 10)
    desk.need(os.path.samestat(identity, prefix.lstat()) and
              play.probe.digest(server) == manifest["files"]["bin/wineserver"],
              "Session changed during the idle check.")
    return manifest, True


def dispatch_locked(folder, args):
    """Call from Desk while holding its menu lock. The helper owns session.lock."""
    root = upgrade.canonical(args.profile)
    desk.need(play.probe.local(root) == root, "Select a canonical lab session.")
    current = recipe_key()
    allowed = {current, *PREDECESSORS}
    engine = None
    pending = desk.choice(folder, desk.PENDING)
    desk.need(not pending or (args.action == "recover" and pending["profile"] == str(root)),
              "Recover the interrupted profile first.")

    def unchanged():
        desk.need(recipe_key() == current, "Checkout changed during the renderer operation.")

    def saved(key, digest):
        return desk.entry(str(root), digest) in desk.read(folder / (key + ".json"))

    def authorize(role, ref, data, key):
        nonlocal engine
        unchanged()
        desk.need(key in allowed and (role != "update" or key == current),
                  "Unrecognized or stale renderer recipe.")
        # Load only this checkout's code. Older keys authorize prior installations only.
        wine = data["wine"]
        desk.need(wine["tree"] in play.receipt.LAB_GRID_TREES and wine["wine"] == play.receipt.VERSION
                  and wine["wow64"] is False and data["dxc"] == play.probe.DXC
                  and data["cases"] == list(play.CASES), "Unsupported build proof.")
        if key == current and role != "update":
            verified = play.verify_stamp(Path(ref["path"]) / upgrade.STAMP, ref["digest"])
            desk.need(verified == data, "Current build proof changed.")
        if role in ("register", "active") or key != current:
            approved = saved(key, ref["digest"])
            # On a rollback the journal chooses an already approved generation.
            # A same-profile rebuild can rotate its older digest out of the menu.
            # Never apply this exception to an external or newly registered build.
            if not approved and role in ("original", "restore", "recovery"):
                retained = folder / "renderer-packages" / ref["digest"]
                same = any(item["profile"] == str(root) for item in desk.read(folder / (key + ".json")))
                finishing = pending == desk.entry(str(root), ref["digest"])
                approved = (Path(ref["path"]) == retained and
                            (finishing if role == "recovery" else same))
            desk.need(approved, "No matching retained Desk approval.")
        if engine is None:
            engine = wine
        desk.need(wine == engine, "A renderer update cannot change Wine.")

    def attest(target):
        unchanged()
        desk.need(target == root and engine is not None, "Unbound engine.")
        return attest_idle(folder, root, engine)

    def prepare_switch(key, target, digest):
        unchanged()
        desk.need(target == root and key in allowed, "Unknown renderer destination.")
        # Validate the destination before changing any live file.
        select(folder, key, target, digest, check_only=True)
        desk.choice(folder, desk.CURRENT)
        desk.save(folder / desk.PENDING, [desk.entry(str(target), digest)])
        desk.durable(folder)

    def publish(key, target, digest):
        unchanged()
        desk.need(target == root and key in allowed, "Invalid Desk publication.")
        select(folder, key, target, digest)
        desk.save(folder / desk.CURRENT, [desk.entry(str(root), digest)])

    options = {}
    if args.action in ("register", "update"):
        digest = args.source_sha256
        desk.need(upgrade.valid(digest), "Supply the retained builder digest.")
        package = upgrade.canonical(args.build)
        with ExitStack() as stack:
            _, data, key, _ = upgrade.package(stack, root, dict(path=str(package), digest=digest))
            authorize(args.action, dict(path=str(package), digest=digest), data, key)
        options.update(trusted=digest)
        if args.action == "register":
            matches = [k for k in allowed if saved(k, digest)]
            desk.need(len(matches) == 1, "Select the session's independently approved Desk build.")
            options["approved_recipe"] = matches[0]
        else:
            options["verify_current"] = play.verify_stamp

        options["package_path"] = generations.keep_package(folder, root, package, digest)

    result = upgrade.transact(folder, root, args.action, attest=attest, publish=publish,
                              authorize=authorize, prepare_switch=prepare_switch, **options)
    if args.action in ("update", "restore", "original", "recover"):
        (folder / desk.PENDING).unlink(missing_ok=True)
        desk.durable(folder)
    return result


def dispatch(folder, args):
    with desk.locked(folder):
        return dispatch_locked(folder, args)


def parse(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    sub = parser.add_subparsers(dest="action", required=True)
    for action in ("register", "update", "restore", "original", "recover"):
        item = sub.add_parser(action, allow_abbrev=False)
        item.add_argument("--profile", type=Path, required=True)
        if action in ("register", "update"):
            item.add_argument("--build", type=Path, required=True)
            item.add_argument("--source-sha256", required=True)
    return parser.parse_args(argv)


def main():
    args = parse()
    desk.need(sys.flags.isolated and sys.platform == "darwin" and os.uname().machine == "arm64"
              and os.getuid() != 0, "Use python3 -IB in a native macOS session.")
    folder = Path(pwd.getpwuid(os.getuid()).pw_dir) / ".poe2-dxmt-lab"
    result = dispatch(folder, args)
    print("Renderer operation completed.", args.action, result)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        raise SystemExit("Renderer stopped. " + str(exc)) from None
