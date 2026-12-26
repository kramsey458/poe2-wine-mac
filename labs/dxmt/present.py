#!/usr/bin/env python3
"""Pair complete 240-present alternations using Metal's display clock."""
import argparse
import math
import re
from pathlib import Path


def parse(lines):
    markers, policies = {}, {}
    for line in lines:
        m = re.search(r"\bLABPRESENT ticket=(\d+) displayed=(\d+) time=([\d.]+)\s*$", line)
        if m:
            ticket, count, time = m.groups()
            if int(ticket) in markers:
                raise ValueError("duplicate display marker, supply a single session")
            markers[int(ticket)] = int(count), float(time)
        m = re.search(r"\bLABTEXTUREWINDOW (\d+) ([01]) \d+\s*$", line)
        if m:
            ticket, enabled = map(int, m.groups())
            if ticket in policies:
                raise ValueError("duplicate policy marker, supply a single queue")
            policies[ticket] = enabled
    return markers, policies


def compare(markers, policies, start, cycles):
    if start < 0 or start % 960 or cycles <= 0:
        raise ValueError("start on a nonnegative multiple of 960 and use at least one cycle")
    # The first 60 intervals after each policy change are for settling.
    # One missing block removes its entire ABBA cycle from the paired result.
    complete, included = [], []
    for base in range(start, start + 960 * cycles, 960):
        blocks = []
        for i, policy in enumerate((0, 1, 1, 0)):
            t = base + i * 240
            if any(policies.get(k) != policy for k in range(t + 120, t + 241, 60)):
                raise ValueError(f"missing or inconsistent policy at block {t}")
            if t + 60 not in markers or t + 240 not in markers:
                raise ValueError(f"missing display boundary at block {t}")
            first, a = markers[t + 60]
            last, b = markers[t + 240]
            if not (0 < a < b and math.isfinite(b) and 0 < last - first <= 180):
                raise ValueError(f"inconsistent display clock or count at block {t}")
            blocks.append((policy, last - first, b - a))
        included.extend(blocks)
        if all(n == 180 for _, n, _ in blocks):
            complete.extend(blocks)
        else:
            print(f"cycle {base} incomplete, counts {[n for _, n, _ in blocks]}")
    return complete, included


def summary(name, blocks):
    if not blocks:
        raise ValueError("no complete cycles")
    rates = []
    for policy in (0, 1):
        rows = [(n, t) for p, n, t in blocks if p == policy]
        count = sum(n for n, _ in rows)
        fps = count / sum(t for _, t in rows)
        rates.append(fps)
        print(f"{name} policy={policy} intervals={count} fps={fps:.3f} frame_ms={1000/fps:.4f}")
    print(f"{name} cycles={len(blocks)//4} saved_ms={1000/rates[0]-1000/rates[1]:.4f}")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("log", type=Path)
    p.add_argument("--start", type=int, required=True)
    p.add_argument("--cycles", type=int, required=True)
    args = p.parse_args()
    with args.log.open(errors="replace") as f:
        complete, included = compare(*parse(f), args.start, args.cycles)
    summary("paired", complete)
    if len(complete) != len(included):
        summary("all", included)
