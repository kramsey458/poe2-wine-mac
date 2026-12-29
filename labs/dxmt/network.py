#!/usr/bin/env python3
"""Log how fast the router answers during a recording, and say later whether bad moments of the network and the game line up. See Motion.md.

session.py starts the log with --option network and ends it with the game. The log holds times and counts only. No
address, name or interface is written, and an error does not name one either. Nothing outside the home network is asked
unless --internet names a computer.

The log uses the recorder's clock, so a late answer and a frame can be compared to about a millisecond. Each request
has its own time, and macOS stamps the answer when it arrives. A busy Mac makes requests rarer, not slower.
"""
import argparse
from bisect import bisect_left, bisect_right
import cmath
import contextlib
import ctypes
from itertools import accumulate, repeat
import operator
import os
from pathlib import Path
import random
import re
import select
import socket
import statistics
import struct
import subprocess
import sys
import threading
import time

if __name__ == "__main__":
    sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

APART_MS = 140, 260  # Between two requests, at random. A fixed step would add a rhythm of its own and hide others.
COUNT_MS = 50        # Between two looks at the packet counters
LOST_MS = 1000
SPIKE_MS = 15        # Over the usual time. A choice. Other limits are printed too.
OTHERS = 30, 100
MERGE_MS = 300       # Bad answers this close together are one bad moment
SILENT_MS, MISSED = 200, 8  # No packet came for this long, although this many were due
BEFORE_MS = 300      # A bad moment may come this long before what it causes
SHIFT_MS = 2000, 60000
TRIES = 999
SURE = .05           # Shared by all comparisons of one report
FEWEST = 30          # Bad moments that a search for a beat needs
WINDOW_S = 60        # A beat has to keep time this long. Longer, and the slow drift of real clocks would blur it.
SLOWEST_S, FASTEST_S = 1.6, .25
BEAT_TRIES, MOST = 199, 200
WIFI_BEAT_S = .524288  # 512 Wi-Fi time units


# ---- Record ----

def now():
    return time.clock_gettime_ns(time.CLOCK_UPTIME_RAW) / 1e6


def mach_ms():
    """Milliseconds in one tick of the clock that macOS stamps packets with."""
    ratio = (ctypes.c_uint32 * 2)()
    ctypes.CDLL(None).mach_timebase_info(ratio)
    return ratio[0] / ratio[1] / 1e6


def router():
    """(address, number of the interface) of the way out of this Mac."""
    said = subprocess.run(["/sbin/route", "-n", "get", "default"], capture_output=True, text=True, timeout=5).stdout
    gate, face = re.search(r"gateway: ([\d.]+)\n", said), re.search(r"interface: (\w+)", said)
    if not gate or not face:
        raise ValueError("No router was found. A VPN can hide it.")
    return gate[1], socket.if_nametoindex(face[1])


def counters(index):
    """Packets in and out, bytes in and out of one interface since the Mac started."""
    query, size = (ctypes.c_int * 6)(4, 17, 0, 0, 6, index), ctypes.c_size_t(8192)
    data = ctypes.create_string_buffer(size.value)
    if ctypes.CDLL(None).sysctl(query, 6, data, ctypes.byref(size), None, 0) or size.value < 112 or data.raw[3] != 0x12:
        raise OSError("Cannot read the packet counters.")
    return (*struct.unpack_from("<Q", data, 56), *struct.unpack_from("<Q", data, 72), *struct.unpack_from("<2Q", data, 96))


def checksum(data):
    total = sum(struct.unpack(f"!{len(data) // 2}H", data))
    while total >> 16:
        total = (total & 0xffff) + (total >> 16)
    return ~total & 0xffff


class Echo:
    """Round trips to one address. macOS allows this kind of socket to every program."""
    def __init__(self, address):
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_ICMP)
        self.socket.setblocking(False)
        self.socket.setsockopt(socket.SOL_SOCKET, 0x0800, 1)  # SO_TIMESTAMP_MONOTONIC
        self.socket.connect((address, 0))
        self.token, self.number, self.waiting, self.tick = os.urandom(8), 0, {}, mach_ms()

    def send(self):
        self.number = self.number + 1 & 0xffff
        packet = struct.pack("!BBHHH", 8, 0, 0, 1, self.number) + self.token + bytes(40)
        packet = packet[:2] + struct.pack("!H", checksum(packet)) + packet[4:]
        self.waiting[self.number] = now()
        with contextlib.suppress(OSError):  # No way out right now. That is a lost request, not an error.
            self.socket.send(packet)

    def answers(self):
        """[(sent, round trip)] of what has come in."""
        out = []
        while True:
            try:
                data, extra, *_ = self.socket.recvmsg(2048, 128)
            except BlockingIOError:
                return out
            except OSError:  # The other side said that it cannot be reached. The request counts as lost.
                continue
            at = now()
            if data and data[0] >> 4 == 4:
                data = data[4 * (data[0] & 15):]
            if len(data) < 16 or data[0] != 0 or data[8:16] != self.token:
                continue
            sent = self.waiting.pop(struct.unpack_from("!H", data, 6)[0], None)
            if sent is None:
                continue
            stamp = next((struct.unpack_from("<Q", d)[0] * self.tick for a, b, d in extra if a == socket.SOL_SOCKET and len(d) >= 8), at)
            out.append((sent, (stamp if sent <= stamp <= at else at) - sent))

    def lost(self, before):
        return [self.waiting.pop(n) for n, sent in list(self.waiting.items()) if sent < before]


def write(out, echoes, count, end):
    """Until end is set. echoes: {"router": Echo, …}. count() gives the four counters."""
    queue, names = select.kqueue(), list(echoes)
    # Critical timers. macOS stretches the others while a game is in front, which made ping itself miss many moments.
    timer = lambda n, ms: select.kevent(n, select.KQ_FILTER_TIMER, select.KQ_EV_ADD | select.KQ_EV_ONESHOT, 0x22, int(1000 * ms))
    try:
        queue.control([select.kevent(e.socket, select.KQ_FILTER_READ, select.KQ_EV_ADD) for e in echoes.values()]
                      + [timer(n, 1) for n in range(len(names) + 1)], 0)
        begin, last, due, flushed = now(), count(), now(), now()
        out.write("# Round trips and packets of this Mac. No addresses are written. Times are milliseconds of the recorder's clock.\n"
                  "# router, internet: time of the request, round trip in ms. packets: time, then packets in and out and bytes in and out since the line before.\n"
                  f"# start={begin:.3f} wall={time.time():.3f}\n")
        while not end.is_set():
            again = []
            for event in queue.control(None, 8, .5):
                if event.filter != select.KQ_FILTER_TIMER:
                    continue
                if event.ident < len(names):
                    echoes[names[event.ident]].send()
                    again.append(timer(event.ident, random.uniform(*APART_MS)))
                else:
                    at, values = now(), count()
                    out.write(f"packets {at:.3f} " + " ".join(str(max(0, b - a)) for a, b in zip(last, values)) + "\n")
                    last, due = values, max(due + COUNT_MS, at)
                    again.append(timer(len(names), max(1, due + COUNT_MS - at)))
            for name, echo in echoes.items():
                out.writelines(f"{name} {sent:.3f} {trip:.3f}\n" for sent, trip in echo.answers())
                out.writelines(f"{name} {sent:.3f} lost\n" for sent in echo.lost(now() - LOST_MS))
            if again:
                queue.control(again, 0)
            if now() - flushed > 1000:
                out.flush()
                flushed = now()
    finally:
        queue.close()
        for echo in echoes.values():
            echo.socket.close()


@contextlib.contextmanager
def log(path, internet=None):
    """Write a new file until the block ends. A failure lands in the list and never stops the launch."""
    trouble, end = [], threading.Event()

    def run():
        try:
            gate, index = router()
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            echoes = {"router": Echo(gate)}
            if internet:
                try:
                    echoes["internet"] = Echo(socket.gethostbyname(internet))
                except OSError:
                    trouble.append("The computer given with --internet was not found. Only the router was asked.")
            with os.fdopen(fd, "w", encoding="ascii") as out:
                write(out, echoes, lambda: counters(index), end)
        except ValueError as error:
            trouble.append(error)
        except Exception as error:  # Its text could hold an address or a path.
            trouble.append(f"It ended with {type(error).__name__}.")

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        yield trouble
    finally:
        end.set()
        thread.join(5)


# ---- Read ----

class Log:
    def __init__(self, path):
        self.start = None
        self.trips, self.packets = {"router": [], "internet": []}, []
        with open(path, encoding="ascii", errors="replace") as f:
            for line in f:
                if m := re.match(r"# start=([\d.]+) wall=([\d.]+)$", line):
                    self.start, self.wall = float(m[1]), float(m[2])
                word, *rest = line.split() or [""]
                try:  # The last line can be cut off.
                    if word in self.trips and len(rest) == 2:
                        self.trips[word].append((float(rest[0]), None if rest[1] == "lost" else float(rest[1])))
                    elif word == "packets" and len(rest) == 5:
                        self.packets.append(tuple(map(float, rest)))
                except ValueError:
                    continue
        if self.start is None or not self.trips["router"]:
            raise ValueError("Not a network log, or it ended before the router was asked.")
        for v in (*self.trips.values(), self.packets):
            v.sort(key=lambda x: x[0])
        some = {k: [ms for _, ms in v if ms is not None] for k, v in self.trips.items()}
        self.usual = {k: statistics.median(v) for k, v in some.items() if v}  # Without those that never answered
        self.span = self.trips["router"][0][0], self.trips["router"][-1][0]

    def clock(self, at):
        return time.strftime("%H:%M:%S", time.localtime(self.wall + (at - self.start) / 1000))

    def is_bad(self, name, ms, limit=SPIKE_MS):
        return ms is None or ms > self.usual[name] + limit

    def bad(self, name, limit=SPIKE_MS):
        """[(from, to)] of the moments with late or lost answers. Nothing if there never was an answer, since many computers give none."""
        return merge([(at, at + (ms or 0)) for at, ms in self.trips[name] if self.is_bad(name, ms, limit)]) if name in self.usual else []

    def beyond(self):
        """Late answers from the internet while the router answered in time. So the way behind the router was slow."""
        near, starts = self.bad("router"), [a for a, _ in self.bad("router")]
        free = lambda a, b: not ((i := bisect_right(starts, b + MERGE_MS)) and near[i - 1][1] >= a - MERGE_MS)
        return [x for x in self.bad("internet") if free(*x)] if "internet" in self.usual else []

    def silences(self):
        """Moments without any packet from outside, although the ten seconds around say that several were due."""
        p, out, i = self.packets, [], 1
        times, total = [x[0] for x in p], [0, *accumulate(x[1] for x in p)]
        while i < len(p):
            j = i
            while j < len(p) and not p[j][1]:
                j += 1
            if j > i and (long := times[j - 1] - times[i - 1]) >= SILENT_MS:
                a, b = bisect_left(times, times[i - 1] - 5000), bisect_right(times, times[j - 1] + 5000)
                if (total[b] - total[a]) / max(1, times[b - 1] - times[a]) * long >= MISSED:
                    out.append((times[i - 1], times[j - 1]))
            i = j + 1
        return out


def merge(spans, apart=MERGE_MS):
    out = []
    for a, b in sorted(spans):
        if out and a - out[-1][1] <= apart:
            out[-1] = out[-1][0], max(b, out[-1][1])
        else:
            out.append((a, b))
    return out


def lineup(moments, bad, span, seed=1):
    """dict(hits, of, chance, high, needed, p): how many moments of the game had a bad moment of the network just before or during them.

    What chance gives comes from the same two lists, with the network moved by 2 to 60 seconds. That keeps every cluster in
    both, and quiet and busy minutes stay about where they are. p is the share of such tries with at least as many hits.
    """
    low, long = span[0], span[1] - span[0]
    moments, bad = [(a, b) for a, b in moments if span[0] <= a and b <= span[1]], merge(bad, 0)
    if long < 2 * SHIFT_MS[1] or not moments or not bad:
        return None
    starts, ends = [a for a, _ in bad], [b for _, b in bad]

    def hits(shift):
        n = 0
        for a, b in moments:
            at = low + (a - low + shift) % long
            i = bisect_left(ends, at - BEFORE_MS)
            n += i < len(ends) and starts[i] <= at + b - a
        return n

    rnd, found = random.Random(seed), hits(0)
    tries = sorted(hits(rnd.choice((-1, 1)) * rnd.uniform(*SHIFT_MS)) for _ in range(TRIES))
    return dict(hits=found, of=len(moments), chance=statistics.mean(tries), high=tries[int(.95 * TRIES)], tries=tries,
                p=(sum(n >= found for n in tries) + 1) / (TRIES + 1))


# ---- A beat ----

def waves(moments, step, count):
    """The sum of e^(2 pi i f t) over some moments (seconds) for f = step, 2 step, … count step."""
    total = [0j] * count
    for t in moments:
        total = list(map(operator.add, total, accumulate(repeat(cmath.exp(2j * cmath.pi * step * t), count), operator.mul)))
    return total


def beat(trips, is_bad, seed=1):
    """The steadiest beat of bad answers as dict(seconds, strength, chance, share, usual, moments, windows), or None if there are too few.

    For each minute, the bad moments are laid on a circle of one beat, for all beats from 0.25 to 1.6 s, and so are all
    requests, because those have a rhythm too. strength says how much closer together the bad ones lie, in standard errors.
    The strength at half the beat counts as well. If the bad part of a beat is short, half of it fits almost as well, and
    without this the half is often taken for the beat.
    chance  Each bad moment is moved to another request within two seconds. That keeps busy times and the rhythm of the
            requests. This is the share of such tries in which some beat was at least as strong.
    share   How many of the bad moments lie in the best third of the beat. usual is that share in the tries, not 1/3,
            since each try may choose its best beat and its best third as well.
    """
    first = [i for i, (_, ms) in enumerate(trips) if is_bad(ms) and not (i and is_bad(trips[i - 1][1]))]
    windows = {}
    for i in first:
        windows.setdefault(int((trips[i][0] - trips[0][0]) / 1000 // WINDOW_S), []).append(i)
    windows = dict(sorted(((k, v) for k, v in windows.items() if len(v) >= 4), key=lambda x: -len(x[1])))
    kept, total = {}, 0
    for k, v in windows.items():
        if total < MOST:
            kept[k] = v
            total += len(v)
    if total < FEWEST:
        return None
    step = 1 / (4 * WINDOW_S)
    low, high = int(1 / SLOWEST_S / step), int(1 / FASTEST_S / step)
    at = lambda i: trips[i][0] / 1000 - trips[0][0] / 1000
    every = {}
    for k in kept:
        inside = [at(i) for i in range(len(trips)) if at(i) // WINDOW_S == k]
        every[k] = [z / len(inside) for z in waves(inside, step, 2 * high)]

    def best(sets):
        power = [0.0] * (2 * high)
        for k, v in sets.items():
            n = len(v)
            power = [p + abs(z - n * m) ** 2 / n for p, z, m in zip(power, waves([at(i) for i in v], step, 2 * high), every[k])]
        scores = [power[j - 1] + power[2 * j - 1] for j in range(low, high + 1)]
        j = max(range(len(scores)), key=scores.__getitem__)
        seconds = 1 / ((low + j) * step)
        inside = 0
        for v in sets.values():
            places = [at(i) / seconds % 1 for i in v]
            inside += max(sum((x - a) % 1 < 1 / 3 for x in places) for a in places)
        return (scores[j] - 2 * len(sets)) / (2 * len(sets)) ** .5, seconds, inside / total

    strength, seconds, share = best(kept)
    rnd, stronger, usual, tries = random.Random(seed), 0, [], 0
    while tries < BEAT_TRIES and stronger < 10:  # Ten stronger ones already say that this beat means nothing.
        moved = {k: [min(len(trips) - 1, max(0, i + rnd.randint(-10, 10))) for i in v] for k, v in kept.items()}
        s, _, inside = best(moved)
        stronger, tries = stronger + (s >= strength), tries + 1
        usual.append(inside)
    return dict(seconds=seconds, strength=strength, chance=(stronger + 1) / (tries + 1), share=share, usual=statistics.mean(usual), moments=total, windows=len(kept))


# ---- Report ----

WHERE = {"router": "between the Mac and the router", "internet": "behind the router"}


def quality(log, say):
    minutes = (log.span[1] - log.span[0]) / 60000
    for name, usual in log.usual.items():
        v = log.trips[name]
        lost = sum(ms is None for _, ms in v)
        ms = sorted(ms for _, ms in v if ms is not None)
        bad = sum(log.is_bad(name, x) for _, x in v) / len(v)
        say(f"{name.capitalize():9} {'UNSTEADY' if bad >= .02 else 'A little unsteady' if bad >= .005 else 'Steady'}. {100 * bad:.1f} % of {len(v)} answers came {SPIKE_MS} ms late or more, or never.")
        say(f"          usual {usual:.1f} ms, p95 {ms[int(.95 * len(ms))]:.0f}, p99 {ms[int(.99 * len(ms))]:.0f}, longest {ms[-1]:.0f} ms, lost {lost}. "
            + ", ".join(f"{100 * sum(log.is_bad(name, x, k) for _, x in v) / len(v):.1f} % over {k} ms late" for k in OTHERS)
            + f". {len(log.bad(name)) / minutes:.1f} bad moments a minute")
    for name, v in log.trips.items():
        if v and name not in log.usual:
            say(f"{name.capitalize():9} NEVER ANSWERED. Some ignore such requests, so this says nothing about the connection.")
    if log.trips["internet"]:
        n, m = len(log.beyond()), len(log.bad("internet"))
        if m:
            say(f"          Of {m} bad moments of the internet, {m - n} came with one of the router. So the cause of those is {WHERE['router']}.")
    else:
        say("Internet  Not asked. With --internet the log would also show trouble behind the router.")
    quiet = log.silences()
    say(f"Packets   {len(quiet)} times nothing came in for {SILENT_MS} ms or more, although {MISSED} or more packets were due"
        + (": " + ", ".join(f"{b - a:.0f} ms at {log.clock(a)}" for a, b in quiet[:6]) if quiet else "") + ".")


def rhythm(log, say):
    found = {}
    for name in log.usual:
        b = beat(log.trips[name], lambda ms: log.is_bad(name, ms))
        if not b:
            say(f"Beat      {name}: too few bad moments to search for one.")
        elif b["chance"] > .01:
            say(f"Beat      {name}: none found in {b['moments']} bad moments. The best, {1000 * b['seconds']:.0f} ms, is as strong in {100 * b['chance']:.0f} % of the tries without any beat.")
        else:
            found[name] = b["seconds"]
            blur = 500 * b["seconds"] ** 2 / WINDOW_S
            say(f"Beat      {name}: bad moments come in steps of {1000 * b['seconds']:.0f} ms (give or take {blur:.0f}). {100 * b['share']:.0f} % of {b['moments']} lie in the same third of it, "
                f"{100 * b['usual']:.0f} % would by luck. Strength {b['strength']:.1f}, chance {b['chance']:.3f} or less, {b['windows']} minutes used.")
    if not found:
        return
    say("          Something with a clock causes a part of them. Half and a third of this time are the same finding, not new ones."
        + (" So is the beat of the internet, because its answers cross the same Wi-Fi." if len(found) > 1 and abs(found["router"] / found["internet"] - 1) < .012 else ""))
    if any(abs(s * k / WIFI_BEAT_S - 1) < .012 for s in found.values() for k in (1, 2, .5)):
        say("          524 ms is a step in which Wi-Fi radios look for devices nearby, as for AirDrop. That fits, but it does not prove it. "
            "Only a recording with that turned off can.")


def game(motion):
    """{name: [(from, to)] in ms}: moments of a recording that a network could explain, and slow frames, which it hardly can."""
    h = motion.heads
    return {"standstills in a fight": [(s["begin"] / 1e6, s["end"] / 1e6) for s in motion.still if s["kind"] == "fight"],
            "late starts": [(h[i - 1].begin / 1e6, h[i].begin / 1e6) for i in range(1, len(h)) if motion.started_late(i)],
            "slow frames": [(a.shown / 1e6, b.shown / 1e6) for a, b in zip(h, h[1:]) if a.shown and b.shown - a.shown > 25e6]}


def together(log, motion, say):
    h = motion.heads
    span = max(log.span[0], h[0].begin / 1e6), min(log.span[1], h[-1].begin / 1e6)
    covered = max(0, span[1] - span[0]) / max(1, (h[-1].begin - h[0].begin) / 1e6)
    say(f"\nThe log covers {100 * covered:.0f} % of the recording.")
    if not covered:
        raise ValueError("The log and the recording are not from the same time.")
    causes = {k: v for k, v in (("a late or lost answer of the router", log.bad("router")), ("one of the internet only", log.beyond()),
                                ("a silence of 200 ms", log.silences())) if v}
    found = [(what, why, lineup(moments, bad, span)) for what, moments in game(motion).items() for why, bad in causes.items()]
    found = [x for x in found if x[2]]
    limit = SURE / max(1, len(found))
    for what, moments in game(motion).items():
        if not any(span[0] <= a and b <= span[1] for a, b in moments):
            say(f"\n{what.capitalize()}: none, so there is nothing to compare.")
            continue
        some = [(why, r) for w, why, r in found if w == what]
        if not some:
            say(f"\n{what.capitalize()}: nothing to compare. The network had no bad moment, or both files cover less than two minutes together.")
            continue
        sure = [why for why, r in some if r["p"] <= limit]
        # Could it have been seen at all? That needs more hits than the tries reach in the share given by the limit.
        blind = all(r["tries"][min(TRIES - 1, int((1 - limit) * TRIES))] >= r["of"] for _, r in some)
        say(f"\n{what.capitalize()}: " + (f"THEY LINE UP with {' and '.join(sure)}, more often than chance gives." if sure else
            "too few to tell. Even if every one had a bad moment of the network beside it, that could be chance." if blind else "no sign that the network has a part in them."))
        for why, r in some:
            say(f"  {r['hits']} of {r['of']} came with {why}. Chance gives {r['chance']:.1f}, and up to {r['high']} in 95 of 100 tries. p = {r['p']:.3f}")
    say(f"\n{len(found)} comparisons were made. One counts from p = {limit:.4f} down, so that all of them together raise a false alarm in at most {100 * SURE:.0f} of 100 reports.")
    for s in [s for s in motion.still if s["kind"] == "fight"]:
        a, b = s["begin"] / 1e6 - BEFORE_MS, s["end"] / 1e6
        parts = [f"{k} up to {'LOST' if None in v else f'{max(v):.0f} ms'}" for k in log.usual if (v := [ms for at, ms in log.trips[k] if a <= at + (ms or 0) and at <= b])]
        say(f"  {s['clock']} stood still {s['seconds']:.1f} s: " + (", ".join(parts) or "no request at that time")
            + f", {sum(p[1] for p in log.packets if a <= p[0] <= b):.0f} packets came in")


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("log", type=Path, help="Network-….txt")
    p.add_argument("capture", type=Path, nargs="?", help="Passes-….bin of the same launch")
    p.add_argument("--record", type=float, metavar="SECONDS", help="write a new log now, without a game")
    p.add_argument("--internet", metavar="HOST", help="with --record, also ask this computer. It then sees five small packets a second from you.")
    a = p.parse_args()
    if a.internet and a.record is None or a.record is not None and a.capture:
        p.error("--internet needs --record, and --record takes no recording.")
    try:
        if a.record is not None:
            with log(a.log, a.internet) as trouble:
                time.sleep(max(0, a.record))
            for line in trouble:
                print("WARNING:", line)
            if not a.log.exists():
                sys.exit(1)
        found = Log(a.log)
        quality(found, print)
        rhythm(found, print)
        if a.capture:
            import motion
            together(found, motion.Motion(motion.longest(a.capture)), print)
    except (OSError, ValueError) as e:
        sys.exit(f"network.py: {e}")


if __name__ == "__main__":
    main()
