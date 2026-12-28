#!/usr/bin/env python3
"""Say who used the time of a long pause outside DXMT, from the looks of patch 65.

While a present is late, the recorder asks macOS once a millisecond for the run
state and the CPU time of every thread, and for the counters of the process. It
stops no thread and knows no address, name or code of the game. So this says
what kind of time it was, never which function of the game spent it.

Measured for each thread: time in a program's own code, time in the kernel, time
asleep. macOS counts faults, page-ins and decompressions only for the whole
process. A thread gets the share that it has in the kernel time of those 8 ms,
and each kind of work gets what one such operation costs in the fixture. Those
parts are estimates. They are marked with ~. Time, clock and instructions on each
kind of core are measured for each thread, over the whole pause.
"""
import argparse
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict, namedtuple
import json
from pathlib import Path
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import freezes

MS, US = 1000000, 1000
RUNNING, STOPPED, WAITING, UNINTERRUPTIBLE = 1, 2, 3, 4
BLOCK = 8 * MS   # Most threads are looked at every 4 ms.
APART = 20 * MS  # Looks further apart belong to two pauses.
# What one operation cost a translated process in tests/check65.m, in ns. macOS hands it pages of 4 KiB.
TOUCH, TOUCH_USER = 600, 330   # first use of a page: in the kernel, and what the fault adds to the user time
UNPACK = 2000                  # a page that macOS had compressed
PAGE_IN = 10000                # 16 KiB from a file, without the wait for the disk
TRANSLATE = 45000              # for each KiB that Rosetta's own tables grew
PARTS = dict(
    compute="running code: the game's, or Wine's and DXMT's short calls",
    translate="~ Rosetta translating code that ran for the first time",
    touch_own="~ first use of memory: the game's, Wine's or DXMT's own",
    touch_metal="~ first use of memory that DXMT got from Metal, such as upload buffers",
    unpack="~ memory that macOS had compressed",
    file="~ pages of mapped files, read or found in memory",
    read="asleep in the kernel while the process read from disk",
    stuck="asleep in the kernel without a disk read, as for a free page",
    kernel="other kernel work, such as system calls",
    wait="asleep until another thread, a timer or the GPU woke it",
    ready="could run, but had no processor",
    unseen="before the first look")
# Who that is, and what this project can do about it.
OWNERS = dict(
    compute=("the game", "none"),
    translate=("Rosetta", "none in DXMT. A second visit in the same launch does not pay again"),
    touch_own=("the game's heap, through Wine", "none in DXMT, unless DXMT itself allocated it (patch 66 measures that)"),
    touch_metal=("DXMT", "touch it before the frame needs it, or keep and reuse it (patch 66)"),
    unpack=("macOS, short of memory", "use less memory, or have more of it free before the launch"),
    file=("the game's mapped files and the disk", "none in DXMT. Files already in macOS's cache cost no wait"),
    read=("the game's file reads and the disk", "none in DXMT"),
    stuck=("macOS, short of memory", "use less memory, or have more of it free before the launch"),
    kernel=("macOS, on behalf of the thread", "see the counts of system calls"),
    wait=("the thread that ran meanwhile", "look at that thread's own parts"),
    ready=("too many busy threads", "fewer or less urgent DXMT threads"),
    unseen=("not known", ""))
Tick = namedtuple("Tick", "at user system faults pageins read page_wait footprint mapped files metal compressed unpacked swapins cow switches unix mach")
LEDGER = {"footprint", "mapped", "files", "metal", "compressed"}  # these can shrink
WIDE = {"at", "read", "page_wait"}    # 64 bits
Slice = namedtuple("Slice", "begin end user system after before")  # what one thread did between two looks, and its run state at both
Walk = namedtuple("Walk", "begin end tables heap parts regions mode", defaults=(0,))  # mode: Game Mode, 1 off, 2 on, 0 not known
# MiB: what macOS holds of a mapped file, how much of it is mapped, and the views that were added during the pause.
File = namedtuple("File", "name gained resident mapped before views fresh present", defaults=(0, 0, 0))
# One thread since the time before. ms, GHz and instructions per ns on the fastest kind of core and on all others.
Core = namedtuple("Core", "ms ghz speed")
class Cores(namedtuple("Cores", "begin end fast slow priority base qos")):
    @property
    def saved(self):
        """ms that the instructions of the other cores would have saved at this thread's own speed on the fastest ones. None if it hardly used those."""
        if self.slow.ms < 1:
            return 0
        return self.slow.ms * max(0, 1 - self.slow.speed / self.fast.speed) if self.fast.ms >= 5 else None


QOS = {1: "none", 2: "maintenance", 3: "background", 4: "utility", 5: "default", 6: "user-initiated", 7: "user-interactive"}


def difference(a, b):
    return Tick(*(y - x if name in LEDGER or name in WIDE else y - x & 0xffffffff for name, x, y in zip(Tick._fields, a, b)))


def settle(slices):
    """macOS adds up the time of a running thread with a delay of up to 10 ms. Give what cannot fit into a slice to those before it."""
    for i, n in enumerate(slices):
        over, k = n.user + n.system - (n.end - n.begin), i
        while over > 0 and k and slices[k - 1].end == slices[k].begin and n.end - slices[k - 1].end < 12 * MS:
            k -= 1
            p = slices[k]
            take = min(over, slices[i].user, p.end - p.begin - p.user - p.system) if RUNNING in (p.after, p.before) else 0
            if take > 0:
                slices[k], slices[i], over = p._replace(user=p.user + take), slices[i]._replace(user=slices[i].user - take), over - take


class Looks:
    """The slices of every thread and the counters of the process, in order of time."""

    def __init__(self, recording):
        self.page, self.slices, self.walks, self.files = recording.page or 4096, defaultdict(list), defaultdict(list), defaultdict(list)
        self.cores, self.before = {}, {}  # by frame and thread: during the pause, and from the pause before to this one
        first, second = {}, {}
        high, low = lambda v: (v >> 32) << 10, lambda v: (v & 0xffffffff) << 10
        for n in recording.looks:
            if n.type == freezes.SLICE:
                self.slices[n.thread].append(Slice(n.begin, n.end, n.self, n.detail, n.kind, n.cpu))
            elif n.kind == 0:
                first[n.begin] = n.cpu, n.wall, n.faults, n.depth, n.self, n.detail * 125 // 3, n.extra
            elif n.kind == 1:
                second[n.begin] = (high(n.self), low(n.self), high(n.detail), low(n.detail), n.cpu, n.wall, n.faults, n.depth,
                                   n.extra >> 32, n.extra & 0xffffffff)
            elif n.kind == 2:
                self.walks[n.frame].append(Walk(n.begin, n.end, n.detail - n.self, n.self, n.cpu, n.wall, n.extra))
            elif n.kind == 3:
                name = struct.pack("<3Q", n.self, n.detail, n.extra).rstrip(b"\0").decode("utf-8", "replace")
                gained = n.faults - (n.faults >> 31 << 32)
                self.files[n.frame].append(File(name or "a file without a name", *(v / 64 for v in (gained, n.depth, n.cpu, n.wall))))  # pages of 16 KiB
            elif n.kind == 4:
                kinds = [Core(us / 1000, *((v << 10) / us / 1000 if us else 0 for v in pair)) for us, pair in (
                    (n.cpu, (n.self >> 32, n.detail >> 32)), (n.wall, (n.self & 0xffffffff, n.detail & 0xffffffff)))]
                (self.cores if n.extra else self.before)[n.frame, n.thread] = Cores(n.begin, n.end, *kinds, n.faults & 255, n.faults >> 8 & 255, QOS.get(n.depth, "?"))
            elif n.kind == 5 and self.files[n.frame]:  # It follows the note of its file.
                self.files[n.frame][-1] = self.files[n.frame][-1]._replace(views=n.cpu, fresh=n.faults / 64, present=n.depth / 1024)
        for v in self.slices.values():
            v.sort(key=lambda n: n.end)
            settle(v)
        self.ends = {t: [n.end for n in v] for t, v in self.slices.items()}
        self.ticks = [Tick(at, *first[at], *second[at]) for at in sorted(first.keys() & second.keys())]
        self.at, self.last = [t.at for t in self.ticks], ((), ())

    def view(self, a, b):
        """The blocks of a range with the split of every thread."""
        if self.last[0] != (a, b):
            rows = []
            for x, y, d, grown in self.blocks(a, b):
                every = {t: self.raw(t, x, y) for t in self.slices}
                self.paging(y - x, d, every)
                rows.append((y - x, d, grown, every))
            self.last = (a, b), rows
        return self.last[1]

    def blocks(self, a, b):
        """[(begin, end, counters, growth)] of about 8 ms inside a range. The look that ends a pause comes after its present.

        Growth adds up what each kind of memory grew by from look to look, because freed memory hides it over a longer time.
        """
        i, out = max(0, bisect_right(self.at, a) - 1), []
        while i + 1 < len(self.ticks) and self.at[i] < b:
            k = i + 1
            while k + 1 < len(self.at) and self.at[k] < b and self.at[k] - self.at[i] < BLOCK and self.at[k + 1] - self.at[k] <= APART:
                k += 1
            x, y = max(a, self.at[i]), min(b, self.at[k])
            if self.at[k] - self.at[i] <= BLOCK + APART and self.at[i + 1] - self.at[i] <= APART and y > x:
                d, share = difference(self.ticks[i], self.ticks[k]), (y - x) / (self.at[k] - self.at[i])
                grown = Counter()
                for p, q in zip(self.ticks[i:k], self.ticks[i + 1:k + 1]):
                    for name in LEDGER:
                        grown[name] += max(0, getattr(q, name) - getattr(p, name)) * share
                out.append((x, y, Tick(*(v * share for v in d)), grown))
            i = k
        return out

    def busy(self, thread, a, b):
        """The share of a short time that a thread worked, in code, in the kernel or on the disk."""
        ns = self.raw(thread, a, b)
        return (ns["user"] + ns["system"] + ns["disk"]) / (b - a)

    def wakes(self, thread, a, b):
        """[(end, length)] of the times of 8 ms and more that a thread slept in a range. The last one can reach the end of it."""
        out, begin, at = [], None, a
        for n in self.slices.get(thread, ()):
            if n.end <= a or n.begin >= b:
                continue
            if n.user + n.system > (n.end - n.begin) / 5:
                if n.begin - at >= 8 * MS:
                    out.append((n.begin, n.begin - at))
                at = n.end
        return out + ([(b, b - at)] if b - at >= 8 * MS else [])

    def ended_by(self, thread, other, a, b):
        """Whether another thread stopped when this one woke up, went on, or had stopped before. By the length of the sleep."""
        what = Counter()
        for end, length in self.wakes(thread, a, b):
            if end >= b - MS:
                what["at the end of the pause it was still busy" if self.busy(other, end - 8 * MS, end - MS) >= .5 else "it had stopped before"] += length
            elif self.busy(other, end - 8 * MS, end - MS) < .4:
                what["it had stopped before"] += length
            else:
                what["it went on after the wait, so it did not end it" if self.busy(other, end + 2 * MS, end + 10 * MS) >= .5 else "it stopped as the wait ended"] += length
        return what.most_common(1)[0][0] if what else ""

    def raw(self, thread, a, b):
        """What macOS says itself about one thread in a range: user, kernel, asleep in two ways, ready."""
        ns, seen, v = Counter(), 0, self.slices.get(thread, ())
        for i in range(bisect_right(self.ends.get(thread, ()), a), len(v)):
            n = v[i]
            if n.begin >= b:
                break
            part, span = min(n.end, b) - max(n.begin, a), max(1, n.end - n.begin)
            seen += part
            ns["user"] += n.user * part / span
            ns["system"] += n.system * part / span
            for state in (n.before, n.after):
                ns[{UNINTERRUPTIBLE: "disk", WAITING: "wait"}.get(state, "ready")] += (span - n.user - n.system) * part / span / 2
        ns["wait"] += b - a - seen  # Nobody wrote a note while it slept.
        for k in ("ready", "disk", "wait"):
            if ns[k] < 0:
                owed, ns[k] = -ns[k], 0
                for other in ("wait", "ready", "disk", "user", "system"):
                    take = min(owed, max(0, ns[other]))
                    ns[other], owed = ns[other] - take, owed - take
        return ns

    @staticmethod
    def paging(length, d, every):
        """Take the time that threads waited for pages of files out of their sleep.

        macOS adds it up for the process. Whoever waits for a page wakes up for each of them, so it uses the kernel in between.
        """
        if d.page_wait <= 0:
            return
        who = {t: v["system"] for t, v in every.items() if v["wait"] >= length / 10 and v["system"] >= v["wait"] / 200}
        for t, system in who.items():
            took = min(every[t]["wait"], d.page_wait * system / sum(who.values()))
            every[t]["wait"] -= took
            every[t]["paging"] = took


class Pause:
    """One thread between two moments. The parts add up to the time between them."""

    def __init__(self, looks, thread, a, b, frame=None, follow=True):
        self.thread, self.begin, self.end, self.ns, self.count = thread, a, b, Counter(), Counter()
        asleep, seen, user = [], 0, 0
        for length, d, grown, every in looks.view(a, b):
            mine = every.get(thread) or Counter(wait=length)
            self.add(looks.page, d, grown, mine)
            seen, user = seen + length, user + mine["user"]
            self.count.update(d._asdict())
            if mine["wait"] >= length / 4:
                asleep.append((mine["wait"], length, {t: v for t, v in every.items() if t != thread}))
        self.ns["unseen"] = b - a - seen
        self.walks, self.files = looks.walks.get(frame, ()), looks.files.get(frame, ())
        self.cores, self.before = looks.cores.get((frame, thread)), looks.before.get((frame, thread))
        self.tables = max(0, self.walks[-1].tables - self.walks[0].tables) >> 10 if len(self.walks) > 1 else 0  # KiB
        if self.tables and self.count["user"]:
            share = min(1, user / (self.count["user"] * US))
            self.ns["translate"] = min(self.ns["compute"], self.tables * TRANSLATE * share)
            self.ns["compute"] -= self.ns["translate"]
        # Threads that were busy while this one slept: [(share of the sleep, thread, its parts)]. That is no proof of a wait for them.
        self.beside = []
        for share, t in self.others(asleep) if follow else ():
            other = Pause(looks, t, a, b, frame, False)
            self.beside.append((share, t, Counter({k: v for k, v in other.ns.items() if k not in ("wait", "ready", "unseen")}),
                                looks.ended_by(thread, t, a, b), other.cores))

    def add(self, page, d, grown, mine):
        # Every page that a thread touches first is a fault. The footprint grows with it, unless DXMT had registered that memory with
        # Metal before. Then all of it was counted at that moment, and the touch only maps a page.
        ns, files = self.ns, grown["files"] / page
        touched = max(0, d.faults - files - d.unpacked - d.cow)
        own = min(touched, max(0, grown["footprint"] - grown["metal"]) / page)
        metal = min(touched - own, max(0, grown["metal"], grown["mapped"] - grown["footprint"]) / page)
        cost = dict(touch_own=own * TOUCH, touch_metal=metal * TOUCH, unpack=d.unpacked * UNPACK, file=files * TOUCH + d.pageins * PAGE_IN)
        kernel, every = mine["system"], sum(cost.values())
        share = kernel / max(d.system * US, kernel) if kernel else 0
        scale = min(share, kernel / every) if every else 0
        for k, v in cost.items():
            ns[k] += v * scale
        ns["kernel"] += kernel - every * scale
        # A fault also slows the program itself down.
        extra = min(mine["user"], (own + metal) * share * TOUCH_USER)
        if extra:
            ns["touch_own"] += extra * own / (own + metal)
            ns["touch_metal"] += extra * metal / (own + metal)
        ns["compute"] += mine["user"] - extra
        ns["file"] += mine["paging"]
        ns["wait"] += mine["wait"]
        ns["read" if d.read >= 1 << 16 else "stuck"] += mine["disk"]
        ns["ready"] += mine["ready"]

    @staticmethod
    def others(asleep):
        total, share = sum(w for w, *_ in asleep), Counter()
        for wait, length, every in asleep:
            for t, v in every.items():
                share[t] += min(length, sum(v[k] for k in ("user", "system", "disk", "paging"))) * wait / length
        return [(v / total, t) for t, v in share.most_common(4) if v >= total / 4] if total else []

    @property
    def top(self):
        return self.ns.most_common(1)[0][0]

    def groups(self):
        """The five questions of the brief, in ms."""
        n = lambda *k: sum(self.ns[x] for x in k) / MS
        return dict(compute=n("compute"), translate=n("translate"), memory=n("touch_own", "touch_metal"), short_of_memory=n("unpack", "stuck"),
                    disk=n("file", "read"), other_kernel=n("kernel"), wait=n("wait"), ready=n("ready"), unseen=n("unseen"))

    def facts(self):
        """The counters of the whole process during the looks, in words."""
        c, mib = self.count, 1 << 20
        out = [f"process: {c['user'] / 1000:.0f} ms in code and {c['system'] / 1000:.0f} ms in the kernel on all threads"]
        out += [f"{c['faults']:.0f} faults"]
        out += [f"{c['unpacked']:.0f} pages decompressed"] if c["unpacked"] >= 100 else []
        out += [f"{c['swapins']:.0f} read back from swap"] if c["swapins"] >= 1 else []
        out += [f"{c['pageins']:.0f} page-ins"] if c["pageins"] >= 10 else []
        out += [f"{c['page_wait'] / MS:.0f} ms of waiting for them on all threads"] if c["page_wait"] >= MS else []
        out += [f"{c['read'] / mib:.0f} MiB read"] if c["read"] >= mib else []
        out += [f"footprint {c['footprint'] / mib:+.0f} MiB, of that Metal {c['metal'] / mib:+.0f} MiB"] if max(abs(c["metal"]), abs(c["footprint"])) >= mib else []
        out += ["mapped files: " + ", ".join(f"{f.name} {f.gained:+.1f} MiB in memory" + (
            f" and {f.views} new views of {f.fresh:.1f} MiB, {f.present:.1f} MiB of that in memory" if f.views else "") for f in self.files[:6])] if self.files else []
        out += [f"Rosetta's tables +{self.tables} KiB"] if self.tables else []
        out += [f"{c['unix']:.0f} system calls"] if c["unix"] >= 5000 else []
        out += [f"Game Mode {'on' if self.walks[-1].mode > 1 else 'off'}"] if self.walks and self.walks[-1].mode else []
        return out

    @staticmethod
    def on(cores):
        """The kinds of core that a thread ran on, in words."""
        out = [f"{c.ms:.0f} ms on {name} cores at {c.ghz:.1f} GHz, {c.speed:.1f} instructions per ns" for name, c in (("the fastest", cores.fast), ("other", cores.slow)) if c.ms >= 1]
        out += ["the fastest cores alone would have saved " + ("an unknown time" if cores.saved is None else f"{cores.saved:.0f} ms")]
        return "; ".join(out) + f"; priority {cores.priority}, class {cores.qos}"

    def lines(self):
        whole = self.end - self.begin
        for k, v in self.ns.most_common():
            if v >= max(MS, whole / 100):
                yield f"{v / MS:7.1f} ms {v / whole:4.0%}  {PARTS[k]}"
                if k == "wait":
                    for share, t, parts, end, cores in self.beside[:3]:
                        did = ", ".join(f"{n / MS:.0f} ms {k}" for k, n in parts.most_common(3) if n >= MS)
                        yield f"{'':16}for {share:.0%} of it thread {t} was busy{', and ' + end if end else ''}. In the whole pause it did {did}"
                        if cores:
                            yield f"{'':20}{self.on(cores)}"
        if self.cores:
            yield "this thread: " + self.on(self.cores)
        yield "; ".join(self.facts())

    def data(self):
        return dict(thread=self.thread, ms=(self.end - self.begin) / MS, top=self.top, owner=OWNERS[self.top][0], parts_ms={k: v / MS for k, v in self.ns.most_common() if v},
                    groups_ms=self.groups(), process={k: v for k, v in self.count.items() if k != "at"}, rosetta_kib=self.tables, files=[f._asdict() for f in self.files],
                    cores=self.cores and self.cores._asdict(), cores_before=self.before and self.before._asdict(), game_mode=self.walks[-1].mode if self.walks else 0,
                    beside=[dict(share=s, thread=t, parts_ms={k: v / MS for k, v in p.items() if v}, end=e, cores=c and c._asdict()) for s, t, p, e, c in self.beside])


def steps(recording, least=25):
    """Presents that came late, whether they were shown or not."""
    for p, c in zip(recording.frames, recording.frames[1:]):
        if c.ticket == p.ticket + 1 and c.request - p.request >= least * MS:
            yield p, c


def of_gap(looks, gap):
    """What the presenting thread of a gap did, and the thread that let the frame go on, if freezes.py found one."""
    a, b = gap.prev.request, gap.cur.request
    if not any(a < t < b for t in looks.at[bisect_right(looks.at, a):][:1]):
        return []
    linked = next((p.detail["thread"] for p in gap.pieces if p.proof.startswith("via_") and p.detail.get("thread")), 0)
    return [Pause(looks, t, a, b, gap.cur.ticket) for t in dict.fromkeys((gap.cur.thread, linked)) if t]


def pauses(recording, looks, least=25, threads=()):
    return [(c, [Pause(looks, t, p.request, c.request, c.ticket) for t in (threads or (c.thread,))]) for p, c in steps(recording, least)]


def report(recording, found, top=12, out=sys.stdout):
    say = lambda *a: print(*a, file=out)
    total, whole = Counter(), 0
    for _, v in found:
        total.update(v[0].ns)
        whole += v[0].end - v[0].begin
    say(f"{len(found)} late presents, {whole / MS:.0f} ms from one present to the next. What the presenting thread did, longest first.")
    for c, v in sorted(found, key=lambda x: x[1][0].begin - x[1][0].end)[:top]:
        for p in v:
            say(f"\n{(p.end - p.begin) / MS:7.1f} ms  frame {c.ticket}  {recording.clock(c.request)}  thread {p.thread}")
            for line in p.lines():
                say("     " + line)
    say(f"\nAll late presents together\n{'ms':>9} {'share':>6}  what, owner, fix in reach")
    for k, v in total.most_common():
        if v >= MS:
            say(f"{v / MS:9.1f} {v / whole:6.1%}  {PARTS[k]}\n{'':18}{OWNERS[k][0]}" + (f": {OWNERS[k][1]}" if OWNERS[k][1] else ""))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("recording", type=Path)
    parser.add_argument("--least", type=float, default=25, metavar="MS", help="shortest time between two presents to report")
    parser.add_argument("--thread", type=int, action="append", default=[], help="look at this thread instead of the presenting one")
    parser.add_argument("--top", type=int, default=12)
    parser.add_argument("--json", action="store_true")
    a = parser.parse_args()
    try:
        recording = freezes.Recording(a.recording)
    except (OSError, ValueError) as error:
        raise SystemExit(str(error))
    looks = Looks(recording)
    if not looks.ticks:
        raise SystemExit("This recording has no looks. Set DXMT_LAB_PAUSES=1 with a build that has patch 65.")
    found = pauses(recording, looks, a.least, a.thread)
    if a.json:
        print(json.dumps([dict(ticket=c.ticket, clock=recording.clock(c.request), threads=[p.data() for p in v]) for c, v in found], indent=1))
    else:
        report(recording, found, a.top)


if __name__ == "__main__":
    main()
