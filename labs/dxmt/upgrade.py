"""Opt-in local graphics repair. Call transact() while holding Desk's menu lock.

Only trusted builder digests authorize registration and updates. There is no
automatic discovery of packages or profiles, or execution of configuration.
"""
from contextlib import ExitStack
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat

STAMP = "dxmt-source.json"
INHIBIT = b"Renderer transaction in progress. Use Recover.\n"
PE = ("dxgi.dll", "d3d12.dll", "winemetal.dll")
SO = "winemetal.so"
BUILT = (*PE, "d3d11.dll", SO)
RECIPE = ("format", "dxmt", "directx", "inputs")
REFERENCE = "e45f6c936ac61e241c40b86a49f1ac59706de68bb392b32d5be5b8e1ed585ca0"
FLAGS = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW


def need(condition, message):
    if not condition:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def valid(value):
    return isinstance(value, str) and bool(re.fullmatch("[a-f0-9]{64}", value))


def encode(obj):
    return (json.dumps(obj, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def parse(raw):
    value = json.loads(raw)
    need(type(value) is dict and encode(value) == raw, "Invalid canonical record")
    return value


def canonical(path):
    path = Path(path)
    blocked = {"prefix", "drive_c", "dosdevices", ".wine", "games", "applications", "application support"}
    need(path.is_absolute() and not any(c.casefold() in blocked or c.casefold().endswith(".app")
         for c in path.parts) and path.resolve(strict=True) == path, "Use canonical local lab paths")
    return path


def directory(stack, path, parent=None, private=False):
    fd = os.open(path, FLAGS | os.O_DIRECTORY, dir_fd=parent)
    stack.callback(os.close, fd)
    s = os.fstat(fd)
    need(s.st_uid == os.getuid() and not s.st_mode & (0o077 if private else 0o022),
         "Unexpected directory owner or permissions")
    return fd


def opened(parent, name, private=False):
    fd = os.open(name, FLAGS, dir_fd=parent)
    try:
        s = os.fstat(fd)
        need(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and s.st_uid == os.getuid()
             and not s.st_mode & (0o077 if private else 0o022), "Unsafe managed file")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def read(parent, name, private=False, limit=16384):
    with opened(parent, name, private) as f:
        raw = f.read(limit + 1)
    need(0 < len(raw) <= limit, "Unexpected receipt size")
    return raw


def digest(parent, name):
    h = hashlib.sha256()
    with opened(parent, name) as f:
        for part in iter(lambda: f.read(1 << 20), b""):
            h.update(part)
        need(f.tell() > 0, "Empty driver")
    return h.hexdigest()


def replace(desk, parent, name, raw, mode=0o600):
    # Private staging stays out of the installed tree. No write through links.
    tmp = ".render-" + os.urandom(16).hex()
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode, dir_fd=desk)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
            f.flush()
            os.fchmod(f.fileno(), mode)
            os.fsync(f.fileno())
        os.replace(tmp, name, src_dir_fd=desk, dst_dir_fd=parent)
        os.fsync(parent)
        if parent != desk:
            os.fsync(desk)
    finally:
        try:
            os.unlink(tmp, dir_fd=desk)
        except FileNotFoundError:
            pass


def reference(value):
    return (type(value) is dict and set(value) == {"path", "digest"} and valid(value["digest"])
            and isinstance(value["path"], str) and Path(value["path"]).is_absolute())


def pending_set(value):
    return (type(value) is dict and set(value) == {"stamp", "files"} and valid(value["stamp"])
            and type(value["files"]) is dict and set(value["files"]) == set(BUILT)
            and all(valid(x) for x in value["files"].values()))


def within(path, parent):
    # Path.resolve() can preserve a case alias on macOS.
    length = len(parent.parts)
    return len(path.parts) >= length and Path(*path.parts[:length]).samefile(parent)


def package(stack, root, ref):
    """Read only the named stamp and fixed builder outputs from an external package."""
    need(reference(ref), "Expected a retained local build digest")
    folder = canonical(ref["path"])
    need(not within(folder, root) and not within(root, folder),
         "Keep retained packages separate from the session")
    base = directory(stack, folder, private=True)
    raw = read(base, STAMP)
    need(sha(raw) == ref["digest"], "Retained package changed")
    data = parse(raw)
    need(set(data) == {*RECIPE, "wine", "sha256", "dxc", "cases"}
         and data["format"] == "local-dxmt-2" and data["cases"] == ["draw", "companion", "dxil"]
         and valid(data["dxc"]) and valid(data["inputs"])
         and all(isinstance(data[k], str) and re.fullmatch("[0-9a-f]{40}", data[k])
                 for k in ("dxmt", "directx")), "Unsupported build recipe")
    hashes, wine = data["sha256"], data["wine"]
    need(type(wine) is dict and set(wine) == {"wine", "tree", "wow64", "files"}
         and wine["wow64"] is False and type(hashes) is dict
         and set(hashes) == set(BUILT) and all(valid(x) for x in hashes.values())
         and hashes[SO] != REFERENCE, "Unsupported engine or graphics modules")
    driver = directory(stack, "driver", base)
    src = directory(stack, "src", directory(stack, "obj", driver))
    files = {n: driver if n == SO else directory(stack, n[:-4], src) for n in BUILT}
    need(all(digest(files[n], n) == hashes[n] for n in BUILT), "Build output changed")
    key = sha(encode({k: data[k] for k in RECIPE}))
    return raw, data, key, files


def record_name(root):
    # A session and its private Desk must be on the same volume. Case aliases
    # must never create a second journal for the same live session.
    return f"renderer-{root.stat().st_ino:x}.json"


def transact(folder, root, action, *, attest, publish, package_path=None, trusted=None,
             approved_recipe=None, verify_current=None, authorize=None, prepare_switch=None):
    """Register, update, restore or recover one explicitly approved local session.

    Caller holds Desk's lock. This function takes session.lock and never relocks
    Desk. attest(root) returns (fresh verified lab-grid manifest, idle_bool).
    publish(recipe_key, root, digest) must durably select that Desk approval or
    raise. verify_current(path, digest) is play.verify_stamp for an update.
    authorize(role, reference, stamp_data, recipe_key) applies Desk policy
    to each retained package before trusting its data or running any idle check.
    """
    need(action in ("register", "update", "restore", "original", "recover"), "Unknown renderer operation")
    need(callable(attest) and callable(publish), "Require trusted Desk callbacks")
    folder, root = canonical(folder), canonical(root)
    need(not within(folder, root), "Keep Desk outside the session")
    with ExitStack() as stack:
        desk = directory(stack, folder, private=True)
        session = directory(stack, root, private=True)
        lock = stack.enter_context(opened(session, "session.lock", private=True))
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        paths = ("Wine/lib/wine/x86_64-unix", "Wine/lib/wine/x86_64-windows",
                 "Prefix/drive_c/windows/system32")
        def branch(context, path):
            fd = session
            for part in path.split("/"):
                fd = directory(context, part, fd)
            return fd
        unix, windows, system = (branch(stack, path) for path in paths)
        targets = [(unix, SO)] + [(fd, n) for fd in (windows, system) for n in PE]
        need(len({os.fstat(f).st_dev for f in (session, desk, windows, unix, system)}) == 1,
             "Use one local volume")
        need(len({os.fstat(f).st_ino for f in (session, desk, windows, unix, system)}) == 5,
             "Unexpected destination aliases")
        anchor = [os.fstat(f).st_ino for f in (session, lock.fileno(), unix, windows, system)]
        name = record_name(root)

        def approved(ref, role):
            bundle = package(stack, root, ref)
            if authorize is not None:
                authorize(role, ref, bundle[1], bundle[2])
            return bundle

        def guard(info):
            manifest, idle = attest(root)
            need(idle is True and manifest == info["wine"], "Session busy or Wine identity changed")
            need(os.path.samestat(folder.lstat(), os.fstat(desk))
                 and os.path.samestat(root.lstat(), os.fstat(session))
                 and os.path.samestat((root / "session.lock").lstat(), os.fstat(lock.fileno())),
                 "Session binding changed")
            with ExitStack() as check:
                need(all(os.path.samestat(os.fstat(branch(check, p)), os.fstat(fd))
                         for p, fd in zip(paths, (unix, windows, system))), "Managed folder changed")

        def check_install(bundle, other=None):
            raw, data, _, _ = bundle
            allowed = [sha(raw)]
            if other:
                allowed += [sha(INHIBIT), other["stamp"]]
            need(sha(read(session, STAMP)) in allowed, "Unexpected installed launcher receipt")
            for fd, n in targets:
                actual = digest(fd, n)
                need(actual == data["sha256"][n] or (other and actual == other["files"][n]),
                     "Unexpected installed graphics bytes")

        def save():
            replace(desk, desk, name, encode(state))

        def change_set(bundle):
            return {"stamp": sha(bundle[0]), "files": bundle[1]["sha256"]}

        def apply(bundle):
            replace(desk, session, STAMP, INHIBIT)
            for fd, n in targets:
                expected = bundle[1]["sha256"][n]
                actual = digest(fd, n)
                if actual == expected:
                    continue
                need(actual in (old[1]["sha256"][n], state["pending"]["files"][n]),
                     "Graphics bytes changed during installation")
                with opened(bundle[3][n], n) as stream:
                    payload = stream.read()
                need(sha(payload) == expected, "Package changed during installation")
                replace(desk, fd, n, payload, 0o700)
            need(all(digest(f, n) == bundle[1]["sha256"][n] for f, n in targets),
                 "Graphics replacement failed")

        if action in ("register", "update"):
            need(package_path is not None and valid(trusted), "Supply the trusted local build")
            proposed = dict(path=str(package_path), digest=trusted)
        if action == "register":
            need(not os.path.lexists(folder / name), "Session is already registered")
            old = approved(proposed, "register")
            need(old[2] == approved_recipe, "Approval belongs to another recipe")
            guard(old[1])
            check_install(old)
            state = dict(version=1, anchor=anchor, original=proposed, active=proposed,
                         previous=None, pending=None)
            save()
            return proposed["digest"]

        state = parse(read(desk, name, private=True, limit=65536))
        need(set(state) == {"version", "anchor", "original", "active", "previous", "pending"}
             and state["version"] == 1 and state["anchor"] == anchor
             and reference(state["active"]) and reference(state["original"])
             and (state["previous"] is None or reference(state["previous"]))
             and (state["pending"] is None or pending_set(state["pending"])), "Invalid session record")
        old = approved(state["active"], "recovery" if action == "recover" and state["pending"] else "active")
        guard(old[1])
        if action == "recover":
            check_install(old, state["pending"])
            if state["pending"] is None:
                return state["active"]["digest"]
            # A cut right after the initial journal or final receipt can leave
            # the complete winning installation intact. Do not inhibit it again.
            if read(session, STAMP) == old[0] and all(
                    digest(fd, n) == old[1]["sha256"][n] for fd, n in targets):
                guard(old[1])
                publish(old[2], root, state["active"]["digest"])
                os.fsync(desk)
                guard(old[1])
                check_install(old)
                state["pending"] = None
                save()
                return state["active"]["digest"]
            apply(old)
            winner = old
        else:
            need(state["pending"] is None, "Recover the interrupted renderer switch first")
            check_install(old)
            if action in ("restore", "original"):
                proposed = state["previous" if action == "restore" else "original"]
                need(proposed is not None, "No retained prior renderer")
            winner = approved(proposed, action)
            need(old[1]["wine"] == winner[1]["wine"] and old[0] != winner[0],
                 "Choose a different driver for the identical Wine build")
            def current():
                if action == "update":
                    need(callable(verify_current) and verify_current(
                        Path(proposed["path"]) / STAMP, proposed["digest"]) == winner[1],
                        "Use the verified current build recipe")
            current()
            # Reserve working room for replacements and a recovery attempt.
            # This is an early refusal, not a guarantee against concurrent writes.
            vfs = os.fstatvfs(desk)
            def size(bundle):
                return sum(os.stat(n, dir_fd=bundle[3][n], follow_symlinks=False).st_size
                           for _, n in targets)
            need(vfs.f_bavail * vfs.f_frsize >= size(old) + size(winner) + (16 << 20),
                 "Free disk space for a renderer update and rollback.")
            if prepare_switch:
                prepare_switch(winner[2], root, proposed["digest"])
            guard(old[1])
            check_install(old)
            state["pending"] = change_set(winner)
            save()
            need(read(session, STAMP) == old[0], "Unexpected installed launcher receipt")
            apply(winner)
            # Reopen both packages by their retained names before committing.
            approved(state["active"], "active")
            approved(proposed, action)
            current()
            guard(winner[1])
            state.update(previous=state["active"], active=proposed, pending=change_set(old))
            save()  # Commit point. Recovery always reinstalls state["active"].

        guard(winner[1])
        publish(winner[2], root, state["active"]["digest"])
        os.fsync(desk)
        guard(winner[1])
        need(read(session, STAMP) == INHIBIT, "Unexpected installed launcher receipt")
        replace(desk, session, STAMP, winner[0])
        guard(winner[1])
        check_install(winner)
        state["pending"] = None
        save()
        return state["active"]["digest"]
