#!/usr/bin/env python3
"""Checks network.py with invented logs and recordings. Requests go to this Mac itself and nowhere else."""
import contextlib
import io
from pathlib import Path
import random
import re
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import motion  # noqa: E402
import network  # noqa: E402
from MotionCheck import STEP, film  # noqa: E402
from PassCheck import MS, START, WALL  # noqa: E402

BEGIN = START / MS  # ms
SELF = "127.0.0.1", socket.if_nametoindex("lo0")


def text(router, internet=(), packets=(), begin=BEGIN):
    out = [f"# start={begin:.3f} wall={WALL}.000\n"]
    for name, trips in (("router", router), ("internet", internet)):
        out += [f"{name} {at:.3f} {'lost' if ms is None else f'{ms:.3f}'}\n" for at, ms in trips]
    return "".join(out + [f"packets {at:.3f} {n} 1 {90 * n} 90\n" for at, n in packets])


def trips(seconds, slow=lambda at: False, usual=4, late=60, seed=3, begin=BEGIN):
    """Requests at random steps, as the log makes them."""
    rnd, at, out = random.Random(seed), begin, []
    while at < begin + 1000 * seconds:
        out.append((at, late if slow(at) else usual + rnd.random()))
        at += rnd.uniform(*network.APART_MS)
    return out


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="network-check-")
        self.addCleanup(folder.cleanup)
        self.top = Path(folder.name)
        self.path = self.top / "Network-x.txt"

    def read(self, *args, **options):
        self.path.write_text(text(*args, **options))
        return network.Log(self.path)


class Record(Case):
    def record(self, seconds=.8, internet=None, way=SELF):
        with mock.patch.object(network, "router", way if callable(way) else lambda: way), network.log(self.path, internet) as trouble:
            time.sleep(seconds)
        return trouble

    def test_a_log_holds_times_and_counts_only(self):
        before = network.now()
        self.assertEqual(self.record(), [])
        after, said = network.now(), self.path.read_text()
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertNotRegex(said, r"\d+\.\d+\.\d+\.\d+|::|lo0|en\d")
        for line in said.splitlines()[3:]:
            self.assertRegex(line, r"^(router \d+\.\d{3} (\d+\.\d{3}|lost)|packets \d+\.\d{3} \d+ \d+ \d+ \d+)$")
        log = network.Log(self.path)
        self.assertTrue(3 <= len(log.trips["router"]) <= 7, log.trips)
        for at, ms in log.trips["router"]:
            self.assertTrue(before <= at <= after and 0 < ms < 100, (at, ms))
        self.assertGreater(len(log.packets), 8)
        self.assertGreater(sum(p[1] for p in log.packets), 0)
        self.assertLess(abs(log.wall - time.time()), 5)

    def test_nobody_outside_is_asked_unless_named(self):
        real, asked = network.Echo, []
        with mock.patch.object(network, "Echo", lambda address: asked.append(address) or real(SELF[0])), \
                mock.patch.object(network.socket, "gethostbyname", mock.Mock(return_value="192.0.2.9")) as find:
            self.record(.1)
            self.assertEqual((asked, find.call_count), ([SELF[0]], 0))
            self.path.unlink()
            self.assertEqual(self.record(.5, "far.example"), [])
            self.assertEqual(asked[1:], [SELF[0], "192.0.2.9"])
        said = self.path.read_text()
        self.assertIn("\ninternet ", said)
        self.assertNotRegex(said, r"far|example|192\.0")

    def test_an_unknown_computer_leaves_the_router(self):
        with mock.patch.object(network.socket, "gethostbyname", side_effect=OSError("far.example 192.0.2.9")):
            trouble, = self.record(.5, "far.example")
        self.assertRegex(str(trouble), "was not found")
        self.assertNotRegex(str(trouble), r"far|192\.0")
        self.assertIn("\nrouter ", self.path.read_text())

    def test_errors_name_no_address(self):
        def broken():
            raise OSError("192.0.2.1 on /somewhere")
        trouble, = self.record(.1, way=broken)
        self.assertEqual(trouble, "It ended with OSError.")
        with mock.patch.object(network.subprocess, "run", return_value=mock.Mock(stdout="  interface: utun9\n")), network.log(self.path) as trouble:
            time.sleep(.1)
        self.assertIn("No router was found", str(trouble[0]))
        self.path.write_text("mine")
        self.assertEqual(self.record(.1), ["It ended with FileExistsError."])
        self.assertEqual(self.path.read_text(), "mine")

    def test_an_answer_that_never_comes_is_lost_and_others_are_ignored(self):
        real = network.Echo.send
        def send(echo):
            real(echo)
            if echo.number % 2:  # As if another program had asked: the answer has another token.
                echo.token = bytes(8) if echo.number % 4 == 1 else echo.token
        with mock.patch.object(network.Echo, "send", send), mock.patch.object(network, "LOST_MS", 100):
            self.assertEqual(self.record(), [])
        self.assertIn(None, [ms for _, ms in network.Log(self.path).trips["router"]])

    def test_no_network_is_a_lost_request_and_no_error(self):
        with mock.patch.object(network, "LOST_MS", 100), mock.patch.object(network, "APART_MS", (40, 50)):
            real = network.Echo
            def cut(address):
                echo = real(address)
                echo.socket.close()
                echo.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)  # Not connected, so sending fails.
                echo.socket.setblocking(False)
                return echo
            with mock.patch.object(network, "Echo", cut):
                self.assertEqual(self.record(.5), [])
        self.assertEqual({ms for _, ms in network.Log(self.path).trips["router"]}, {None})

    def test_the_command_needs_record_for_another_computer(self):
        for args in (["--internet", "far.example"], ["x.bin", "--record", "1"]):
            got = subprocess.run([sys.executable, "-IB", str(HERE / "network.py"), str(self.path), *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual(got.returncode, 2)
            self.assertFalse(self.path.exists())


class Read(Case):
    def test_late_and_lost_answers_become_moments(self):
        v = [(BEGIN + 200 * i, 4) for i in range(100)]
        v[10], v[11], v[50] = (v[10][0], 80), (v[11][0], None), (v[50][0], 18)
        log = self.read(v)
        self.assertEqual(log.usual, dict(router=4))
        self.assertEqual(log.bad("router"), [(BEGIN + 2000, BEGIN + 2200)])  # 18 ms are 14 over the usual.
        self.assertEqual(log.clock(BEGIN + 61000), time.strftime("%H:%M:%S", time.localtime(WALL + 61)))

    def test_trouble_behind_the_router_is_told_apart(self):
        wifi, far = lambda at: 5000 < at - BEGIN < 5400, lambda at: 9000 < at - BEGIN < 9400
        log = self.read(trips(20, wifi), trips(20, lambda at: wifi(at) or far(at), usual=30, late=90, seed=8))
        self.assertEqual(len(log.bad("internet")), 2)
        (a, _), = log.beyond()
        self.assertTrue(9000 < a - BEGIN < 9400)
        out = []
        network.quality(log, out.append)
        self.assertIn("Of 2 bad moments of the internet, 1 came with one of the router.", "\n".join(out))

    def test_a_silence_needs_packets_that_were_due(self):
        busy = [(BEGIN + 50 * i, 0 if 100 < i <= 106 else 5) for i in range(400)]
        (a, b), = self.read(trips(20), packets=busy).silences()
        self.assertEqual((a - BEGIN, b - a), (5000, 300))
        self.assertEqual(self.read(trips(20), packets=[(at, n and i % 40 == 0) for i, (at, n) in enumerate(busy)]).silences(), [])

    def test_a_cut_or_foreign_file(self):
        self.path.write_text(text(trips(5)) + "router 1000")
        self.assertGreater(len(network.Log(self.path).trips["router"]), 20)
        for bad in ("", "hello\n", "# start=1.0 wall=2.0\n", "router 1.0 2.0\n"):
            self.path.write_text(bad)
            with self.assertRaisesRegex(ValueError, "Not a network log"):
                network.Log(self.path)

    def test_a_router_that_ignores_requests_is_not_called_bad(self):
        log, out = self.read([(at, None) for at, _ in trips(60)], trips(60, lambda at: at % 5000 < 300)), []
        network.quality(log, out.append)
        self.assertIn("Router    NEVER ANSWERED.", "\n".join(out))
        self.assertNotIn("Router    UNSTEADY", "\n".join(out))
        self.assertEqual((log.bad("router"), len(log.beyond())), ([], 12))
        network.rhythm(log, out.append)

    def test_steady_and_unsteady(self):
        for slow, want in ((lambda at: False, "Steady."), (lambda at: at % 5000 < 300, "UNSTEADY.")):
            out = []
            network.quality(self.read(trips(60, slow)), out.append)
            self.assertIn(want, out[0])
            self.assertIn("Not asked", "\n".join(out))


class Together(Case):
    SPAN = BEGIN, BEGIN + 400000

    def moments(self, seed, count=40, long=200):
        rnd = random.Random(seed)
        return sorted((a, a + long) for a in (rnd.uniform(*self.SPAN) for _ in range(count)) if a + long < self.SPAN[1])

    def test_a_real_link_is_found(self):
        bad = self.moments(1)
        r = network.lineup([(a + 100, b + 100) for a, b in bad[::2]] + self.moments(2, 20), bad, self.SPAN)
        self.assertGreaterEqual(r["hits"], len(bad[::2]))
        self.assertEqual(r["p"], 1 / (network.TRIES + 1))
        self.assertLess(r["high"], r["hits"])

    def test_no_link_is_not_claimed(self):
        ps = sorted(network.lineup(self.moments(10 + i), self.moments(50 + i), self.SPAN, i)["p"] for i in range(20))
        self.assertGreater(ps[0], .005)
        self.assertTrue(.2 < ps[10] < .9, ps)

    def test_a_cause_comes_before_or_during_and_ties_are_no_proof(self):
        moments = [(BEGIN + 9000 * i, BEGIN + 9000 * i + 100) for i in range(2, 40)]
        for shift, want in ((-250, 38), (-450, 0), (50, 38), (150, 0)):  # The bad moment lasts 50 ms.
            self.assertEqual(network.lineup(moments, [(a + shift, a + shift + 50) for a, _ in moments], self.SPAN)["hits"], want, shift)
        always = network.lineup(moments, [self.SPAN], self.SPAN)
        self.assertEqual((always["hits"], always["p"]), (38, 1))

    def test_what_cannot_be_compared(self):
        bad = self.moments(1)
        self.assertIsNone(network.lineup([], bad, self.SPAN))
        self.assertIsNone(network.lineup(bad, [], self.SPAN))
        self.assertIsNone(network.lineup(bad, bad, (BEGIN, BEGIN + 60000)))

    def play(self, slow, n=20000):
        rnd = random.Random(6)
        late = set(rnd.sample(range(20, n - 20), 120))
        m = motion.Motion(film([i * STEP + (5 if i in late else 0) for i in range(n)], [i * STEP + 40 for i in range(n)]))
        log = self.read(trips(n * STEP / 1000, slow(sorted(i * STEP + BEGIN for i in late))))
        out = []
        network.together(log, m, out.append)
        return "\n".join(out)

    def test_a_report_with_and_without_a_link(self):
        near = lambda late: lambda at: any(0 < b - at < 250 for b in late)
        said = self.play(near)
        self.assertRegex(said, r"Late starts: THEY LINE UP with a late or lost answer of the router")
        self.assertIn("Standstills in a fight: none", said)
        self.assertIn("covers 100 %", said)
        self.assertIn("Late starts: no sign that the network", self.play(lambda late: lambda at: at % 7001 < 300))

    def test_one_standstill_is_too_few_when_the_network_is_often_bad(self):
        m = mock.Mock(heads=[mock.Mock(begin=int(t * MS), shown=0) for t in self.SPAN], started_late=lambda i: False,
                      still=[dict(kind="fight", begin=int((BEGIN + 100000) * MS), end=int((BEGIN + 100600) * MS), seconds=.6, clock="12:00:00")])
        out = []
        network.together(self.read(trips(400, lambda at: at % 3000 < 300)), m, out.append)
        said = "\n".join(out)
        self.assertIn("Standstills in a fight: too few to tell", said)
        self.assertRegex(said, r"12:00:00 stood still 0\.6 s: router up to \d+ ms")

    def test_files_of_different_times_are_refused(self):
        m = motion.Motion(film([i * STEP for i in range(200)]))
        with self.assertRaisesRegex(ValueError, "not from the same time"):
            network.together(self.read(trips(60, begin=BEGIN + 1e7), begin=BEGIN + 1e7), m, lambda line: None)


class Beat(Case):
    def beat(self, slow, seconds=240, seed=3):
        with mock.patch.object(network, "BEAT_TRIES", 99):
            return network.beat(trips(seconds, slow, seed=seed), lambda ms: ms > 20)

    def test_a_short_beat_is_not_taken_for_its_half(self):
        for seed in range(4):
            rnd = random.Random(seed)
            v = trips(300, lambda at: rnd.random() < (.8 if at % 524.288 < 45 else .05), seed=seed)
            with mock.patch.object(network, "BEAT_TRIES", 9):
                self.assertLess(abs(network.beat(v, lambda ms: ms > 20)["seconds"] - .524288), .005, seed)

    def test_a_beat_is_found_through_noise(self):
        rnd = random.Random(1)
        b = self.beat(lambda at: (at + rnd.gauss(0, 30)) % 524.288 < 90 and rnd.random() < .5)
        self.assertLess(abs(b["seconds"] - .524288), .005)
        self.assertLessEqual(b["chance"], .01)
        self.assertGreater(b["share"], b["usual"] + .1)
        out = []
        with mock.patch.object(network, "beat", lambda *a: b):
            network.rhythm(self.read(trips(5)), out.append)
        self.assertRegex(out[0], r"steps of 52\d ms \(give or take 2\)")
        self.assertIn("does not prove it", out[-1])
        out.clear()
        with mock.patch.object(network, "beat", lambda *a: b):
            network.rhythm(self.read(trips(5), trips(5)), out.append)
        self.assertIn("So is the beat of the internet", out[2])  # One finding and not two

    def test_noise_and_bursts_are_no_beat(self):
        for seed in range(3):
            rnd = random.Random(seed)
            b = self.beat(lambda at: rnd.random() < (.3 if at % 50000 < 9000 else .05), seed=seed)
            self.assertGreater(b["chance"], .01)
        out = []
        with mock.patch.object(network, "beat", lambda *a: b):
            network.rhythm(self.read(trips(5)), out.append)
        self.assertIn("none found", out[0])

    def test_the_rhythm_of_the_requests_is_no_beat(self):
        rnd = random.Random(9)
        regular = [(BEGIN + 280 * i, 60 if rnd.random() < .1 else 4) for i in range(900)]
        with mock.patch.object(network, "BEAT_TRIES", 99):
            self.assertGreater(network.beat(regular, lambda ms: ms > 20)["chance"], .01)

    def test_a_beat_shows_through_the_rhythm_of_the_requests(self):
        rnd = random.Random(12)
        regular = [(at, 60 if at % 524.288 < 100 and rnd.random() < .6 else 4) for at in (BEGIN + 280 * i for i in range(1200))]
        with mock.patch.object(network, "BEAT_TRIES", 99):
            b = network.beat(regular, lambda ms: ms > 20)
        self.assertLess(abs(b["seconds"] - .524288), .006)
        self.assertLessEqual(b["chance"], .01)

    def test_late_answers_in_a_row_are_one_moment(self):
        self.assertEqual(self.beat(lambda at: at % 4000 < 900)["moments"], 60)

    def test_few_bad_moments_are_not_searched(self):
        self.assertIsNone(self.beat(lambda at: at % 20000 < 200))


if __name__ == "__main__":
    unittest.main()
