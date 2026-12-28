#!/usr/bin/env python3
"""Show what the shaders of the most expensive passes consist of, and how their results are blended and tested.

It joins two files of one launch: the pass recording and the shader counts of
patch 69 next to it. Both hold numbers only. A count says what DXMT hands to
Apple's compiler, once for each place in the code. It is not a cost: a loop
counts once however often it runs, and both sides of a branch count.
Patch 71 adds the fixed state of each pipeline and of each draw.
"""
import argparse
from collections import Counter, defaultdict, namedtuple
from pathlib import Path
import re
import statistics
import sys

if __name__ == "__main__":
    sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import passes  # noqa: E402

LINE = re.compile(r"([0-9a-f]{8}) (fragment|vertex|kernel|object|mesh)((?: [a-z0-9_:]{1,48}=\d{1,7}){4,80})")
PIPELINE = re.compile(r"([0-9a-f]{8}) pipeline ([0-9a-f]{8}) samples=(\d+) coverage=([01]) depth=(\d+) early=([01])"
                      r"((?: target[0-7]=\d+(?::\d+){8}){0,8})")
Pipeline = namedtuple("Pipeline", "shader samples coverage depth early targets")
Target = namedtuple("Target", "format mask blends op source target alpha_op alpha_source alpha_target")
# The numbers of Metal.
FACTORS = ("0", "1", "src", "1-src", "srcA", "1-srcA", "dst", "1-dst", "dstA", "1-dstA", "satA", "const", "1-const", "constA", "1-constA",
           "src1", "1-src1", "src1A", "1-src1A")
OPERATIONS = ("", "sub ", "revsub ", "min ", "max ")
TESTS = ("never", "<", "=", "<=", ">", "!=", ">=", "always")
NO_ALPHA = {25, 30, 55, 60, 65, 92, 93, 105}  # Formats whose alpha blending changes nothing.
# Heading, field of a line. The rest of a line is texture access by shape and kind.
COLUMNS = (("math", "math"), ("half", "half"), ("div", "divide"), ("spec", "special"), ("mad", "mad"), ("strict", "strict"),
           ("int", "integer"), ("cmp", "compare"), ("const", "constant"), ("buf", "device"), ("handle", "handle"),
           ("branch", "branches"), ("loops", "loops"), ("in.math", "loop_math"), ("in.tex", "loop_texture"), ("inputs", "used"))


def counts(path, bare=False):
    """{shader: (stage, {field: count})}, {pipeline: Pipeline} and the number of other lines.

    They come from every file of the launch. An id names the same shader in all of them."""
    first, out, made, bad = Path(path), {}, {}, 0
    for p in [first] + [first.with_name(f"{first.name}.{i}") for i in range(1, 10)]:
        if p != first and not p.is_file():
            continue
        for line in p.read_text("ascii", "replace").splitlines():
            m = LINE.fullmatch(line)
            if m:
                out[int(m[1], 16)] = m[2], {k: int(v) for k, _, v in (x.partition("=") for x in m[3].split())}
            elif m := PIPELINE.fullmatch(line):
                targets = tuple(Target(*map(int, x.partition("=")[2].split(":"))) for x in m[7].split())
                made[int(m[1], 16)] = Pipeline(int(m[2], 16), *map(int, m.group(3, 4, 5, 6)), targets)
            else:
                bad += 1
    if not out and not bare:
        raise ValueError(f"{first.name} has no shader counts.")
    return out, made, bad


def changes(t):
    """Whether blending changes what a target receives. One times the new color plus zero times the old one does not."""
    alpha = t.format not in NO_ALPHA
    return bool(t.mask and t.blends and ((t.op, t.source, t.target) != (0, 1, 0) or
                                         alpha and (t.alpha_op, t.alpha_source, t.alpha_target) != (0, 1, 0)))


def blending(pipeline):
    """One word for each target, equal neighbors together."""
    def word(t):
        if not t.mask:
            return "unwritten"
        rgb, a = ((OPERATIONS[op] if op < 5 else "? ") + ",".join(FACTORS[f] if f < len(FACTORS) else "?" for f in fs)
                  for op, *fs in ((t.op, t.source, t.target), (t.alpha_op, t.alpha_source, t.alpha_target)))
        text = rgb + ("" if a == rgb or t.format in NO_ALPHA else "|" + a) if t.blends else "opaque"
        return text + (f" mask {t.mask}" if t.mask != 15 else "")
    out = []
    for t in map(word, pipeline.targets):
        if out and out[-1][1] == t:
            out[-1][0] += 1
        else:
            out.append([1, t])
    return " + ".join(f"{n}x {t}" if n > 1 else t for n, t in out) or "no color"


def testing(state, pipeline):
    """The depth test of a draw, from the high bits of its entry in the recording."""
    return ("no depth" if not pipeline.depth else TESTS[state >> 10 & 7] + (" writes" if state >> 13 & 1 else "")) + (
        " stencil" if state >> 14 & 1 else "")


def may_test_early(state, pipeline, fields):
    """Whether a discard is all that the depth test waits for, and only color depends on it. Patch 72 also asks that nothing blends."""
    return bool(fields.get("discard")) and not any(fields.get(k) for k in ("writes_depth", "coverage", "writes", "atomic")) and (
        pipeline.samples == 1 and not pipeline.coverage and not state >> 13)


def beside(path):
    """The counts of the launch that wrote a recording."""
    return Path(path).with_name("Shaders-" + passes.launch_name(Path(path).name).removeprefix("Passes-").removesuffix(".bin") + ".txt")


def consist(frames, known, made=()):
    """Pass groups by GPU time a frame, each with its shaders, its fixed states and their weight."""
    names = passes.Signatures([f.rows() for f in frames])
    groups = defaultdict(lambda: dict(ms=0.0, passes=0, draws=0, weight=Counter(), states=Counter(), pixels=True))
    for f in frames:
        rows, covered = f.rows(), getattr(f, "covered", lambda: None)()
        keys = [names.key(r) for r in rows]
        for r, key, ns in zip(rows, keys, passes.shares(rows)):
            g = groups[key]
            g["ms"] += ns / 1e6
            g["passes"] += 1
            g["draws"] += r.draws
        for i, (row, state, shader, pipeline, draws, *_) in enumerate(f.psos()):
            g = groups[keys[row]]
            g["pixels"] &= covered is not None and not rows[row].kind
            g["weight"][shader, "draws"] += draws
            g["weight"][shader, "pixels"] += covered[i] if covered else 0
            if pipeline in made and draws:
                fields, p = known.get(shader, ("", {}))[1], made[pipeline]
                early, blends = bool(p.early), any(map(changes, p.targets))
                notes = [text for on, text in ((fields.get("discard"), "discards"), (fields.get("writes_depth"), "writes depth"),
                                               (fields.get("writes"), "writes memory"), (p.coverage or fields.get("coverage"), "coverage"),
                                               (state >> 15, "counted"), (early, "tested early")) if on]
                key = blending(p), testing(state, p), " ".join(notes), blends, early, may_test_early(state, p, fields)
                g["states"][key, "draws"] += draws
                g["states"][key, "pixels"] += covered[i] if covered else 0
    out = []
    for key, g in groups.items():
        by = "pixels" if g["pixels"] and any(v for (_, k), v in g["weight"].items() if k == "pixels") else "draws"
        weight = Counter({s: v for (s, k), v in g["weight"].items() if k == by and v})
        total = sum(weight.values())
        found = {s: v for s, v in weight.items() if s in known}
        states = {k: v for (k, how), v in g["states"].items() if how == by and v}
        fields = {k for s in found for k in known[s][1]}
        mean = {k: sum(v * known[s][1].get(k, 0) for s, v in found.items()) / sum(found.values()) for k in fields} if found else {}
        out.append(dict(name=passes.label(key), by=by, **{k: g[k] / len(frames) for k in ("ms", "passes", "draws")}, mean=mean,
                        known=sum(found.values()) / total if total else 0.0,
                        states=sorted(((v / total, g["states"][k, "draws"] / len(frames), *k) for k, v in states.items()), reverse=True),
                        shaders=[(s, v / total, known.get(s)) for s, v in weight.most_common()]))
    return sorted(out, key=lambda g: -g["ms"])


def textures(fields):
    return ", ".join(f"{k} {v:.3g}" for k, v in sorted(fields.items(), key=lambda x: -x[1]) if ":" in k and v >= .005)


def fixed(states, each, say):
    """How the draws of a pass are blended and tested, and what early tests could reach."""
    if not states:
        return
    say(f"  {'share':>5} {'draws':>6}  {'blending':38} {'depth':16} shader")
    for share, draws, blend, depth, notes, *_ in states[:each]:
        say(f"  {share:5.0%} {draws:6.1f}  {blend:38} {depth:16} {notes}".rstrip())
    if len(states) > each:
        say(f"  {sum(s[0] for s in states[each:]):5.0%} {sum(s[1] for s in states[each:]):6.1f}  {len(states) - each} more kinds")
    part = lambda pick: sum(s[0] for s in states if pick(*s[-3:]))
    say(f"  A discard delays the depth test for {part(lambda b, early, may: may and not early):.0%}, and for "
        f"{part(lambda b, early, may: may and not early and not b):.0%} without blending. Tested early: {part(lambda b, early, may: early):.0%}.")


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
        fixed(g["states"], each, say)


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("capture", type=Path, help="Passes-….bin of a launch with the option shader-counts")
    p.add_argument("--counts", type=Path, help="the counts, if they do not lie next to the recording")
    p.add_argument("--range", help="seconds a:b after the first present, or local time HH:MM:SS-HH:MM:SS")
    p.add_argument("--passes", type=int, default=12)
    p.add_argument("--top", type=int, default=8, help="shaders and fixed states for each pass")
    a = p.parse_args()
    try:
        known, made, bad = counts(a.counts or beside(a.capture))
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
        show(consist(used, known, made), a.passes, a.top, print)
    except (OSError, ValueError) as e:
        sys.exit(f"shaders.py: {e}")


if __name__ == "__main__":
    main()
