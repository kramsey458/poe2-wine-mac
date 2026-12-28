#!/usr/bin/env python3
"""Show what the shaders of the most expensive passes consist of.

It joins two files of one launch: the pass recording and the shader counts of
patch 69 next to it. Both hold numbers only. A count says what DXMT hands to
Apple's compiler, once for each place in the code. It is not a cost: a loop
counts once however often it runs, and both sides of a branch count.
"""
import argparse
from collections import Counter, defaultdict
from pathlib import Path
import re
import statistics
import sys

if __name__ == "__main__":
    sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import passes  # noqa: E402

LINE = re.compile(r"([0-9a-f]{8}) (fragment|vertex|kernel|object|mesh)((?: [a-z0-9_:]{1,48}=\d{1,7}){4,80})")
# Heading, field of a line. The rest of a line is texture access by shape and kind.
COLUMNS = (("math", "math"), ("half", "half"), ("div", "divide"), ("spec", "special"), ("mad", "mad"), ("strict", "strict"),
           ("int", "integer"), ("cmp", "compare"), ("const", "constant"), ("buf", "device"), ("handle", "handle"),
           ("branch", "branches"), ("loops", "loops"), ("in.math", "loop_math"), ("in.tex", "loop_texture"), ("inputs", "used"))


def counts(path):
    """{shader: (stage, {field: count})} from every file of the launch. An id names the same shader in all of them."""
    first, out, bad = Path(path), {}, 0
    for p in [first] + [first.with_name(f"{first.name}.{i}") for i in range(1, 10)]:
        if p != first and not p.is_file():
            continue
        for line in p.read_text("ascii", "replace").splitlines():
            m = LINE.fullmatch(line)
            if m:
                out[int(m[1], 16)] = m[2], {k: int(v) for k, _, v in (x.partition("=") for x in m[3].split())}
            else:
                bad += 1
    if not out:
        raise ValueError(f"{first.name} has no shader counts.")
    return out, bad


def beside(path):
    """The counts of the launch that wrote a recording."""
    return Path(path).with_name("Shaders-" + passes.launch_name(Path(path).name).removeprefix("Passes-").removesuffix(".bin") + ".txt")


def consist(frames, known):
    """Pass groups by GPU time a frame, each with its shaders and their weight."""
    names = passes.Signatures([f.rows() for f in frames])
    groups = defaultdict(lambda: dict(ms=0.0, passes=0, draws=0, weight=Counter(), pixels=True))
    for f in frames:
        rows, covered = f.rows(), getattr(f, "covered", lambda: None)()
        keys = [names.key(r) for r in rows]
        for r, key, ns in zip(rows, keys, passes.shares(rows)):
            g = groups[key]
            g["ms"] += ns / 1e6
            g["passes"] += 1
            g["draws"] += r.draws
        for i, (row, _, shader, _, draws, *_) in enumerate(f.psos()):
            g = groups[keys[row]]
            g["pixels"] &= covered is not None and not rows[row].kind
            g["weight"][shader, "draws"] += draws
            g["weight"][shader, "pixels"] += covered[i] if covered else 0
    out = []
    for key, g in groups.items():
        by = "pixels" if g["pixels"] and any(v for (_, k), v in g["weight"].items() if k == "pixels") else "draws"
        weight = Counter({s: v for (s, k), v in g["weight"].items() if k == by and v})
        total = sum(weight.values())
        found = {s: v for s, v in weight.items() if s in known}
        fields = {k for s in found for k in known[s][1]}
        mean = {k: sum(v * known[s][1].get(k, 0) for s, v in found.items()) / sum(found.values()) for k in fields} if found else {}
        out.append(dict(name=passes.label(key), by=by, **{k: g[k] / len(frames) for k in ("ms", "passes", "draws")}, mean=mean,
                        known=sum(found.values()) / total if total else 0.0,
                        shaders=[(s, v / total, known.get(s)) for s, v in weight.most_common()]))
    return sorted(out, key=lambda g: -g["ms"])


def textures(fields):
    return ", ".join(f"{k} {v:.3g}" for k, v in sorted(fields.items(), key=lambda x: -x[1]) if ":" in k and v >= .005)


def show(groups, top, each, say):
    say("ms a frame, then the shaders by their share of the covered pixels, or of the draws if pixels were not counted.")
    say("Counts are places in the code. A loop counts once, and both sides of a branch count. in.math and in.tex lie inside loops.")
    for g in groups[:top]:
        say(f"\n{g['ms']:.3f} ms  {g['name']}  passes {g['passes']:.1f}, draws {g['draws']:.0f}, shaders {len(g['shaders'])}, "
            f"counts for {g['known']:.0%} by {g['by']}")
        if g["mean"]:
            say(f"  {'share':>5} {'shader':8} " + " ".join(f"{h:>7}" for h, _ in COLUMNS))
        row = lambda f, digits: " ".join(f"{f.get(k, 0):7.{digits}f}" for _, k in COLUMNS)
        if g["mean"] and len(g["shaders"]) > 1:
            say(f"  {'mean':>14} {row(g['mean'], 1)}  {textures(g['mean'])}")
        for shader, share, entry in g["shaders"][:each]:
            say(f"  {share:5.0%} {shader:08x} " + (row(entry[1], 0) + f"  {textures(entry[1])}" + "".join(
                f" {t}" for k, t in (("discard", "discards"), ("writes_depth", "writes depth")) if entry[1].get(k)) if entry else "no counts"))


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("capture", type=Path, help="Passes-….bin of a launch with the option shader-counts")
    p.add_argument("--counts", type=Path, help="the counts, if they do not lie next to the recording")
    p.add_argument("--range", help="seconds a:b after the first present, or local time HH:MM:SS-HH:MM:SS")
    p.add_argument("--passes", type=int, default=12)
    p.add_argument("--top", type=int, default=8, help="shaders for each pass")
    a = p.parse_args()
    try:
        known, bad = counts(a.counts or beside(a.capture))
        good, _ = passes.usable(a.capture)
        if not good:
            raise ValueError("The recording has no frames.")
        c = good[0]
        used = passes.sampled(c, passes.pick(c, a.range) if a.range else c.frames, 600)
        if not used:
            raise ValueError("No sampled frame in this range.")
        mads = sum(bool(v["mad"]) for _, v in known.values())
        print(f"{c.name}: {len(used)} sampled frames, GPU {statistics.fmean(f.head.busy for f in used) / 1e6:.2f} ms. {len(known)} shaders counted"
              + (f", {bad} lines not understood" if bad else "") + f". {mads} of them have multiply-adds that DXMT leaves unfused.")
        show(consist(used, known), a.passes, a.top, print)
    except (OSError, ValueError) as e:
        sys.exit(f"shaders.py: {e}")


if __name__ == "__main__":
    main()
