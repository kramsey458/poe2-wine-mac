"""Private retained renderers. The caller holds the Desk lock and owns approval."""
from contextlib import ExitStack
import ctypes
import hashlib
import importlib.util
import io
import os
from pathlib import Path
import stat
import sys


def _local_verifier():
    path = Path(__file__).resolve().with_name("upgrade.py")
    if path.resolve(strict=True) != path or not path.is_file():
        raise ValueError("Expected the local upgrade verifier")
    spec = importlib.util.spec_from_file_location("retained_upgrade", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


u = _local_verifier()


# Retain only the launcher receipt and all five builder artifacts.
_STORE = "renderer-packages"
_TREE = {u.STAMP: None, "driver": {u.SO: None, "obj": {"src": {
    n[:-4]: {n: None} for n in u.BUILT if n != u.SO}}}}


def _package_within(path, ancestor):
    # Path.resolve preserves case aliases on case-insensitive macOS volumes.
    count = len(ancestor.parts)
    return len(path.parts) >= count and Path(*path.parts[:count]).samefile(ancestor)


def _promote_package(parent, temporary, digest):
    # os.rename can silently replace an empty conflicting directory.
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        rename, flags = libc.renameatx_np, 4  # RENAME_EXCL
    elif sys.platform.startswith("linux"):
        rename, flags = libc.renameat2, 1  # RENAME_NOREPLACE
    else:
        raise OSError("Atomic exclusive rename required")
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    if rename(parent, os.fsencode(temporary), parent, os.fsencode(digest), flags):
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))


def _store_file(parent, name, source, expected, undo):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(name, flags, 0o600, dir_fd=parent)
    with os.fdopen(fd, "wb") as target:
        undo.callback(os.unlink, name, dir_fd=parent)
        h = hashlib.sha256()
        for chunk in iter(lambda: source.read(1 << 20), b""):
            h.update(chunk)
            u.need(target.write(chunk) == len(chunk), "Incomplete retained file")
        u.need(h.hexdigest() == expected, "Build changed during retention")
        target.flush()
        os.fchmod(fd, 0o400)
        os.fsync(fd)


def keep_package(folder, root, package_path, trusted):
    """Return the verified private package for a separately authorized stamp digest.

    Reuse never depends on the external builder directory. This routine has
    no approval or launch authority. It does not inspect the session contents.
    """
    u.need(u.valid(trusted), "Supply the retained builder digest")
    folder, root = u.canonical(folder), u.canonical(root)
    store = folder / _STORE
    target = store / trusted
    u.need(not _package_within(folder, root), "Keep Desk outside the session")

    with ExitStack() as stack:
        desk = u.directory(stack, folder, private=True)
        session = u.directory(stack, root, private=True)
        volume = os.fstat(session).st_dev
        u.need(os.fstat(desk).st_dev == volume, "Use one local volume")

        def bound(path, fd):
            u.need(u.canonical(path) == path and os.path.samestat(path.lstat(), os.fstat(fd))
                   and os.fstat(fd).st_dev == volume, "Retained package location changed")

        def check_tree(fd, tree):
            info = os.fstat(fd)
            u.need(info.st_dev == volume and stat.S_IMODE(info.st_mode) == 0o500
                   and set(os.listdir(fd)) == set(tree), "Unexpected retained directory")
            for name, child in tree.items():
                if child is None:
                    with u.opened(fd, name, private=True) as f:
                        info = os.fstat(f.fileno())
                        u.need(info.st_dev == volume and stat.S_IMODE(info.st_mode) == 0o400,
                               "Unexpected retained file")
                else:
                    check_tree(u.directory(stack, name, fd, private=True), child)

        def verify(path, fd):
            bound(folder, desk)
            bound(root, session)
            bound(store, base)
            bound(path, fd)
            check_tree(fd, _TREE)
            u.package(stack, root, dict(path=str(path), digest=trusted))
            bound(path, fd)

        try:
            base = u.directory(stack, _STORE, desk, private=True)
        except FileNotFoundError:
            base = None
        if base is not None:
            u.need(not _package_within(root, store), "Keep sessions outside the store")
            bound(store, base)
            try:
                existing = u.directory(stack, trusted, base, private=True)
            except FileNotFoundError:
                pass
            else:
                verify(target, existing)
                os.fsync(base)
                os.fsync(desk)
                return target

        source = u.canonical(package_path)
        u.need(not _package_within(folder, source) and not _package_within(source, root)
               and not _package_within(root, source) and (base is None or not _package_within(source, store)),
               "Keep the external build separate from the store and session")
        raw, data, _, files = u.package(stack, root, dict(path=str(source), digest=trusted))
        bound(folder, desk)
        bound(root, session)
        if base is None:
            os.mkdir(_STORE, 0o700, dir_fd=desk)
            base = u.directory(stack, _STORE, desk, private=True)
        bound(store, base)
        os.fsync(desk)
        temporary = ".stage-" + os.urandom(16).hex()
        undo = ExitStack()

        def create(parent, name):
            os.mkdir(name, 0o700, dir_fd=parent)
            undo.callback(os.rmdir, name, dir_fd=parent)
            return u.directory(stack, name, parent, private=True)

        def fill(fd, tree):
            for name, child in tree.items():
                if child is not None:
                    fill(create(fd, name), child)
                elif name == u.STAMP:
                    _store_file(fd, name, io.BytesIO(raw), trusted, undo)
                else:
                    with u.opened(files[name], name) as f:
                        _store_file(fd, name, f, data["sha256"][name], undo)
            undo.callback(os.fchmod, fd, 0o700)
            os.fchmod(fd, 0o500)
            os.fsync(fd)

        stage = create(base, temporary)
        try:
            fill(stage, _TREE)
            verify(store / temporary, stage)
            os.fsync(base)
            _promote_package(base, temporary, trusted)
            os.fsync(base)
            bound(root, session)
            bound(target, stage)
            return target
        finally:
            # Only undo this call's private stage if it was never promoted.
            # A late error after rename must never unlink the winning files.
            try:
                actual = os.stat(temporary, dir_fd=base, follow_symlinks=False)
                if os.path.samestat(actual, os.fstat(stage)):
                    undo.close()
            except OSError:
                pass
