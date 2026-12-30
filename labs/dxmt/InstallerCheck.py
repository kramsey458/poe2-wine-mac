#!/usr/bin/env python3
"""Offline tests of the installer check. An invented installer, signed with keys made here. No download, Wine or game."""
import datetime
import hashlib
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import installer
import newgame

SUBJECT = "/C=NZ/L=Auckland/O=Grinding Gear Games Limited/CN=Grinding Gear Games Limited"


def der(tag, *parts):
    data = b"".join(parts)
    size = len(data)
    raw = size.to_bytes((size.bit_length() + 7) // 8, "big")
    return bytes((tag,)) + (bytes((size,)) if size < 128 else bytes((128 | len(raw),)) + raw) + data


def program(machine, body, section=None):
    """A small program with one section. body(start) gives its bytes and an extra header for the section's place."""
    wide = machine == 0x8664
    room = 240 if wide else 224
    start = 512
    data = bytearray(start)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 60, 128)
    struct.pack_into("<4sHHIIIHH", data, 128, b"PE\0\0", machine, 1, 0, 0, 0, room, 0)
    struct.pack_into("<H", data, 152, 0x20b if wide else 0x10b)
    struct.pack_into("<I", data, 152 + (108 if wide else 92), 16)
    struct.pack_into("<8sIIIIIIHHI", data, 152 + room, section or b".text", 512, 4096, 512, start, 0, 0, 0, 0, 0)
    data += body
    return data + bytes(-len(data) % 8)


class Keys:
    """A root, a signer below it, and signers that must be refused."""
    def __init__(self, folder):
        self.folder = folder
        (folder / "root.cnf").write_text("[req]\ndistinguished_name=n\n[n]\n[x]\nbasicConstraints=critical,CA:TRUE\nkeyUsage=critical,keyCertSign\n")
        self.run("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "root.key", "-out", "root.pem", "-days", "30", "-subj", "/CN=Test Root",
                 "-config", "root.cnf", "-extensions", "x")
        for name, subject, use, start, end in (("good", SUBJECT, "codeSigning", -5, 20), ("other", "/C=NZ/O=Someone/CN=Grinding Gear Games Limited", "codeSigning", -5, 20),
                                               ("web", SUBJECT, "serverAuth", -5, 20), ("old", SUBJECT, "codeSigning", -9, -2)):
            self.run("req", "-new", "-newkey", "rsa:2048", "-nodes", "-keyout", name + ".key", "-out", name + ".csr", "-subj", subject)
            (folder / (name + ".ext")).write_text(f"[x]\nbasicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage={use}\n")
            (folder / "index.txt").write_text("")
            (folder / "serial").write_text("%02X\n" % (16 + len(list(folder.glob("*.cer")))))
            (folder / "ca.cnf").write_text(f"[ca]\ndefault_ca=c\n[c]\ndatabase={folder}/index.txt\nserial={folder}/serial\nnew_certs_dir={folder}\n"
                                           "default_md=sha256\npolicy=p\n[p]\ncountryName=optional\nlocalityName=optional\norganizationName=optional\ncommonName=supplied\n")
            day = lambda n: (datetime.datetime.utcnow() + datetime.timedelta(days=n)).strftime("%y%m%d%H%M%SZ")
            self.run("ca", "-batch", "-notext", "-config", "ca.cnf", "-cert", "root.pem", "-keyfile", "root.key", "-in", name + ".csr", "-out", name + ".pem",
                     "-extfile", name + ".ext", "-extensions", "x", "-startdate", day(start), "-enddate", day(end))
            self.run("x509", "-in", name + ".pem", "-outform", "DER", "-out", name + ".cer")

    def run(self, *cmd):
        return subprocess.run(["/usr/bin/openssl", *cmd], cwd=self.folder, check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout

    def sign(self, data, who="good", claim=None, attribute=None, chain=None, tail=b""):
        """The file with a signature like the one of a Windows program. The options forge one part of it."""
        data = bytearray(data)
        entry = 152 + (112 if data[152:154] == b"\x0b\x02" else 96) + 32
        sha = der(6, installer.SHA256)
        algorithm = der(0x30, sha, b"\5\0")
        digest = hashlib.sha256(data[:216] + data[220:entry] + data[entry + 8:]).digest()
        statement = der(0x30, der(6, installer.PROGRAM), b"\5\0") + der(0x30, algorithm, der(4, claim or digest))
        attributes = (der(0x30, der(6, installer.CONTENT), der(0x31, der(6, installer.PROGRAM)))
                      + der(0x30, der(6, installer.DIGEST), der(0x31, der(4, attribute or hashlib.sha256(statement).digest()))))
        (self.folder / "attributes").write_bytes(der(0x31, attributes))
        signed = self.run("dgst", "-sha256", "-sign", who + ".key", "attributes")
        cert = (self.folder / (who + ".cer")).read_bytes()
        fields = installer.inside(cert, installer.inside(cert, installer.node(cert, 0, len(cert)))[0])
        issuer = installer.whole(cert, fields[3]) + installer.whole(cert, fields[1])
        signer = der(0x30, b"\2\1\1", der(0x30, issuer), algorithm, der(0xa0, attributes), der(0x30, der(6, installer.RSA[0]), b"\5\0"), der(4, signed))
        blob = der(0x30, der(6, installer.SIGNED_DATA), der(0xa0, der(0x30, b"\2\1\1", der(0x31, algorithm), der(
            0x30, der(6, installer.PROGRAM), der(0xa0, der(0x30, statement))), der(0xa0, *(chain or [cert])), der(0x31, signer)))) + tail
        blob += bytes(-len(blob) % 8)
        struct.pack_into("<II", data, entry, len(data), len(blob) + 8)
        return bytes(data) + struct.pack("<IHH", len(blob) + 8, 0x200, 2) + blob


def cab(**files):
    """An archive without compression."""
    names = b"".join(struct.pack("<IIHHHH", len(data), sum(map(len, list(files.values())[:n])), 0, 0, 0, 32) + name.encode() + b"\0"
                     for n, (name, data) in enumerate(files.items()))
    data = b"".join(files.values())
    blocks = [data[n:n + 32768] for n in range(0, len(data), 32768)]
    start = 36 + 8 + len(names)
    body = b"".join(struct.pack("<IHH", 0, len(b), len(b)) + b for b in blocks)
    return (struct.pack("<4sIIIIIBBHHHHH", b"MSCF", 0, start + len(body), 0, 44, 0, 3, 1, 1, len(files), 0, 0, 0)
            + struct.pack("<IHH", start, len(blocks), 0) + names + body)


def msi(name, data, turn=False):
    """A file system with one stream, in sectors of 512 bytes. With turn, its sectors are stored backwards."""
    count = -(-len(data) // 512)
    tables = -(-(count + 1) // 126) + 1
    first = tables + 1
    order = list(range(first, first + count))
    if turn:
        order.reverse()
    table = [0xfffffffd] * tables + [0xfffffffe] + [0] * count
    for here, after in zip(order, order[1:] + [0xfffffffe]):
        table[here] = after
    table += [0xffffffff] * (tables * 128 - len(table))
    head = bytearray(512)
    head[:8] = bytes.fromhex("d0cf11e0a1b11ae1")
    struct.pack_into("<HHHHH", head, 24, 62, 3, 0xfffe, 9, 6)
    struct.pack_into("<IIIIIIII", head, 44, tables, tables, 0, 4096, 0xfffffffe, 0, 0xfffffffe, 0)
    struct.pack_into("<109I", head, 76, *range(tables), *[0xffffffff] * (109 - tables))
    label = name.encode("utf-16le") + b"\0\0"
    entry = label.ljust(64, b"\0") + struct.pack("<HBB", len(label), 2, 1) + bytes(48) + struct.pack("<IQ", order[0], len(data))
    sectors = {n: data[k * 512:k * 512 + 512].ljust(512, b"\0") for k, n in enumerate(order)}
    return bytes(head) + struct.pack(f"<{len(table)}I", *table) + (bytes(128) + entry).ljust(512, b"\0") + b"".join(sectors[n] for n in sorted(sectors))


class Case(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.folder = Path(cls.tmp.name).resolve()
        cls.keys = Keys(cls.folder)
        cls.roots = [cls.folder / "root.pem"]
        cls.client = cls.keys.sign(program(0x8664, os.urandom(70000)))

    def bundle(self, client, turn=False, name="Core.cab"):
        """An installer around a client, unsigned."""
        inner = cab(a0=msi(name, cab(GAMEDATA=b"", GAMEEXE=client), turn))
        first = cab(u0=b"x")
        base = 1024  # The outer parts follow the section with their sizes.
        header = struct.pack("<II16s9I", 0xf14300, 2, b"", base, 0, base + len(first), 0, 1, 2, len(first), len(inner), 0)
        return program(0x14c, header.ljust(512, b"\0") + first + inner, b".wixburn")

    def refused(self, data, words="not the original"):
        path = self.folder / "refused.exe"
        path.write_bytes(data)
        with self.assertRaisesRegex(ValueError, words):
            installer.check(path, self.roots)


class Signature(Case):
    def test_a_good_signature(self):
        for data in (self.client, self.keys.sign(program(0x14c, b"abc"))):
            path = self.folder / "good.exe"
            path.write_bytes(data)
            installer.check(path, self.roots)
        with self.assertRaisesRegex(ValueError, "does not trust"):
            installer.check(path)  # macOS does not know the root of this test.

    def test_every_changed_part_is_noticed(self):
        at = installer.program_digest(self.client)[0]
        entry = 152 + 112 + 32
        for place in (2, 130, 300, 600, 40000, at - 1):
            data = bytearray(self.client)
            data[place] ^= 1
            self.refused(data)
        # Signing changes the checksum, so it is the one field that may differ.
        data = bytearray(self.client)
        data[216] ^= 1
        (self.folder / "sum.exe").write_bytes(data)
        installer.check(self.folder / "sum.exe", self.roots)
        # Whatever changes in the signature itself is refused, or it is one of the few bytes that nobody signs.
        free = 0
        for place in range(at, len(self.client), 7):
            data = bytearray(self.client)
            data[place] ^= 0x41
            try:
                (self.folder / "any.exe").write_bytes(data)
                installer.check(self.folder / "any.exe", self.roots)
                free += 1
            except ValueError:
                pass
        self.assertLessEqual(free, 2)
        for data in (self.client + b"12345678", self.client[:-8], self.client[:at], self.client[:300], b"MZ", b""):
            self.refused(data)
        data = bytearray(self.client)
        struct.pack_into("<II", data, entry, 0, 0)
        self.refused(data)

    def test_forged_signatures(self):
        plain = program(0x8664, b"other program")
        sign = self.keys.sign
        self.refused(sign(plain, claim=bytes(32)))
        self.refused(sign(plain, attribute=bytes(32)))
        self.refused(sign(plain, tail=b"hidden"))
        self.refused(sign(plain, who="other"))
        self.refused(sign(plain, who="web"), "does not trust")
        self.refused(sign(plain, who="old"), "does not trust")
        good, web = ((self.folder / (n + ".cer")).read_bytes() for n in ("good", "web"))
        self.refused(sign(plain, chain=[good, good]))
        self.refused(sign(plain, chain=[web]))
        self.refused(sign(plain, chain=[good, b"\x30\x03\2\1\1"]))
        # The signature of a genuine file on another one.
        at, room = installer.program_digest(self.client)[0], 152 + 112 + 32
        other = bytearray(program(0x8664, b"x" * (at - 512)))
        other[room:room + 8] = self.client[room:room + 8]
        self.refused(bytes(other) + self.client[at:])

    def test_a_self_made_root_in_the_file_does_not_help(self):
        root = self.keys.run("x509", "-in", "root.pem", "-outform", "DER")
        path = self.folder / "self.exe"
        path.write_bytes(self.keys.sign(program(0x8664, b"x"), chain=[(self.folder / "good.cer").read_bytes(), root]))
        with self.assertRaisesRegex(ValueError, "does not trust"):
            installer.check(path)

    def test_der(self):
        for bad in (b"", b"\x30", b"\x30\5\0", b"\x30\x80\0\0", b"\x30\x81\5" + bytes(5), b"\x30\x82\0\x90" + bytes(144), b"\x3f\1\0", b"\x30\x85" + bytes(9)):
            with self.assertRaises(ValueError):
                installer.node(bad, 0, len(bad))


class Contents(Case):
    def test_unpack(self):
        for turn in (False, True):
            path, target = self.folder / "setup.exe", self.folder / f"game-{turn}"
            path.write_bytes(self.keys.sign(self.bundle(self.client, turn)))
            self.assertEqual(installer.check(path, self.roots), path.read_bytes())
            installer.unpack(path, target, self.roots)
            self.assertEqual((target / "PathOfExile.exe").read_bytes(), self.client)
            self.assertEqual((sorted(p.name for p in target.iterdir()), (target / "Content.ggpk").stat().st_size), (["Content.ggpk", "PathOfExile.exe"], 0))

    def test_nothing_is_left_of_a_bad_one(self):
        path, target = self.folder / "bad.exe", self.folder / "bad"
        before = set(self.folder.iterdir()) | {path}
        for data in (self.bundle(self.client), self.keys.sign(self.bundle(self.client[:-9] + b"changed..")), self.keys.sign(self.bundle(self.client, name="Other")),
                     self.keys.sign(program(0x14c, b"no installer"))):
            path.write_bytes(data)
            with self.assertRaises(ValueError):
                installer.unpack(path, target, self.roots)
            self.assertEqual({p for p in self.folder.iterdir() if p.suffix not in ("", ".csr")} | before, before)
            self.assertFalse(target.exists())

    def test_damaged_file_systems_end(self):
        good = msi("Core.cab", bytes(range(256)) * 40)
        self.assertEqual(installer.stream(good, "Core.cab"), bytes(range(256)) * 40)
        for place in [*range(24, 100, 2), *range(512, len(good), 61)]:
            for value in (0, 1, 0x7fffffff, 0xfffffffd):
                data = bytearray(good)
                struct.pack_into("<I", data, min(place, len(data) - 4), value)
                try:
                    installer.stream(bytes(data), "Core.cab")
                except ValueError:
                    pass
        for size in range(0, len(good), 97):
            with self.assertRaises(ValueError):
                installer.stream(good[:size], "Core.cab")

    def test_sizes_are_limited_before_any_work(self):
        good, start = msi("Core.cab", bytes(5000)), time.monotonic()
        for tables in (1000, 0xffffffff):
            data = bytearray(good)
            struct.pack_into("<I", data, 44, tables)
            struct.pack_into("<II", data, 68, 0, 1)  # The list of tables goes on in a sector that points to itself.
            struct.pack_into("<I", data, 512 + 127 * 4, 0)
            with self.assertRaises(ValueError):
                installer.stream(bytes(data), "Core.cab")
        self.refused(self.keys.sign(program(0x8664, b"x"), chain=[der(0x30) * 600000]))
        self.assertLess(time.monotonic() - start, 5)

    def test_packed_names(self):
        self.assertEqual(installer.plain(struct.pack("<2H", 0x3800 + 12 + (50 << 6), 0x4800 + 62)), "Co.")


class NewGame(Case):
    def test_only_an_empty_archive_beside_a_signed_client_is_accepted(self):
        sys.path.insert(0, str(HERE.parents[1] / "setup"))
        import client
        usual = client.regular
        self.addCleanup(setattr, client, "regular", usual)
        looks = []
        newgame.admit(client, lambda path: (looks.append(path), installer.check(path, self.roots)))
        game = self.folder / "Path of Exile 2"
        game.mkdir()
        archive, exe = game / "Content.ggpk", game / "PathOfExile.exe"
        with self.assertRaises(ValueError):
            client.identify(game)
        archive.touch()
        with self.assertRaises(ValueError):
            client.identify(game)
        exe.write_bytes(self.client)
        for _ in range(3):
            self.assertEqual(client.identify(game), "import")
        self.assertEqual(looks, [exe])
        drive = self.folder / "drive"
        drive.mkdir()
        client.import_client(game, drive)
        self.assertEqual(client.identify(drive / client.GAME), "import")
        self.assertEqual((drive / client.GAME / "PathOfExile.exe").read_bytes(), self.client)
        # The first start may leave other files before the patcher writes to the archive.
        (game / "logs").mkdir()
        self.assertEqual(client.identify(game), "import")
        (game / "steam_api64.dll").touch()
        with self.assertRaises(ValueError):
            client.identify(game)
        (game / "steam_api64.dll").unlink()
        exe.write_bytes(self.client[:-1] + b"x")
        with self.assertRaises(ValueError):
            client.identify(game)
        # Once there is anything in the archive, the signature is not asked for. That is the usual check.
        looks.clear()
        archive.write_bytes(b"x")
        self.assertEqual((client.identify(game), looks), ("import", []))
        archive.unlink()
        archive.symlink_to(self.folder / "root.key")
        with self.assertRaises(ValueError):
            client.identify(game)
        for other in ("PathOfExile.exe", "bink2w64.dll"):
            (game / other).write_bytes(b"")
            with self.assertRaises(ValueError):
                client.regular(game / other)

    def test_it_is_play_with_the_same_recipe(self):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import newgame, desk; play = newgame.load(); "
                "before = play.recipe if hasattr(play, 'recipe') else 0; play.bind(play.REPO); print(play.client.regular.__module__, play.recipe() == desk.reviewed_play().recipe())")
        self.assertEqual(subprocess.check_output([sys.executable, "-IB", "-c", code, str(HERE)], text=True).split(), ["newgame", "True"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
