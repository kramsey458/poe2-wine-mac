#!/usr/bin/env python3
"""Check the converted stage store against a mock converter, without a GPU, game or Wine.

The patched thunks are taken from the source tree, not copied into the test."""
import argparse
import hashlib
import os
from pathlib import Path
import random
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import time

OPTIONS = (  # shader options of our patches in the order of their bits, after the first five
    "SRV_RECORD_ROW",  # 53
    "SRV_NEAR_ZERO",  # 57
    "ZERO_ALPHA",  # 75
    "EARLY_DISCARD",  # 77
    "DEPTH_FIRST",  # 78
    "DEPTH_LESS",  # 78
    "NARROW_VARYINGS",  # 79
    "COUNT_PIXELS",  # 83
    "COUNT_EARLY",  # 83
    "QUAD_CORNERS",  # 84
)
FLAGS = 5 + len(OPTIONS)
VARIANTS, STORED, SHADERS = 54 + FLAGS, 50 + FLAGS, 6
HEAD = 288


def require(ok, message):
    if not ok:
        raise SystemExit("FAIL " + message)


def section(text, first, stop):
    require(text.count(first) == 1, "expected one " + first)
    start = text.index(first)
    return text[start:text.index(stop, start)] + "\n"


class Lab:
    def __init__(self, root, src, arch, sanitize):
        self.root, self.arch, self.serial = root, arch, 0
        bridge = (src / "winemetal/unix/winemetal_unix.c").read_text()
        (root / "thunks.inc").write_text(
            section(bridge, '#include "stage_store.h"', "static NTSTATUS\n_MTLCommandEncoder_setLabel(")
            + section(bridge, "static NTSTATUS\nthunk_SM50GetArgumentsInfo(", "static inline void *\nUInt32ToPtr("))
        shutil.copyfile(src / "winemetal/unix/stage_store.h", root / "stage_store.h")
        shutil.copyfile(src / "winemetal/airconv_thunks.h", root / "airconv_thunks.h")
        shutil.copyfile(src / "airconv/airconv_public.h", root / "airconv_public.h")
        options = section((root / "airconv_public.h").read_text(), "enum SM50_SHADER_FLAG {", "};")
        self.flags = re.findall(r"(SM50_SHADER_FLAG_\w+) = 1 << \d+,", options)
        require(len(self.flags) == options.count(" = ") == FLAGS and self.flags[5:]
                == ["SM50_SHADER_FLAG_" + name for name in OPTIONS], f"unknown shader options {self.flags}")
        self.first, self.second = (self.compile(name, sanitize) for name in ("first", "second"))

    def compile(self, build, sanitize):
        exe = self.root / build
        subprocess.run(["/usr/bin/clang", "-arch", self.arch, "-x", "objective-c", "-std=gnu17", "-O1", "-g", "-Wall", "-Wextra",
                        "-Werror", "-Wno-unused-function", "-Wno-unused-parameter", "-Wno-missing-field-initializers",
                        "-Wno-void-pointer-to-enum-cast", f'-DMOCK_BUILD="{build}"', "-DFLAGS=" + ",".join(self.flags), *(["-fsanitize=" + sanitize,
                        "-fno-sanitize-recover=all"] if sanitize else []), "-I", self.root,
                        Path(__file__).with_name("check59.c"), "-framework", "Foundation", "-o", exe], check=True, timeout=120)
        return exe

    def folder(self, name):
        self.serial += 1
        return self.root / f"{self.serial}-{name}"

    def start(self, folder, mode, *args, exe=None, **env):
        full = {"PATH": "/usr/bin:/bin", "DXMT_LAB_STAGE_STORE": mode, "MallocNanoZone": "0", **env}
        if folder:
            full["DXMT_LAB_STAGE_STORE_PATH"] = str(folder)
        return subprocess.Popen([exe or self.first, *map(str, args)], env=full, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def finish(self, process, ok=True):
        out, err = process.communicate(timeout=100)
        require((process.returncode == 0) == ok, f"exit {process.returncode}\n{out}{err}")
        row = {k: int(v) for k, v in re.findall(r"(\w+)=(\d+)", out)}
        row["log"] = err
        return row

    def run(self, folder, mode, *args, **env):
        return self.finish(self.start(folder, mode, *(args or ("x",)), **env))


def entries(folder):
    return sorted(p for p in folder.iterdir() if re.fullmatch("[0-9a-f]{64}", p.name))


def markers(folder):
    return [p for p in folder.iterdir() if re.fullmatch("distrust-[0-9a-f]{32}", p.name)]


def forge(path):
    # Wrong data with a valid checksum, as an incomplete key would leave behind.
    data = bytearray(path.read_bytes())
    data[-1] ^= 1
    data[40:72] = bytes(32)
    data[40:72] = hashlib.sha256(data).digest()
    path.write_bytes(data)


def kind(path):
    return int.from_bytes(path.read_bytes()[72:76], "little")


def cold(row, message="cold"):
    require(row["compiled"] == VARIANTS and row["hits"] == 0 and not row["mismatches"], f"{message}: {row}")


def warm(row, message="warm"):
    # Four variants are never stored: two unknown inputs, one failure, one preset output.
    require(row["compiled"] == VARIANTS - STORED and row["hits"] == STORED and not row["bad"] and not row["mismatches"],
            f"{message}: {row}")


def keys(lab):
    row = lab.run(None, "")
    require(row["compiled"] == VARIANTS and row["mode"] == 0 and "LABSTORE" not in row["log"], "off")
    require(lab.run(None, "yes")["mode"] == 0, "an unknown value stays off")
    store = lab.folder("keys")
    cold(lab.run(store, "reuse"))
    files = entries(store)
    require(len(files) == STORED + SHADERS and len(files) == len(list(store.iterdir())), "one entry for each distinct input")
    require(stat.S_IMODE(store.stat().st_mode) == 0o700 and all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in files), "private")
    before = {p.name: p.read_bytes() for p in files}
    row = lab.run(store, "reuse")
    warm(row)
    # The converter's own handle is only made for the four that are not stored.
    require(row["initialized"] == VARIANTS - STORED and row["stored"] == 0, f"warm conversions {row}")
    require(f"LABSTORE reuse lookups={STORED + 1} hits={STORED} " in row["log"], "final report")
    row = lab.run(store, "verify")
    require(row["compiled"] == VARIANTS and row["checked"] == STORED and not row["mismatches"], f"verify {row}")
    require({p.name: p.read_bytes() for p in entries(store)} == before, "hits do not rewrite entries")
    row = lab.run(store, "reuse", "t")
    require(row["hits"] == 2 * STORED and row["compiled"] == 2 * (VARIANTS - STORED), f"one handle used twice {row}")
    # Missing code with stored reflection needs the shader after its owner freed it.
    for p in entries(store):
        if kind(p) != 1:
            p.unlink()
    cold(lab.run(store, "reuse", "s"), "late conversion")
    warm(lab.run(store, "reuse", "s"), "after late conversion")
    print("keys ok")


def builds(lab):
    store = lab.folder("builds")
    cold(lab.run(store, "reuse"))
    cold(lab.run(store, "reuse", exe=lab.second), "another converter build must not reuse entries")
    require(len(entries(store)) == 2 * (STORED + SHADERS), "entries of both builds")
    warm(lab.run(store, "reuse"))
    warm(lab.run(store, "reuse", exe=lab.second))
    # Same build, different result. Only verification can see this.
    for env, what in ((dict(MOCK_SALT="1"), "converted code"), (dict(MOCK_REFLECT="1"), "reflection")):
        store = lab.folder("builds")
        cold(lab.run(store, "reuse"))
        process = lab.start(store, "verify", "x", **env)
        out, err = process.communicate(timeout=100)
        # MOCK_SALT also changes the test's own expectation, so a fresh result passes.
        require(process.returncode == 0 and "mismatch in " + what in err and "mode=1" in out, f"verify must report {what} {out}{err}")
        require(int(re.search(r"compiled=(\d+)", out)[1]) == VARIANTS, "verify returns fresh conversions")
    print("builds ok")


def distrust(lab):
    def off(row, message):
        require(row["compiled"] == VARIANTS and row["mode"] == row["hits"] == row["stored"] == 0
                and row["log"].count("LABSTORE distrusted") == 1 and str(store) in row["log"], f"{message}: {row}")

    for wanted in (1, 2, 4):  # reflection, stage, geometry
        store = lab.folder("distrust")
        cold(lab.run(store, "reuse"))
        cold(lab.run(store, "reuse", exe=lab.second))
        ours = lab.folder("ours")
        cold(lab.run(ours, "reuse"))
        ours = {p.name for p in entries(ours)}
        before = {p.name: p.read_bytes() for p in entries(store)}
        bad = next(p for p in entries(store) if p.name in ours and kind(p) == wanted)
        forge(bad)
        row = lab.run(store, "verify")
        require(row["compiled"] == VARIANTS and row["mismatches"] == 1, f"mismatch {row}")
        require(not bad.exists(), "a later launch would be given the wrong entry")
        require("disabled for this build. The entry was removed" in row["log"], f"mismatch report {row}")
        del before[bad.name]
        require({p.name: p.read_bytes() for p in entries(store)} == before and len(markers(store)) == 1, "only the wrong entry leaves")
        for mode in ("reuse", "verify", "reuse"):
            off(lab.run(store, mode), "a later launch must not trust this build")
        require({p.name: p.read_bytes() for p in entries(store)} == before, "a distrusted store is left alone")
        warm(lab.run(store, "reuse", exe=lab.second), "another build stays trusted")
        shutil.rmtree(store)
        cold(lab.run(store, "reuse"), "a new folder starts again")
        warm(lab.run(store, "reuse"), "after starting again")
    # Without room for the marker, the wrong entry must still go.
    store = lab.folder("unmarked")
    cold(lab.run(store, "reuse"))
    bad = next(p for p in entries(store) if kind(p) == 2)
    forge(bad)
    row = lab.run(store, "verify", MOCK_NO_MARKER="1")
    require(row["mismatches"] == 1 and not bad.exists() and not markers(store) and "this session only" in row["log"]
            and "The entry was removed" in row["log"], f"unwritable marker {row}")
    row = lab.run(store, "reuse")
    require(row["compiled"] == VARIANTS - STORED + 1 and row["hits"] == STORED - 1 and bad.exists(), f"after an unwritable marker {row}")
    warm(lab.run(store, "reuse"), "the removed entry was converted again")
    # Many processes may find mismatches at the same time.
    good = {p.name: p.read_bytes() for p in entries(store)}
    for p in entries(store):
        forge(p)
    wrong = {p.name: p.read_bytes() for p in entries(store)}
    rows = [lab.finish(p) for p in [lab.start(store, "verify", "x", 4) for _ in range(6)]]
    require(any(r["mismatches"] for r in rows) and all("could not" not in r["log"] for r in rows), f"concurrent mismatches {rows}")
    # One that had started before the marker may convert a removed entry again and store it. That entry is right.
    left = {p.name: p.read_bytes() for p in entries(store)}
    require(len(markers(store)) == 1 and len(list(store.iterdir())) == len(left) + 1, "one marker and no partial files")
    require(left != wrong and all(data in (wrong.get(name), good.get(name)) for name, data in left.items()),
            f"only wrong entries leave: {len(left)} of {len(wrong)}, {sum(left[n] == good.get(n) for n in left)} converted again")
    off(lab.run(store, "reuse"), "after concurrent mismatches")
    row = lab.run(lab.folder("marked"), "verify", "marked")
    require("disabled for this build" in row["log"], f"a marker from another process is as good {row}")
    # A process that is already running notices the marker of another one.
    name = markers(store)[0].name
    store = lab.folder("running")
    cold(lab.run(store, "reuse"))
    process = lab.start(store, "reuse", "x", 1, 1 << 30)
    try:
        time.sleep(.5)
        require(process.poll() is None, "still running")
        (store / name).touch()
        found = ""
        deadline = time.time() + 30
        while "distrusted" not in found and time.time() < deadline:
            found = process.stderr.readline()
        require("LABSTORE distrusted" in found, "a running process must notice the marker")
    finally:
        process.kill()
        process.communicate()
    print("distrust ok")


def damage(lab):
    store = lab.folder("damage")
    row = lab.run(store, "reuse", "damage")
    require(row["rejected"] == 2 * (HEAD + 40) + 1, f"every byte {row}")
    store = lab.folder("repair")
    cold(lab.run(store, "reuse"))
    rng = random.Random(59)
    for p in entries(store):
        data = bytearray(p.read_bytes())
        how = rng.randrange(4)
        if how == 0:
            data[rng.randrange(len(data))] ^= 1 << rng.randrange(8)
        elif how == 1:
            data = data[:rng.randrange(len(data))]
        elif how == 2:
            data = bytearray(len(data))
        else:
            data = bytearray(rng.randbytes(len(data))) if hasattr(rng, "randbytes") else bytearray(os.urandom(len(data)))
        p.write_bytes(data)
    row = lab.run(store, "reuse")
    require(row["compiled"] == VARIANTS and row["bad"] >= STORED and row["log"].count("damaged entry") == 1, f"repair {row}")
    warm(lab.run(store, "reuse"), "repaired")
    # Links and folders in place of entries. Nothing outside the store may change.
    files = entries(store)
    outside = lab.root / "outside"
    outside.write_text("keep")
    for i, p in enumerate(files):
        p.unlink()
        if i % 2:
            p.symlink_to(outside)
        else:
            p.mkdir()
    row = lab.run(store, "reuse")
    require(row["compiled"] == VARIANTS and outside.read_text() == "keep", f"foreign entries {row}")
    print("damage ok")


def writers(lab):
    store = lab.folder("writers")
    rows = [lab.finish(p) for p in [lab.start(store, "reuse", "x", 4) for _ in range(6)]]
    require(all(not r["bad"] and not r["mismatches"] and not r["unwritten"] for r in rows), f"concurrent writers {rows}")
    require(len(entries(store)) == STORED + SHADERS == len(list(store.iterdir())), "no partial files remain")
    warm(lab.run(store, "reuse"), "after concurrent writers")
    row = lab.run(store, "verify", "x", 4)
    require(row["checked"] == 4 * STORED, f"concurrent verify {row}")
    # A process may disappear at any point.
    store, rng = lab.folder("killed"), random.Random(5)
    for _ in range(25):
        process = lab.start(store, "reuse", "x", 4)
        time.sleep(rng.uniform(.005, .06))
        process.send_signal(signal.SIGKILL)
        process.communicate()
    row = lab.run(store, "reuse")
    require(not row["bad"], f"a killed writer left a damaged entry {row}")
    warm(lab.run(store, "reuse"), "after killed writers")
    print("writers ok")


def bound(lab):
    store = lab.folder("bound")
    store.mkdir(mode=0o700)
    keep = [store / name for name in ("notes.txt", "new-notes", "A" * 64, "0" * 63, "distrust-" + "0" * 32)]
    for p in keep:
        p.write_bytes(b"x" * 5000)
    stale, recent = store / "new-1-1", store / "new-1-2"
    for p in (stale, recent):
        p.write_bytes(b"x")
    os.utime(stale, (1, 1))
    row = lab.run(store, "reuse", DXMT_LAB_STAGE_STORE_MB="1", MOCK_BIG="1")
    cold(row, "bound")
    size = sum(p.stat().st_blocks * 512 for p in entries(store))
    require(8 << 20 <= size <= 16 << 20, f"bounded size {size}")
    require(all(p.read_bytes() == b"x" * 5000 for p in keep) and recent.exists() and not stale.exists(), "foreign files stay")
    # Old entries leave first, until a quarter of the bound is free.
    store = lab.folder("oldest")
    store.mkdir(mode=0o700)
    fill = [store / f"{i:064x}" for i in range(20)]
    for i, p in enumerate(fill):
        p.write_bytes(b"x" * (1 << 20))
        age = (7 * i) % 20
        os.utime(p, (time.time() - 1000 * (age + 1),) * 2)
    lab.run(store, "reuse", DXMT_LAB_STAGE_STORE_MB="16")
    require([(7 * i) % 20 < 12 for i in range(20)] == [p.exists() for p in fill], "the oldest entries leave first")
    # Use makes an entry recent.
    store = lab.folder("recent")
    cold(lab.run(store, "reuse"))
    old = time.time() - 9 * 86400
    for p in entries(store):
        os.utime(p, (old, old))
    warm(lab.run(store, "reuse"))
    require(all(p.stat().st_mtime > old + 86400 for p in entries(store)), "use refreshes an entry")
    require(lab.run(lab.folder("touches"), "reuse", "touches")["touched"] == 1, "delayed timestamps")
    print("bound ok")


def refusals(lab):
    def plain(row, message):
        require(row["compiled"] == VARIANTS and row["mode"] == 0 and "unavailable" in row["log"], f"{message}: {row}")

    plain(lab.run("relative", "reuse"), "relative path")
    shared = lab.folder("shared")
    shared.mkdir()
    shared.chmod(0o777)
    plain(lab.run(shared, "reuse"), "folder open to others")
    file = lab.root / "file"
    file.write_text("x")
    plain(lab.run(file, "reuse"), "not a folder")
    plain(lab.run(None, "reuse"), "no Apple cache folder")
    apple = lab.folder("apple")
    row = lab.run(None, "reuse", MOCK_APPLE_CACHE=str(apple / "com.apple.metal"))
    require(len(entries(apple / "stages")) == row["stored"] == STORED + SHADERS,
            f"default folder {len(entries(apple / 'stages'))} {row}")
    # Entries can be read but not written.
    locked = lab.folder("locked")
    cold(lab.run(locked, "reuse"))
    for p in entries(locked)[::2]:
        p.unlink()
    locked.chmod(0o500)
    row = lab.run(locked, "reuse")
    require(row["stored"] == 0 and row["unwritten"] and row["log"].count("cannot write") == 1, f"read only {row}")
    locked.chmod(0o700)
    print("refusals ok")


def pairs(lab):
    if lab.arch != "x86_64":
        return
    store = lab.folder("pairs")
    row = lab.run(store, "reuse", "p", 1)
    require(row["stored"] == len(entries(store)) == 14 + 13 + 1 and not row["mismatches"], f"paired cold {row}")
    require(lab.run(store, "reuse", "p", 1)["compiled"] == 0, "paired warm")
    files = [p for p in entries(store) if kind(p) != 1]
    # Leave every mix of a stored and a missing half.
    for seed in range(6):
        rng = random.Random(seed)
        for p in files:
            if p.exists() and rng.random() < .5:
                p.unlink()
        row = lab.run(store, "reuse", "ps", 1 + seed % 4)
        require(not row["bad"] and not row["mismatches"], f"paired mix {row}")
    row = lab.run(store, "verify", "p", 4)
    require(row["checked"] == row["compiled"] == 4 * 2 * VARIANTS, f"paired verify {row}")
    print("pairs ok")


def full_disk(lab):
    image, mount = lab.root / "small.dmg", lab.root / "small"
    mount.mkdir(mode=0o700)
    subprocess.run(["/usr/bin/hdiutil", "create", "-quiet", "-size", "12m", "-fs", "HFS+", "-volname", "stage-check", image], check=True)
    subprocess.run(["/usr/bin/hdiutil", "attach", "-quiet", "-nobrowse", "-mountpoint", mount, image], check=True)
    try:
        store = mount / "store"
        row = lab.run(store, "reuse", MOCK_BIG="1")
        cold(row, "full disk")
        require(row["unwritten"] and row["stored"] and row["log"].count("cannot write") == 1, f"full disk {row}")
        require(not [p for p in store.iterdir() if p.name.startswith("new-")], "partial files on a full disk")
        row = lab.run(store, "reuse", MOCK_BIG="1")
        require(row["hits"] and not row["bad"], f"reuse on a full disk {row}")
        print(f"full disk ok, {row['hits']} of {STORED} fit")
    finally:
        subprocess.run(["/usr/bin/hdiutil", "detach", "-quiet", mount], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Patched renderer src directory")
    parser.add_argument("--arch", choices=("arm64", "x86_64"), action="append", help="Default both")
    parser.add_argument("--full-disk", action="store_true", help="Also fill a private 12 MB disk image")
    args = parser.parse_args()
    src = args.source.resolve(strict=True)
    for arch in args.arch or ("arm64", "x86_64"):
        for sanitize in ("address,undefined", "thread"):
            with tempfile.TemporaryDirectory(prefix="stage-check-") as tmp:
                lab = Lab(Path(tmp).resolve(), src, arch, sanitize)
                print(arch, sanitize, flush=True)
                if sanitize == "thread":
                    writers(lab)
                    distrust(lab)
                    pairs(lab)
                    continue
                for step in (keys, builds, distrust, damage, writers, bound, refusals, pairs):
                    step(lab)
                if args.full_disk:
                    full_disk(lab)


if __name__ == "__main__":
    main()
