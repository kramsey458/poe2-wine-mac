#!/usr/bin/env python3
"""Summarize emitted numeric LABHITCH intervals. Input may omit most presentations."""
import argparse
import heapq
import json
import re
import sys

MARK = b"LABHITCH "
GPU = "end gpuGap busy lag".split()
CALLER = "air lib gfx cs acq rest gfxN csN".split()
TOTAL = "allAir allLib allGfx allCs allGfxN allCsN".split()
FIELDS = "n req show end gap calls gpuGap busy lag".split() + CALLER + TOTAL + ["flags", "drop", "lost"]
ROW = re.compile(MARK + b" ".join(k.encode() + rb"=(0|[1-9][0-9]{0,19})" for k in FIELDS))
PARTIAL, CHANGED, DROP, CLOCK, CPU = 1, 2, 4, 8, 16
MAX_LINE = 1024


def rows(stream):
    # Bound memory even for unrelated binary output or an unterminated line.
    while raw := stream.readline(MAX_LINE + 1):
        match = raw.startswith(MARK)
        if len(raw) > MAX_LINE or not raw.endswith(b"\n"):
            while raw and not raw.endswith(b"\n"):
                raw = stream.readline(MAX_LINE + 1)
            if match:
                yield None
        elif match:
            yield raw[:-1].removesuffix(b"\r")


def valid(d):
    flags = d["flags"]
    req, show, end = d["req"], d["show"], d["end"]
    prev_req, prev_show = req - d["calls"], show - d["gap"]
    if (max(d.values()) >= 1 << 64 or max(req, show, end) > 10**18 or flags & ~31 or flags & CLOCK
            or bool(flags & DROP) != bool(d["drop"]) or d["n"] < 2 + d["drop"]
            or not (0 < prev_req < req <= show and prev_req <= prev_show < show)):
        return False
    if not flags & PARTIAL:
        prev_end = end - d["gpuGap"]
        if not (prev_req <= prev_end <= prev_show and prev_end < end and req <= end <= show
                and d["busy"] <= d["gpuGap"] and d["lag"] == show - end):
            return False
    if not flags & CPU and any(d[k] and not d[k + "N"] for k in ("gfx", "cs", "allGfx", "allCs")):
        return False
    if flags & CHANGED:
        return not any(d[k] for k in CALLER)
    if flags & CPU:
        return True
    # Thread totals can overlap. Only this presenting thread must partition calls.
    local = ("air", "lib", "gfx", "cs", "gfxN", "csN")
    return (sum(d[k] for k in CALLER[:6]) == d["calls"]
            and all(d[k] <= d[a] for k, a in zip(local, TOTAL)))


def event(d, segment):
    out = {k: d[k] for k in ("n", "req", "show", "gap", "calls", "flags", "drop", "lost")}
    out.update(segment=segment, age=d["show"] - d["req"],
               request_minus_previous_show=d["req"] - (d["show"] - d["gap"]))
    flags = d["flags"]
    if not flags & PARTIAL:
        out["queue"] = {k: d[k] for k in GPU}
    if not flags & CPU:
        out["all_threads"] = {k: d[k] for k in TOTAL}
        if not flags & CHANGED:
            out["presenting_thread"] = {k: d[k] for k in CALLER}
    return out


def summarize(stream, limit=5):
    if not 1 <= limit <= 20:
        raise ValueError("Choose 1 to 20 intervals")
    out = dict(scope="emitted intervals only", time_unit="us", clock="monotonic",
               rows=0, malformed=0, duplicate=0,
               ambiguous=False, ignored_after_ambiguity=0, sequence_breaks=0, partial_gpu=0,
               changed_caller=0, invalid_cpu=0, reported_drops=0, reported_lost=0, gaps_ge_50ms=0)
    best, previous, segment = [], None, 1
    for raw in rows(stream):
        if raw == MARK + b"ambiguous=1":
            out["ambiguous"] = True
            continue
        if out["ambiguous"]:
            out["ignored_after_ambiguity"] += 1
            continue
        row = ROW.fullmatch(raw) if raw else None
        if not row or not valid(d := dict(zip(FIELDS, map(int, row.groups())))):
            out["malformed"] += 1
            continue
        if previous and all(d[k] == previous[k] for k in ("n", "req", "show")):
            out["duplicate" if d == previous else "malformed"] += 1
            continue
        if previous:
            # The writer supplies both deltas. Never subtract adjacent sparse rows.
            step = d["n"] - d["drop"] - 1 - previous["n"]
            a = d["req"] - d["calls"] - previous["req"]
            b = d["show"] - d["gap"] - previous["show"]
            if d["lost"] or not (step == a == b == 0 or min(step, a, b) > 0):
                out["sequence_breaks"] += 1
                segment += 1
        previous = d
        out["rows"] += 1
        out["reported_lost"] += d["lost"]
        out["reported_drops"] += d["drop"]
        out["gaps_ge_50ms"] += d["gap"] >= 50000
        for key, bit in (("partial_gpu", PARTIAL), ("changed_caller", CHANGED), ("invalid_cpu", CPU)):
            out[key] += bool(d["flags"] & bit)
        if len(best) < limit or d["gap"] > best[0][0]:
            heapq.heappush(best, (d["gap"], -out["rows"], event(d, segment)))
            if len(best) > limit:
                heapq.heappop(best)
    out["largest"] = [item[2] for item in sorted(best, reverse=True)]
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", nargs="?", default="-", help="Read a local file or stdin (-)")
    parser.add_argument("--limit", type=int, choices=range(1, 21), default=5)
    args = parser.parse_args()
    try:
        if args.path == "-":
            result = summarize(sys.stdin.buffer, args.limit)
        else:
            with open(args.path, "rb") as source:
                result = summarize(source, args.limit)
    except OSError:
        parser.error("Cannot read the input")
    print(json.dumps(result, indent=2))
