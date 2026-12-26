"""Measure macOS peak memory and time for both digest methods in fresh processes."""

import hashlib
from pathlib import Path
import resource
from statistics import median
import subprocess
import sys
import tempfile
import time
import tracemalloc

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
from assemble import digest


def sample(method, path):
    tracemalloc.start()
    start = time.perf_counter_ns()
    result = hashlib.sha256(path.read_bytes()).hexdigest() if method == "whole" else digest(path)
    elapsed = (time.perf_counter_ns() - start) / 1e6
    print(result, elapsed, resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, tracemalloc.get_traced_memory()[1])


def compare(path):
    entries = {"whole": [], "stream": []}
    hashes = set()
    for i in range(7):
        for method in (reversed(entries) if i % 2 else entries):
            row = subprocess.check_output([sys.executable, "-IB", __file__, method, path], text=True).split()
            hashes.add(row[0])
            entries[method].append(tuple(map(float, row[1:])))
    if len(hashes) != 1:
        raise SystemExit("Inconsistent verification results")
    for method, values in entries.items():
        ms, rss, peak = map(median, zip(*values))
        print(path.stat().st_size, method, f"{ms:.3f} ms, {rss / 2**20:.2f} MiB RSS, {peak:.0f} bytes traced peak")


if __name__ == "__main__":
    if sys.platform != "darwin":
        raise SystemExit("This probe reports macOS ru_maxrss in bytes.")
    if len(sys.argv) == 3 and sys.argv[1] in ("whole", "stream"):
        sample(sys.argv[1], Path(sys.argv[2]))
    elif len(sys.argv) <= 2:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fixture"
            for size in (64 << 10, 128 << 20):
                with path.open("wb") as file:
                    file.truncate(size)
                compare(path)
            if len(sys.argv) == 2:
                compare(Path(sys.argv[1]))
    else:
        raise SystemExit("Usage: HashProbe.py [optional local file]")
