#!/usr/bin/env python3
"""Summarize emitted numeric LABHITCH intervals. Input may omit most presentations."""
import argparse
import heapq
import json
import re
import sys

MARK = b"LABHITCH "
BUILD = b"LABBUILD "
BUILD_FIELDS = "n req calls covered pso active0 active1".split()
SPAN = re.compile(BUILD + b" ".join(k.encode() + rb"=(0|[1-9][0-9]{0,19})" for k in BUILD_FIELDS))
ALLOC = re.compile(rb"(?:info: +)?LABALLOCLOAD type=([0-3]) calls=([1-9][0-9]{0,19}) "
                   rb"totalNs=(0|[1-9][0-9]{0,19}) maxNs=(0|[1-9][0-9]{0,19})")
TYPES = ("direct", "bundle", "compute", "copy")
GPU = "end gpuGap busy lag".split()
CALLER = "air lib gfx cs acq rest gfxN csN".split()
TOTAL = "allAir allLib allGfx allCs allGfxN allCsN".split()
FIELDS = "n req show end gap calls gpuGap busy lag".split() + CALLER + TOTAL + ["flags", "drop", "lost"]
ROW = re.compile(MARK + b" ".join(k.encode() + rb"=(0|[1-9][0-9]{0,19})" for k in FIELDS))
PARTIAL, CHANGED, DROP, CLOCK, CPU = 1, 2, 4, 8, 16
MAX_LINE = 1024


def timing_pattern(prefix, fields):
    names = fields.split()
    return (names, re.compile(prefix + b" ".join(
        k.encode() + rb"=(0|[1-9][0-9]{0,19})" for k in names)))


FEED = b"LABFEED "
FEED_SPEC = timing_pattern(FEED, "n req end prior buffers empty first enter leave start before inside tail")
VIEWS = timing_pattern(rb"(?:info: +)?LABVIEWS ", "bin textures keys made unused")
VIEW_BINS = ((1, 8), (9, 64), (65, 512), (513, None))
WAKE = timing_pattern(b"LABWAKE ", "kind start callback enqueued run end failed")
DRAIN = timing_pattern(b"LABWAKEC ", "n arms sent sync waits observed registration lost")
SUBMIT = timing_pattern(rb"(?:info: +)?LABQWAIT ",
                        "type kind next full entry lock slot ready present encoded published exit "
                        "prior signaled cleared semaphore")
QUEUE_DRAIN = timing_pattern(rb"(?:info: +)?LABQWAITC ", "type admitted written lost allocation_failed")
OPERATIONS = ("execute", "signal", "wait", "present")
WAITS = ("", "async_signal", "shared_event", "command_buffer", "gpu_observed", "registration")


def read_numbers(spec, line):
    fields, pattern = spec
    match = pattern.fullmatch(line)
    if match:
        values = dict(zip(fields, map(int, match.groups())))
        if max(values.values()) < 1 << 64:
            return values


def durations(values, points, labels):
    times = [values[key] for key in points.split()]
    if not times[0] or times[-1] > 10**18 or any(b < a for a, b in zip(times, times[1:])):
        return None
    parts = dict(zip(labels.split(), (b - a for a, b in zip(times, times[1:]))))
    return dict(total=times[-1] - times[0], **parts)


def queue_wait(d, out):
    # Wine's steady clock and Core Animation time need not share an epoch.
    # Report elapsed times within this one record, never assign a display ID.
    if (not d or d["type"] not in (0, 2, 3) or d["kind"] >= len(OPERATIONS)
            or not d["next"] or max(d["full"], d["semaphore"]) > 1
            or bool(d["present"]) != (d["kind"] == 3)):
        return False
    points = "entry lock slot ready " + ("present " if d["present"] else "") + "encoded published exit"
    labels = "lock slot setup " + ("prepare_present " if d["present"] else "") + "encode commit release"
    work = durations(d, points, labels)
    if not work:
        return False
    # The old slot can retire on a different thread before the caller even
    # arrives. Its release must precede slot acquisition. Never add it to work.
    retire = None
    if d["prior"]:
        retire = durations(d, "prior signaled cleared", "signal clear")
        if (not retire or d["cleared"] > d["slot"] or
                (retire["signal"] and not d["semaphore"])):
            return False
    elif d["signaled"] or d["cleared"] or d["semaphore"] or d["full"]:
        return False
    label = TYPES[d["type"]] + "_" + OPERATIONS[d["kind"]]
    item = out.setdefault("submissions", {}).setdefault(label, dict(samples=0, full=0))
    item["samples"] += 1
    item["full"] += d["full"]
    if d["full"]:
        item["max_full_slot"] = max(item.get("max_full_slot", 0), work["slot"])
    if "longest" not in item or work["total"] > item["longest"]["total"]:
        item["longest"] = dict(work, full=bool(d["full"]))
    if retire and ("prior_release" not in item or retire["total"] > item["prior_release"]["total"]):
        item["prior_release"] = retire
    return True


def wake_wait(d, out):
    if not d or not 1 <= d["kind"] < len(WAITS) or d["failed"] > 1:
        return False
    if d["kind"] == 1:
        work = durations(d, "start callback enqueued run end", "until_callback listener dispatch set_event")
    else:
        if d["callback"] or d["enqueued"] or d["run"]:
            return False
        work = durations(d, "start end", "")
    if not work:
        return False
    item = out.setdefault("wakeups", {}).setdefault(WAITS[d["kind"]], dict(samples=0, failed=0))
    item["samples"] += 1
    if d["failed"]:
        item["failed"] += 1
    else:
        if "longest" not in item or work["total"] > item["longest"]["total"]:
            item["longest"] = work
        if "until_callback" in work:
            delay = work["total"] - work["until_callback"]
            item["max_after_callback"] = max(item.get("max_after_callback", 0), delay)
    return True


def drained(d, out):
    if not d or d["n"] == 1 or d["lost"] >= 1 << 32:
        return False
    # Counters are process-wide snapshots. Only lost resets at every drain.
    snap = out.setdefault("wake_drains", dict(samples=0, reported_lost=0))
    snap["samples"] += 1
    snap["reported_lost"] += d["lost"]
    snap["last"] = {k: d[k] for k in DRAIN[0][1:-1]}
    return True


def queue_drain(d, out):
    # Normal queue destruction only. Multiple queues of a type can interleave.
    if (not d or d["type"] not in (0, 2, 3) or d["allocation_failed"] > 1 or d["written"] > 72
            or (d["allocation_failed"] and d["written"]) or d["written"] + d["lost"] != d["admitted"]):
        return False
    item = out.setdefault("queue_retention", {}).setdefault(
        TYPES[d["type"]], dict(queues=0, admitted=0, written=0, lost=0, allocation_failed=0))
    item["queues"] += 1
    for k in ("admitted", "written", "lost", "allocation_failed"):
        item[k] += d[k]
    return True


def timing_row(raw, out):
    if raw.startswith(b"LABWAKE "):
        spec, accept = WAKE, wake_wait
    elif raw.startswith(b"LABWAKEC "):
        spec, accept = DRAIN, drained
    elif raw.startswith((b"LABQWAITC ", b"info:")) and b"LABQWAITC " in raw:
        spec, accept = QUEUE_DRAIN, queue_drain
    elif raw.startswith((b"LABQWAIT ", b"info:")) and b"LABQWAIT " in raw:
        spec, accept = SUBMIT, queue_wait
    else:
        return
    if not accept(read_numbers(spec, raw), out):
        out["invalid_wait_records"] = out.get("invalid_wait_records", 0) + 1


def texture_views(raw, out):
    # Renderer lifetime counts on resource destruction, independent of display time.
    d = read_numbers(VIEWS, raw)
    if not d or d["bin"] >= len(VIEW_BINS) or not d["textures"]:
        return False
    lo, hi = VIEW_BINS[d["bin"]]
    n, keys = d["textures"], d["keys"]
    if (keys < n * lo or (hi is not None and keys > n * hi)
            or d["made"] + d["unused"] > keys or (not d["made"] and d["unused"])):
        return False
    group = out.setdefault("texture_views", {}).setdefault(
        str(d["bin"]), dict(reports=0, textures=0, keys=0, made=0, unused=0))
    group["reports"] += 1
    for k in ("textures", "keys", "made", "unused"):
        group[k] += d[k]
    return True


def rows(stream, out):
    # Accept at most one commit prefix, interval and following build line.
    # A missing or malformed companion never erases a valid interval.
    pending = prefix = attached = None
    while raw := stream.readline(MAX_LINE + 1):
        whole = len(raw) <= MAX_LINE and raw.endswith(b"\n")
        if pending:
            build = raw.startswith(BUILD)
            yield pending, raw[:-1].removesuffix(b"\r") if whole and build else b"" if build else None, attached
            pending = None
        # The optional native submission record precedes its header in
        # the same write. Never seek, skip unrelated output or join by ID.
        if prefix is not None and not raw.startswith(MARK):
            out["invalid_feed_records"] = out.get("invalid_feed_records", 0) + 1
        attached, prefix = prefix, None
        if raw.startswith(FEED):
            prefix = raw[:-1].removesuffix(b"\r") if whole else b""
        if raw.startswith((b"LABVIEWS ", b"info:")) and b"LABVIEWS " in raw:
            if not whole or not texture_views(raw[:-1].removesuffix(b"\r"), out):
                out["invalid_view_records"] = out.get("invalid_view_records", 0) + 1
        if not whole:
            header = raw.startswith(MARK)
            if raw.startswith((b"LABQWAITC ", b"info:")) and b"LABQWAITC " in raw:
                out["invalid_wait_records"] = out.get("invalid_wait_records", 0) + 1
            while raw and not raw.endswith(b"\n"):
                raw = stream.readline(MAX_LINE + 1)
            if header:
                yield None, None, None
        elif raw.startswith(MARK):
            pending = raw[:-1].removesuffix(b"\r")
        elif b"LABALLOCLOAD " in raw and (match := ALLOC.fullmatch(raw[:-1].removesuffix(b"\r"))):
            kind, count, total, peak = map(int, match.groups())
            if peak <= total and max(total, count) < 1 << 64:
                # Keep these separate from intervals. Summed device call times can overlap.
                device = out.setdefault("allocator_totals", {}).setdefault(
                    TYPES[kind], dict(reports=0, calls=0, total_ns=0, max_ns=0))
                device["reports"] += 1
                device["calls"] += count
                device["total_ns"] += total
                device["max_ns"] = max(device["max_ns"], peak)
        else:
            timing_row(raw[:-1].removesuffix(b"\r"), out)
    if prefix is not None:
        out["invalid_feed_records"] = out.get("invalid_feed_records", 0) + 1
    if pending:
        yield pending, None, attached


def submission(row, raw):
    f = read_numbers(FEED_SPEC, raw)
    if (not f or row["flags"] & (PARTIAL | DROP | CLOCK) or row["lost"]
            or any(f[k] != row[k] for k in ("n", "req", "end"))):
        return None
    prev, first, enter, leave = (f[k] for k in ("prior", "first", "enter", "leave"))
    start, end, busy = f["start"], row["end"], row["busy"]
    before, inside = f["before"], f["inside"]
    rest = row["gpuGap"] - busy - before - inside
    if (prev != end - row["gpuGap"] or not 0 < f["buffers"] or f["empty"] > f["buffers"]
            or not row["req"] - row["calls"] <= first <= enter <= start <= end
            or not row["req"] <= enter <= leave <= 10**18 or before < first - prev or rest < 0 or f["tail"] > before
            or before > max(0, enter - prev)
            or before + inside > max(0, min(leave, start) - prev)
            or inside > max(0, leave - max(first, prev))
            or end - max(prev, start) > busy or (f["empty"] == f["buffers"] and busy)
            or (start == end and not f["empty"])):
        return None
    # For a single command each piece is determined independently.
    if f["buffers"] == 1 and (first != enter or busy != end - max(prev, start)
            or before != max(0, enter - prev) or inside != max(0, min(leave, start) - max(prev, enter))):
        return None
    return dict(**f, outside_commit=before-f["tail"], after_return=rest, request_to_commit=enter-row["req"],
                commit_call=leave-enter, start_minus_return=start-leave)


def build_interval(row, raw):
    match = SPAN.fullmatch(raw)
    if not match or row["flags"] & CPU:
        return None
    values = dict(zip(BUILD_FIELDS, map(int, match.groups())))
    if (max(values.values()) >= 1 << 64 or any(values[k] != row[k] for k in ("n", "req", "calls"))
            or not values["pso"] <= values["covered"] <= row["calls"]):
        return None
    # A worker can observe completion, then be descheduled before it closes
    # the interval under the recorder lock. A row with a live scope can thus
    # give only an upper bound on the measured work up to this point.
    return dict(coverage_upper_bound=bool(values["active1"]),
                **{k: values[k] for k in BUILD_FIELDS[3:]})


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


def event(d, segment, builds):
    out = {k: d[k] for k in ("n", "req", "show", "gap", "calls", "flags", "drop", "lost")}
    out.update(segment=segment, age=d["show"] - d["req"],
               request_minus_previous_show=d["req"] - (d["show"] - d["gap"]))
    # Partition only the time between the two visible frames. Requests and
    # GPU work may predate the prior scanout, so clip them to that boundary.
    before = max(0, out["request_minus_previous_show"])
    remaining = d["gap"] - before
    stages = out["display_interval"] = dict(before_request=before)
    if builds is not None:
        # Build coverage is measured from request to request. At most all of
        # it can overlap the late portion. No claim about blocking is possible.
        out["builds"] = dict(builds, before_request_without_build_min=max(0, before - builds["covered"]))
    flags = d["flags"]
    if flags & PARTIAL:
        stages["after_request_unknown"] = remaining
    else:
        after = min(remaining, d["lag"])
        stages.update(request_to_gpu_end=remaining - after, after_gpu_end=after)
        out["queue"] = {k: d[k] for k in GPU}
    if not flags & CPU:
        out["all_threads"] = {k: d[k] for k in TOTAL}
        if not flags & CHANGED:
            out["presenting_thread"] = {k: d[k] for k in CALLER}
    return out


def summarize(stream, limit=5, *, lag_change=False):
    if not 1 <= limit <= 20:
        raise ValueError("Choose 1 to 20 intervals")
    out = dict(scope="emitted intervals only", time_unit="us", clock="monotonic",
               rows=0, malformed=0, duplicate=0,
               ambiguous=False, ignored_after_ambiguity=0, sequence_breaks=0, partial_gpu=0,
               changed_caller=0, invalid_cpu=0, reported_drops=0, reported_lost=0, gaps_ge_50ms=0)
    best, previous, segment = [], None, 1
    previous_span = previous_feed = previous_output = None
    for raw, span, feed in rows(stream, out):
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
            if (previous_feed is not None or feed is not None) and (previous_feed != feed or d != previous):
                out["invalid_feed_records"] = out.get("invalid_feed_records", 0) + 1
                if previous_output:
                    previous_output.pop("submission", None)
            if previous_span != span or d != previous:
                out["invalid_build_records"] = out.get("invalid_build_records", 0) + 1
                if previous_output:
                    previous_output.pop("builds", None)
            continue
        if previous:
            # The writer supplies both deltas. Never subtract adjacent sparse rows.
            step = d["n"] - d["drop"] - 1 - previous["n"]
            a = d["req"] - d["calls"] - previous["req"]
            b = d["show"] - d["gap"] - previous["show"]
            # Adjacent complete rows must agree on the shared GPU endpoint.
            # Never estimate a duration from the distance between sparse rows.
            if (lag_change and step == 0 and not ((d["flags"] | previous["flags"]) & PARTIAL)
                    and previous["end"] + d["gpuGap"] != d["end"]):
                lag_change = False
            if d["lost"] or not (step == a == b == 0 or min(step, a, b) > 0):
                out["sequence_breaks"] += 1
                segment += 1
        previous, previous_span, previous_feed, previous_output = d, span, feed, None
        out["rows"] += 1
        out["reported_lost"] += d["lost"]
        out["reported_drops"] += d["drop"]
        out["gaps_ge_50ms"] += d["gap"] >= 50000
        for key, bit in (("partial_gpu", PARTIAL), ("changed_caller", CHANGED), ("invalid_cpu", CPU)):
            out[key] += bool(d["flags"] & bit)
        builds = None
        if span is not None:
            builds = build_interval(d, span)
            if builds is None:
                out["invalid_build_records"] = out.get("invalid_build_records", 0) + 1
        timing = submission(d, feed) if feed is not None else None
        if feed is not None and timing is None:
            out["invalid_feed_records"] = out.get("invalid_feed_records", 0) + 1
        if len(best) < limit or d["gap"] > best[0][0]:
            previous_output = event(d, segment, builds)
            if timing:
                previous_output["submission"] = timing
            heapq.heappush(best, (d["gap"], -out["rows"], previous_output))
            if len(best) > limit:
                heapq.heappop(best)
    for name, totals in out.get("queue_retention", {}).items():
        totals["observed"] = sum(out.get("submissions", {}).get(name + "_" + kind, {}).get("samples", 0)
                                 for kind in OPERATIONS)
    out["largest"] = [item[2] for item in sorted(best, reverse=True)]
    if lag_change and not any(out[k] for k in ("ambiguous", "malformed", "sequence_breaks", "reported_lost")):
        for item in out["largest"]:
            if item["flags"] or item["drop"] or item["lost"]:
                continue
            # valid() checked both GPU endpoints. Both intervals use the
            # same pair of displayed tickets, even on a sparse stream.
            queue = item["queue"]
            change = item["gap"] - queue["gpuGap"]
            queue.update(previous_lag=queue["lag"] - change, lag_change=change)
    return out


def explain(out):
    """Display durations and coverage. Never infer causal links across queues."""
    def ms(us):
        return f"{us / 1000:.2f} ms"

    yield f'{out["rows"]} sampled display intervals, {out["gaps_ge_50ms"]} at least 50 ms.'
    if not out["rows"]:
        yield "No usable display intervals. Frame rate and display stalls are unknown."
    if (any(out.get(k) for k in ("malformed", "ambiguous", "sequence_breaks", "reported_lost",
                                 "invalid_wait_records", "invalid_build_records", "invalid_feed_records",
                                 "invalid_view_records"))
            or out.get("wake_drains", {}).get("reported_lost")):
        yield "Some records are missing, invalid or from separate runs. Inspect the JSON for details."
    names = dict(before_request="before request", request_to_gpu_end="from request to GPU end",
                 after_gpu_end="after GPU end", after_request_unknown="after request with incomplete GPU timing")
    for event in out["largest"]:
        times = ", ".join(f"{ms(v)} {names[k]}" for k, v in event["display_interval"].items())
        suffix = " (partial or dropped observations)" if event["flags"] or event["lost"] else ""
        yield f'  Gap {ms(event["gap"])}{suffix} · {times}'
        queue = event.get("queue", {})
        if "lag_change" in queue:
            yield (f'    GPU end to display {queue["lag"] / 1000:.3f} ms, '
                   f'{queue["lag_change"] / 1000:+.3f} ms vs the previous display '
                   f'({queue["previous_lag"] / 1000:.3f} ms).')
        if "submission" in event:
            f = event["submission"]
            yield (f'    Between GPU ends, {f["buffers"]} command buffers ({f["empty"]} zero-length) '
                   f'covered {ms(event["queue"]["busy"])}. Uncovered time included {ms(f["outside_commit"])} before commit, '
                   f'{ms(f["inside"] + f["tail"])} inside commit and {ms(f["after_return"])} after return.')
            yield "    Other GPU work can overlap. A gap here does not imply an idle GPU."
        if "builds" in event:
            data = event["builds"]
            prefix = ("Build scopes were open for at most " if data["coverage_upper_bound"]
                      else "Build scopes were open for ")
            yield (f'    {prefix}{ms(data["covered"])} of {ms(event["calls"])} between requests. '
                   f'At least {ms(data["before_request_without_build_min"])} of the visible '
                   'wait before the request fell outside those scopes.')
            if data["coverage_upper_bound"]:
                yield "    A scope was still open. The interval may include a delayed observer."
    for idx, v in sorted(out.get("texture_views", {}).items()):
        lo, hi = VIEW_BINS[int(idx)]
        bounds = f"{lo}–{hi}" if hi else f"{lo}+"
        yield (f'  {v["textures"]} released textures with {bounds} keys each. '
               f'{v["made"]} of {v["keys"]} registered views materialized, '
               f'{v["unused"]} unused on textures with at least one created view.')
    if out.get("submissions") or out.get("wakeups") or out.get("queue_retention"):
        yield "Independent wait samples may overlap and cannot be attributed to a specific display gap."
    for name, totals in out.get("queue_retention", {}).items():
        yield (f'  {name} queue teardown reported {totals["written"]} of {totals["admitted"]} admitted rows, '
               f'{totals["lost"]} omitted and {totals["allocation_failed"]} storage allocation failures.')
        if totals["written"] != totals["observed"]:
            yield f'  Count mismatch for {name} queues. The reader received {totals["observed"]} valid rows.'
    for group in ("submissions", "wakeups"):
        for name, item in sorted(out.get(group, {}).items()):
            work = item.get("longest")
            if not work:
                yield f'  {name.replace("_", " ")} had no successful samples.'
                continue
            parts = [(v, k) for k, v in work.items() if k not in ("total", "full")]
            text = f'  Longest {name.replace("_", " ")} took {ms(work["total"])}'
            if parts:
                duration, stage = max(parts)
                text += f' including {ms(duration)} in {stage.replace("_", " ")}'
            yield text + "."
            if item.get("max_full_slot") and item["max_full_slot"] > work.get("slot", 0):
                yield (f'    Longest wait for a full {name.replace("_", " ")} slot took '
                       f'{ms(item["max_full_slot"])} in a separate submission.')


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", nargs="?", default="-", help="Read a local file or stdin (-)")
    parser.add_argument("--limit", type=int, choices=range(1, 21), default=5)
    parser.add_argument("--explain", action="store_true", help="Print a brief timing breakdown")
    parser.add_argument("--lag-change", action="store_true",
                        help="Compare GPU end to display with the previous display for clean intervals")
    args = parser.parse_args()
    try:
        if args.path == "-":
            result = summarize(sys.stdin.buffer, args.limit, lag_change=args.lag_change)
        else:
            with open(args.path, "rb") as source:
                result = summarize(source, args.limit, lag_change=args.lag_change)
    except OSError:
        parser.error("Cannot read the input")
    if args.explain:
        print(*explain(result), sep="\n")
    else:
        print(json.dumps(result, indent=2))
