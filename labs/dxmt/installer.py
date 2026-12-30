#!/usr/bin/env python3
"""Get the game client out of the official Windows installer, without Windows and without running the installer.

The installer changes with every version, so there is no fixed checksum. Its signature takes that place, checked
the way Windows does: the file has the digest that was signed, the signature fits a certificate of Grinding Gear
Games, and macOS trusts that certificate for signing programs. The client inside has a signature of its own and
passes the same check. Both are downloaded files, so every offset and size is checked before it is used.
"""
from collections import namedtuple
import hashlib
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile

COMPANY = b"Grinding Gear Games Limited"
LIMIT = 512 << 20  # The installer has about 30 MB, the client about 90 MB.
SYSTEM = dict(PATH="/usr/bin:/bin:/usr/sbin:/sbin", LC_ALL="C")
SEQUENCE, SET, INTEGER, OCTETS, NAME = 0x30, 0x31, 2, 4, 6
# Object identifiers in the form in which they are stored.
SIGNED_DATA = bytes.fromhex("2a864886f70d010702")
PROGRAM = bytes.fromhex("2b060104018237020104")
SHA256 = bytes.fromhex("608648016503040201")
RSA = (bytes.fromhex("2a864886f70d010101"), bytes.fromhex("2a864886f70d01010b"))
CONTENT, DIGEST = bytes.fromhex("2a864886f70d010903"), bytes.fromhex("2a864886f70d010904")
COUNTRY, ORGANIZATION, COMMON = b"\x55\x04\x06", b"\x55\x04\x0a", b"\x55\x04\x03"

Node = namedtuple("Node", "tag start body end")


def need(ok, message="This is not the original file from Grinding Gear Games."):
    if not ok:
        raise ValueError(message)


def field(form, data, at):
    need(0 <= at <= len(data) - struct.calcsize(form))
    return struct.unpack_from(form, data, at)


def read(path):
    need(path.is_file() and not path.is_symlink() and path.stat().st_size <= LIMIT)
    return path.read_bytes()


# ---- Signature ----

def node(data, at, end):
    """One DER element that lies completely before end."""
    need(at + 2 <= end)
    tag, size, body = data[at], data[at + 1], at + 2
    need(tag & 31 != 31)
    if size & 128:
        count = size & 127
        need(0 < count < 5 and body + count <= end)
        size = int.from_bytes(data[body:body + count], "big")
        need(size >= 128 and size >> 8 * (count - 1))  # Only the shortest form is DER.
        body += count
    need(body + size <= end)
    return Node(tag, at, body, body + size)


def inside(data, parent, *tags):
    """The elements in another one. With tags, exactly these. None stands for any tag."""
    found, at = [], parent.body
    while at < parent.end:
        found.append(node(data, at, parent.end))
        at = found[-1].end
    need(not tags or len(found) == len(tags) and all(t in (None, n.tag) for t, n in zip(tags, found)))
    return found


def whole(data, item):
    return data[item.start:item.end]


def content(data, item):
    return data[item.body:item.end]


def algorithm(data, item):
    parts = inside(data, item)
    need(parts and parts[0].tag == NAME)
    return content(data, parts[0])


def person(data, name):
    """The entries of a certificate's subject. None of them may appear twice."""
    entries = {}
    for group in inside(data, name):
        need(group.tag == SET)
        for entry in inside(data, group):
            key, value = inside(data, entry, NAME, None)
            need(content(data, key) not in entries)
            entries[content(data, key)] = content(data, value)
    return entries


def program_digest(data):
    """Where the signature starts, and the digest of everything before it, without the three fields that signing changes."""
    need(data[:2] == b"MZ")
    pe, = field("<I", data, 60)
    need(field("<4s", data, pe) == (b"PE\0\0",))
    room, = field("<H", data, pe + 20)
    header = pe + 24
    kind, = field("<H", data, header)
    need(kind in (0x10b, 0x20b))
    count = header + (92 if kind == 0x10b else 108)
    entry = count + 4 + 4 * 8  # The fifth directory points to the signature.
    need(field("<I", data, count)[0] > 4 and entry + 8 <= header + room)
    at, size = field("<II", data, entry)
    # The signature has to be the end of the file. Nothing can hide behind it.
    need(entry + 8 <= at and 8 < size <= 1 << 20 and at + size == len(data))
    checksum = header + 64
    digest = hashlib.sha256(data[:checksum])
    digest.update(data[checksum + 4:entry])
    digest.update(memoryview(data)[entry + 8:at])
    return at, digest.digest()


def signature(data):
    """Everything that has to be checked with the signer's key: the certificates, signer first, the signed part and its signature."""
    at, digest = program_digest(data)
    length, revision, kind = field("<IHH", data, at)
    need((revision, kind) == (0x200, 2) and 8 < length <= len(data) - at and len(data) - at - length < 8)
    blob = data[at + 8:]
    top = node(blob, 0, len(blob))
    need(top.tag == SEQUENCE and len(blob) - top.end < 16 and not any(blob[top.end:]))
    form, outer = inside(blob, top, NAME, 0xa0)
    need(content(blob, form) == SIGNED_DATA)
    _, _, subject, chain, signers = inside(blob, *inside(blob, outer, SEQUENCE), INTEGER, SET, SEQUENCE, 0xa0, SET)
    form, box = inside(blob, subject, NAME, 0xa0)
    need(content(blob, form) == PROGRAM)
    statement, = inside(blob, box, SEQUENCE)
    _, info = inside(blob, statement, SEQUENCE, SEQUENCE)
    method, value = inside(blob, info, SEQUENCE, OCTETS)
    need(algorithm(blob, method) == SHA256 and content(blob, value) == digest)
    # One signer, who signed the digest of exactly this statement.
    signer, = inside(blob, signers, SEQUENCE)
    parts = inside(blob, signer)
    need([p.tag for p in parts[:6]] == [INTEGER, SEQUENCE, SEQUENCE, 0xa0, SEQUENCE, OCTETS] and len(parts) <= 7)
    _, who, method, attributes, scheme, signed = parts[:6]
    need(algorithm(blob, method) == SHA256 and algorithm(blob, scheme) in RSA)
    values = {}
    for attribute in inside(blob, attributes):
        key, box = inside(blob, attribute, NAME, SET)
        need(content(blob, key) not in values)
        values[content(blob, key)] = [content(blob, v) for v in inside(blob, box)]
    need(values.get(CONTENT) == [PROGRAM] and values.get(DIGEST) == [hashlib.sha256(content(blob, statement)).digest()])
    # The signer's own certificate has the named issuer and number, and it belongs to the company.
    first, others = [], []
    for certificate in inside(blob, chain):
        need(certificate.tag == SEQUENCE)
        fields = inside(blob, inside(blob, certificate, SEQUENCE, SEQUENCE, 3)[0])
        need([f.tag for f in fields[:7]] == [0xa0, INTEGER] + [SEQUENCE] * 5)
        if whole(blob, fields[3]) + whole(blob, fields[1]) == content(blob, who):
            first.append(certificate)
            name = person(blob, fields[5])
        else:
            others.append(certificate)
    need(len(first) == 1 and len(others) < 8)
    need((name.get(ORGANIZATION), name.get(COMMON), name.get(COUNTRY)) == (COMPANY, COMPANY, b"NZ"))
    # The attributes are signed as a plain set, not with the tag that they carry in the file.
    return [whole(blob, c) for c in first + others], b"\x31" + blob[attributes.start + 1:attributes.end], content(blob, signed)


def check(path, roots=()):
    """Accept a program only with a valid signature of Grinding Gear Games. An expired certificate is refused too.

    Returns the bytes that were checked, so that nobody has to read the file a second time."""
    data = read(path)
    chain, statement, signed = signature(data)
    with tempfile.TemporaryDirectory() as tmp:
        tmp, names = Path(tmp), []
        for name, part in [("statement", statement), ("signed", signed), *((f"{n}.cer", c) for n, c in enumerate(chain))]:
            (tmp / name).write_bytes(part)
        def run(*cmd):
            return subprocess.run(cmd, cwd=tmp, env=SYSTEM, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        key = run("/usr/bin/openssl", "x509", "-inform", "DER", "-in", "0.cer", "-pubkey", "-noout")
        need(key.returncode == 0)
        (tmp / "key").write_bytes(key.stdout)
        need(run("/usr/bin/openssl", "dgst", "-sha256", "-verify", "key", "-signature", "signed", "statement").returncode == 0)
        for n in range(len(chain)):
            names += ["-c", f"{n}.cer"]
        for root in roots:  # Only the tests have a root of their own.
            names += ["-r", root]
        # No network. The installer brings the certificate in between, and macOS has the root.
        need(run("/usr/bin/security", "verify-cert", *names, "-p", "codeSign", "-L", "-q").returncode == 0,
             "macOS does not trust the signature of this file. Check that the date of your Mac is right.")
    return data


# ---- Contents ----

def stream(data, wanted):
    """One stream of an MSI file, which is a small file system: sectors, chained by a table."""
    need(data[:8] == bytes.fromhex("d0cf11e0a1b11ae1"))
    shift, = field("<H", data, 30)
    need(shift in (9, 12))
    size, none = 1 << shift, 0xfffffffa
    tables, first = field("<II", data, 44)
    small, _, _, more, _ = field("<IIIII", data, 56)
    need(tables <= len(data) >> shift)

    def sector(number):
        need((number + 2) << shift <= len(data) + size - 1 and (number + 1) << shift < len(data))
        return data[(number + 1) << shift:(number + 2) << shift]

    def numbers(raw):
        need(len(raw) == size)
        return struct.unpack(f"<{size // 4}I", raw)

    where = list(field("<109I", data, 76))
    while more < none:
        need(len(where) < tables + 109 + size)
        *entries, more = numbers(sector(more))
        where += entries
    where = [n for n in where if n < none]
    need(len(where) == tables)
    table = [n for number in where for n in numbers(sector(number))]

    def chain(number, limit):
        parts = []
        while number < none:
            need(number < len(table) and len(parts) * size < limit)
            parts.append(sector(number))
            number = table[number]
        return b"".join(parts)

    entries = chain(first, 1 << 20)
    for at in range(0, len(entries) - 127, 128):
        length, kind = field("<HB", entries, at + 64)
        if kind != 2 or not 2 < length <= 64 or plain(entries[at:at + length - 2]) != wanted:
            continue
        start, amount = field("<IQ", entries, at + 116)
        need(small <= amount <= len(data))
        found = chain(start, amount)
        need(len(found) >= amount)
        return found[:amount]
    need(False, "The installer looks different from what this version knows.")


def plain(name):
    """MSI packs two letters of a stream name into one character."""
    letters, text = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz._", ""
    for code in struct.unpack(f"<{len(name) // 2}H", name[:len(name) // 2 * 2]):
        if 0x3800 <= code < 0x4800:
            text += letters[code - 0x3800 & 63] + letters[code - 0x3800 >> 6]
        elif 0x4800 <= code < 0x4840:
            text += letters[code - 0x4800]
        else:
            text += chr(code)
    return text


def member(archive, name, target):
    """One file out of a CAB archive, unpacked by macOS itself."""
    with target.open("xb") as output:
        need(subprocess.run(["/usr/bin/bsdtar", "-xOf", archive, name], env=SYSTEM, stdin=subprocess.DEVNULL,
                            stdout=output, stderr=subprocess.DEVNULL).returncode == 0 and 0 < target.stat().st_size <= LIMIT,
             "The installer looks different from what this version knows.")


def package(data):
    """The archive with the game. The installer's own section says where it is."""
    pe, = field("<I", data, 60)
    count, = field("<H", data, pe + 6)
    room, = field("<H", data, pe + 20)
    for n in range(count):
        at = pe + 24 + room + 40 * n
        if field("<8s", data, at)[0] == b".wixburn":
            header, = field("<I", data, at + 20)
            magic, version, _, _, _, end, size, form, archives, _, length = field("<II16s8I", data, header)
            need((magic, version, form, archives) == (0xf14300, 2, 1, 2), "The installer looks different from what this version knows.")
            start = end + size
            need(field("<4s", data, start) == (b"MSCF",) and start + length <= len(data))
            return data[start:start + length]
    need(False, "The installer looks different from what this version knows.")


def unpack(installer, folder, roots=()):
    """Leave the folder that the installer would leave: the client and an empty archive, which its own patcher fills."""
    data = check(installer, roots)
    with tempfile.TemporaryDirectory(dir=folder.parent) as tmp:
        tmp = Path(tmp)
        (tmp / "outer.cab").write_bytes(package(data))
        member(tmp / "outer.cab", "a0", tmp / "game.msi")
        (tmp / "inner.cab").write_bytes(stream(read(tmp / "game.msi"), "Core.cab"))
        game = tmp / "game"
        game.mkdir()
        member(tmp / "inner.cab", "GAMEEXE", game / "PathOfExile.exe")
        check(game / "PathOfExile.exe", roots)
        (game / "Content.ggpk").touch()
        os.rename(game, folder)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        check(Path(sys.argv[1]).resolve())
    except (OSError, ValueError, subprocess.SubprocessError) as problem:
        raise SystemExit(str(problem))
    print("Signed by", COMPANY.decode())
