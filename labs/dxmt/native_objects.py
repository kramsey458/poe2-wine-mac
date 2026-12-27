"""Optional trusted-local object reuse for labs/dxmt/native.py, Apple Clang only.

build(cache, output, prefix, units, env, jobs) returns (objects, rebuilt_names).
units is an ordered iterable of (source_path, [compiler, *flags]). Use native.py's
sanitized environment, fresh private output/experiment and immutable LLVM/SDK
installation. Keep cache private and stable across runs. Never import a cache.
A writer who controls this directory can replace both objects and digests.
"""
from concurrent.futures import ThreadPoolExecutor
import fcntl
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile


def sha(data):
    return hashlib.sha256(data).hexdigest()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def inventory(base):
    # A depfile misses a new header earlier in a search path, and __has_include.
    require(base.resolve(strict=True) == base and base.is_dir(), f"Invalid input root {base}")
    names = []
    for here, dirs, files in os.walk(base, onerror=raise_error):
        for name in dirs + files:
            p = Path(here) / name
            require(not p.is_symlink(), f"Linked compiler input {p}")
            names.append(str(p.relative_to(base)))
    return sha(os.fsencode("\0".join(sorted(names))))


def raise_error(error):
    raise error


def dependencies(raw):
    # Clang -MT tu emits one rule, continuation lines, Make escaping and $$.
    text = raw.decode().replace("\\\n", " ").rstrip("\n")
    require(text.startswith("tu: ") and not any(ord(c) < 32 for c in text),
            "Unexpected Clang depfile")
    # Apostrophes are literal in Make. A shell parser can silently select a
    # different existing file. Fail closed on unrecognised backslash escaping.
    words = text[4:].replace("\\ ", "\0").replace("\\#", "#").replace("$$", "$")
    require("\\" not in words, "Unsupported Clang path")
    return sorted({os.path.normpath(n.replace("\0", " ")) for n in words.split(" ") if n})


def cache_path(path, *separate):
    cache = Path(os.path.abspath(path))
    require(Path(path).resolve() == cache, "Linked object cache")
    for p in separate:
        require(p.resolve() == p and cache != p and cache not in p.parents
                and p not in cache.parents, "Keep the cache separate from inputs and output")
    return cache


def build(cache, output, prefix, units, env, jobs):
    cache = cache_path(cache, output, prefix)
    cache.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(cache, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    try:
        st = os.fstat(fd)
        require(st.st_uid == os.getuid() and not st.st_mode & 0o077,
                "Use a private, owned object cache")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return _build(cache, output, prefix, list(units), env, jobs)
    finally:
        os.close(fd)


def _build(cache, out, prefix, units, env, jobs):
    root, inc = out / "experiment", prefix / "include"
    stems = [src.stem for src, _ in units]
    require(len(set(s.casefold() for s in stems)) == len(stems), "Duplicate object names")

    def tool(*cmd):
        return subprocess.check_output(cmd, env=env, cwd=out, text=True).strip()

    clang = "/usr/bin/clang++"
    driver = Path(tool("/usr/bin/xcrun", "--find", "clang++"))
    sdk = Path(tool("/usr/bin/xcrun", "--show-sdk-path"))
    version = driver.stat()
    identity = [2, os.uname().release, str(driver), version.st_ino, version.st_ctime_ns,
                tool(clang, "--version"), str(sdk),
                tool("/usr/bin/xcrun", "--show-sdk-build-version"),
                sorted((k, v) for k, v in env.items() if k != "CLANG_MODULE_CACHE_PATH"),
                str(inc), inventory(root), inventory(inc)]
    external = (inc, sdk, driver.parent.parent)

    @lru_cache(None)
    def content(name):
        p = Path(name)
        require(".." not in p.parts, "Invalid prerequisite")
        if p.is_absolute():
            require(any(base in p.parents for base in external), f"Unexpected dependency {p}")
        else:
            require(p.parts[0] == "experiment", f"Unexpected dependency {p}")
            p = out / p
        return sha(p.read_bytes())

    def compile_one(unit):
        src, flags = unit
        source = str(src.relative_to(out))
        require(".." not in src.parts and src.is_relative_to(root) and str(flags[0]) == clang,
                "Unexpected source or compiler")
        # Relative spelling keeps __FILE__ and depfiles stable across fresh outputs.
        args = [str(Path(a).relative_to(out)) if Path(a).is_relative_to(root) else str(a)
                for a in flags]
        obj = out / (src.stem + ".o")
        dep, log = obj.with_suffix(".d"), obj.with_suffix(".log")
        require(not any(os.path.lexists(p) for p in (obj, dep, log)), "Expected fresh build output")
        args += ["-Werror=date-time", "-MD", "-MF", dep.name, "-MT", "tu", "-c", source, "-o", obj.name]
        key = sha(json.dumps([identity, args]).encode())
        record = cache / (obj.name + ".entry")

        def proof(deps, data):
            require(source in deps, "Source absent from depfile")
            return sha(json.dumps([key, [(n, content(n)) for n in deps], sha(data)]).encode())

        if os.path.lexists(record):
            s = record.lstat()
            require(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and s.st_uid == os.getuid(),
                    f"Unsafe cache entry {record}")
            try:
                header, data = record.read_bytes().split(b"\n", 1)
                old, deps, expected = json.loads(header)
                if (old == key and data and isinstance(deps, list)
                        and all(isinstance(n, str) and n for n in deps)
                        and proof(deps, data) == expected):
                    with obj.open("xb") as stream:
                        stream.write(data)
                    return obj, False
            except (ValueError, TypeError, IndexError, FileNotFoundError):
                pass  # Missing dependency or interrupted/damaged record. Recompile.

        with log.open("x") as stream:
            code = subprocess.run(args, cwd=out, env=env, stderr=stream).returncode
        require(code == 0, f"Compiler error in {src.name}, see {log}")
        data = obj.read_bytes()
        deps = dependencies(dep.read_bytes())
        header = json.dumps([key, deps, proof(deps, data)]).encode()
        with tempfile.TemporaryDirectory(dir=cache) as temp:
            tmp = Path(temp) / "record"
            tmp.write_bytes(header + b"\n" + data)
            os.replace(tmp, record)
        return obj, True

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        results = list(pool.map(compile_one, units))
    return [p for p, _ in results], [p.name for p, rebuilt in results if rebuilt]
