#!/usr/bin/env python3
"""Log the memory of the whole Mac once a second, and show it beside the pauses of a recording. See Capture.md.

The numbers are the kernel's own counters, read directly. No process is started or named.
"""
import argparse
from collections import namedtuple
import contextlib
import ctypes
import os
from pathlib import Path
import re
import sys
import threading
import time

if __name__ == "__main__":
    sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import passes  # noqa: E402

PAUSE_MS = 50
ROOM = 1024  # Pages compressed in a second, 16 MB. Ordinary seconds had none. In one with 54 MB free it was over 1 GB.
COUNTS = ("pageins", "swapins", "swapouts", "compressions", "decompressions")
Sample = namedtuple("Sample", ("free", "compressed", "swapped", "pressure", *COUNTS))  # MB, macOS's level, pages since the start of macOS
Line = namedtuple("Line", ("time", *Sample._fields))  # Unix time. Here the counts are those since the line before.
LINE = re.compile(r"(\d+\.\d{3}) \d\d:\d\d:\d\d free=(\d+) compressed=(\d+) swapped=(\d+) pressure=(\d+)"
                  + "".join(rf" {n}=(\d+|-)" for n in COUNTS) + r"\n")


# ---- The counters ----

class Statistics(ctypes.Structure):
    """struct vm_statistics64 in <mach/vm_statistics.h>, up to what HOST_VM_INFO64_REV1_COUNT covers."""
    _fields_ = [(name, kind) for kind, names in (
        (ctypes.c_uint32, "free active inactive wired"),
        (ctypes.c_uint64, "zero_filled reactivated pageins pageouts faults cow_faults lookups hits purges"),
        (ctypes.c_uint32, "purgeable speculative"), (ctypes.c_uint64, "decompressions compressions swapins swapouts"),
        (ctypes.c_uint32, "compressor throttled external internal"), (ctypes.c_uint64, "in_compressor")) for name in names.split()]


class Swap(ctypes.Structure):
    """struct xsw_usage in <sys/sysctl.h>."""
    _fields_ = [("total", ctypes.c_uint64), ("free", ctypes.c_uint64), ("used", ctypes.c_uint64),
                ("page", ctypes.c_uint32), ("encrypted", ctypes.c_uint32)]


SYSTEM = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
SYSTEM.mach_host_self.restype = ctypes.c_uint32
HOST = SYSTEM.mach_host_self()  # Once, because each call adds a reference.
WORDS = ctypes.sizeof(Statistics) // 4


def system_value(name, kind):
    value = kind()
    room = ctypes.c_size_t(ctypes.sizeof(value))
    if SYSTEM.sysctlbyname(name, ctypes.byref(value), ctypes.byref(room), None, ctypes.c_size_t(0)):
        raise OSError(ctypes.get_errno(), f"Cannot read {name.decode()}")
    return value


def sample():
    s, words, page = Statistics(), ctypes.c_uint32(WORDS), ctypes.c_size_t()
    if (SYSTEM.host_page_size(HOST, ctypes.byref(page)) or SYSTEM.host_statistics64(HOST, 4, ctypes.byref(s), ctypes.byref(words))
            or words.value != WORDS):
        raise OSError("Cannot read the memory counters.")
    mb = lambda pages: pages * page.value >> 20
    # Speculative pages hold file data already. vm_stat leaves them out of "free" as well.
    return Sample(mb(max(0, s.free - s.speculative)), mb(s.compressor), system_value(b"vm.swapusage", Swap).used >> 20,
                  system_value(b"kern.memorystatus_vm_pressure_level", ctypes.c_uint32).value, *(getattr(s, n) for n in COUNTS))


# ---- record ----

HEADER = ("# Memory of the whole Mac, one line a second. free, compressed and swapped are MB. pressure is macOS's own level: 1 normal, "
          "2 warning, 4 critical.\n# The other numbers are pages since the line before.\n")


@contextlib.contextmanager
def log(path, every=1, look=sample):
    """Write a new file until the block ends. A failure lands in the list and never stops the launch."""
    trouble, end = [], threading.Event()

    def run():
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w", encoding="ascii") as out:
                out.write(HEADER)
                last, due = None, time.monotonic()
                while True:
                    now, at = look(), time.time()
                    values = [f"{n}={getattr(now, n)}" for n in Sample._fields[:4]]
                    values += [f"{n}={getattr(now, n) - getattr(last, n) if last else '-'}" for n in COUNTS]
                    out.write(f"{at:.3f} {time.strftime('%H:%M:%S', time.localtime(at))} {' '.join(values)}\n")
                    out.flush()
                    last, due = now, due + every
                    if due <= time.monotonic():  # A slow second. Do not write two lines at once.
                        due = time.monotonic() + every
                    if end.wait(max(0, due - time.monotonic())):
                        return
        except Exception as error:
            trouble.append(error)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        yield trouble
    finally:
        end.set()
        thread.join(5)


# ---- report ----

def read(path):
    """The complete lines. The last one may be cut off, because the Mac or the tool can stop at any time."""
    found = [LINE.fullmatch(x) for x in path.read_text("ascii", "replace").splitlines(True) if not x.startswith("#")]
    if None in found[:-1]:
        raise ValueError(f"Damaged memory log: {path.name}")
    lines = [Line(float(m[1]), *(int(x) if x != "-" else None for x in m.groups()[1:])) for m in found if m]
    if len(lines) < 2:
        raise ValueError(f"The memory log is too short: {path.name}")
    return lines


def around(lines, begin, end):
    """The lines whose second touches this time. Each covers the time since the line before."""
    return [b for a, b in zip(lines, lines[1:]) if a.time < end and b.time > begin]


def state(near):
    """What the Mac's memory was like. Page-ins and decompressions also happen with plenty of memory, so they decide nothing."""
    if not near:
        return "not logged"
    for reason, found in (("to disk", lambda x: x.swapouts), ("pressure", lambda x: x.pressure > 1), ("compressing", lambda x: x.compressions >= ROOM)):
        if any(map(found, near)):
            return "SHORT, " + reason
    return "read back" if any(x.swapins for x in near) else "no"


def pauses(capture):
    """[(begin, end, gap)] in Unix time, longest first. The recorder kept its start in whole seconds, so each can be up to 1 s later."""
    shown = {f.head.ticket: f.head.shown for f in capture.frames}
    late = passes.gaps(capture, capture.known, len(capture.frames))["longest"]
    ends = [(capture.wall + (shown[g["ticket"]] - capture.opened) / 1e9, g) for g in late if g["interval_ms"] > PAUSE_MS]
    return [(end - g["interval_ms"] / 1000, end, g) for end, g in ends]


def cause(text):
    """The reader's name for a cause, as in the list of the longest gaps."""
    m = re.match(r"(\S+) proof=(\S+)", text or "")
    return "" if not m else m[1] if m[2] == "none" else f"{m[2]}:{m[1]}"


def report(lines, capture, out=sys.stdout):
    say = lambda *a: print(*a, file=out)
    if not capture.wall:
        raise ValueError("This recording has no clock time.")
    row = lambda first, x, last: say(f"{first:39}{x.free:>8.0f}{x.compressed:>12.0f}{x.swapped:>9.0f}{x.pageins:>10.0f}{x.swapins:>10.0f}"
                                     f"{x.swapouts:>11.0f}{x.compressions:>14.0f}{x.decompressions:>16.0f}  {last}".rstrip())
    def worst(near):
        return Line(None, *((min if n == "free" else max)(getattr(x, n) for x in near) for n in Sample._fields))
    def share(q):  # Of all seconds. For free memory, less is worse.
        return Line(None, *(passes.quantile(sorted((getattr(x, n) for x in lines[1:]), reverse=n == "free"), q) for n in Sample._fields))
    found = [(g, around(lines, a, b + 1)) for a, b, g in pauses(capture)]
    say(f"Memory of the whole Mac at each pause over {PAUSE_MS} ms")
    say("Each row shows the worst of the seconds in which the pause can have been, usually two or three. Counts are pages in one second.")
    say(f"{'':39}{'free MB':>8}{'compressed':>12}{'swapped':>9}{'page-ins':>10}{'swap-ins':>10}{'swap-outs':>11}{'compressions':>14}{'decompressions':>16}"
        "  short of memory?")
    row("usual second", share(.5), "")
    row("one second in 20 is at least this bad", share(.95), "")
    for g, near in found:
        first = f"{g['interval_ms']:7.1f} ms  frame {g['ticket']}  {g['clock']}"
        row(first, worst(near), state(near)) if near else say(f"{first:131}not logged")
        if cause(g["cause"]):
            say(f"{'':11}{cause(g['cause'])}")
    if not found:
        say(f"No pause over {PAUSE_MS} ms.")
    states, seconds = [state(near) for _, near in found], [state([x]) for x in lines[1:]]
    total = lambda which, name: sum(x.startswith(name) for x in which)
    count = lambda name: f"{total(states, name)} of {len(states)} pauses"
    if total(states, "SHORT"):
        say(f"The Mac was SHORT of memory at {count('SHORT')}. macOS moved memory to disk, reported memory pressure or compressed at "
            "least 16 MB in a second to make room.")
    elif len(states) > states.count("not logged"):
        say("The Mac was not short of memory at any logged pause.")
    if "read back" in states:
        say(f"At {count('read back')}, memory that had been moved to disk earlier was read back.")
    if "not logged" in states:
        say(f"The log does not cover {count('not logged')}.")
    say(f"In the whole log, {total(seconds, 'SHORT')} of {len(seconds)} seconds were short of memory. "
        "A shortage in the same second is a hint, not a cause.")
    for a, b in zip(lines, lines[1:]):
        if b.time - a.time > 5 or b.time < a.time:
            say(f"WARNING: the log has a hole of {b.time - a.time:.0f} s after {time.strftime('%H:%M:%S', time.localtime(a.time))}. "
                "If the Mac slept, later pauses do not line up with it.")


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("log", type=Path, help="Memory-….txt")
    p.add_argument("capture", type=Path, help="Passes-….bin of the same launch")
    a = p.parse_args()
    try:
        lines, (good, bad) = read(a.log), passes.usable(a.capture)
        if not good:
            raise ValueError("No usable recording: " + "; ".join(f"{n}: {why}" for n, why in bad))
        report(lines, good[0])  # The longest one is the game.
    except (OSError, ValueError) as e:
        sys.exit(f"memory.py: {e}")


if __name__ == "__main__":
    main()
