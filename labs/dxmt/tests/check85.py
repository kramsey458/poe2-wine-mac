#!/usr/bin/env python3
"""Check what patch 85 does to a layer, without a window. It runs the driver's own functions."""
import argparse
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import check85_window as window  # noqa: E402
import driver85  # noqa: E402

STATES = ("srgb", "pq", "back", "bt2020", "linear", "scrgb", "invalid", "ten", "half", "rgba")
HDR = ("pq", "scrgb", "invalid")  # A color space that nobody knows changes nothing, so the last one stays.
STEADY = ("srgb", "back", "bt2020", "ten", "rgba")


def run(program, value):
    env = {k: v for k, v in os.environ.items() if not k.startswith("DXMT_")}
    if value is not None:
        env["DXMT_LAB_STEADY_HEADROOM"] = value
    got = subprocess.run([program], env=env, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=30)
    lines = {s.split()[0]: dict(x.split("=") for x in s.split()[1:]) for s in got.stdout.splitlines()}
    return lines, [s for s in got.stderr.splitlines() if s.startswith("LABHEADROOM")]


def errors(off, on, said):
    """What is wrong with a run that has the option on, compared with one without it."""
    out = []
    want = dict(headroom="1.2", range="constrainedHigh", tone="never")
    rest = dict(headroom="0.0", range="standard", tone="automatic")
    if tuple(on) != (*STATES, "pixels"):
        return ["incomplete run"]
    for name in STATES:
        for key, value in {**off[name], **(want if name in STEADY else rest)}.items():
            if on[name][key] != value:
                out.append(f"{name}: {key} is {on[name][key]}, not {value}")
        if on[name]["hdr"] != ("1" if name in HDR else "0"):
            out.append(f"{name}: the driver's HDR flag is {on[name]['hdr']}")
    if on["pixels"] != dict(drew="1", equal="1"):
        out.append("pixels differ")
    if said != ["LABHEADROOM 1.2", "LABHEADROOM left to macOS, not plain SDR"] * 3 + ["LABHEADROOM 1.2"]:
        out.append(f"log: {said}")
    return out


def invented(steady, leak=False, direct=True):
    """What the window program would print, and the changes that the system's log would show."""
    rnd, zero, wall = random.Random(1), 1000, 1700000000
    changes = () if steady else window.CHANGES
    out = [f"E FULL {zero} {wall}", f"E END {zero + window.SECONDS} {wall + window.SECONDS}"]
    for i in range(int(window.SECONDS / .0105)):
        t = i * .0105
        late = not direct or any(a <= t < a + window.RAMP for a in changes) and rnd.random() < .8
        out.append(f"F {zero + t - .012} {zero + t} {zero + t + (.0149 if late else .0013)}")
    for i in range(20 * window.SECONDS):
        t = i / 20
        level = 1.2 if steady or t < window.CHANGES[0] or window.CHANGES[1] < t < window.CHANGES[2] else 1
        out.append(f"H {zero + t} {level} {level if leak else 1}")
        out.append(f"W {zero + t} {.9 + level} 20")
    return window.judge(window.read("\n".join([*out, "DONE"])), [t + .1 for t in changes])


def judgement():
    """The window test must tell these apart before it judges a real screen."""
    off, on = invented(False), invented(True)
    words = lambda a, b: [s.split(":")[0] for s in window.answers([(False, a), (True, b)])]
    for name, a, b, want in (("works", off, on, ["YES"] * 3), ("does nothing", off, off, ["NO", "NO", "YES"]),
                             ("nothing to prevent", on, on, ["NOT PROVEN", "YES", "YES"]), ("driver sees HDR", off, invented(True, leak=True), ["YES", "YES", "NO"]),
                             ("composited", off, invented(True, direct=False), ["YES", "NO", "YES"]), ("never direct", invented(False, direct=False), on, ["YES", "NOT PROVEN", "YES"])):
        if words(a, b) != want:
            raise SystemExit(f"The window test misjudges {name!r}: {words(a, b)}")
    if abs(off["before"]["backlight"] - 2.1) > .01 or abs(off["after"]["backlight"] - 1.9) > .01:
        raise SystemExit("The power is read from the wrong seconds.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Patched renderer src directory from the source build")
    parser.add_argument("--arch", choices=("x86_64", "arm64"), default="x86_64")
    args = parser.parse_args()
    judgement()
    with tempfile.TemporaryDirectory(prefix="headroom-check-") as name:
        jobs = {}
        for variant in ("driver", "mapped", "automatic", "missing", "always", "float"):  # All but the first must fail.
            folder = Path(name) / variant
            folder.mkdir()
            jobs[variant] = folder / "program", subprocess.Popen(driver85.compile_line(args.source, folder, "check85.m", variant, args.arch))
        if any(job.wait(120) for _, job in jobs.values()):
            raise SystemExit("It does not compile.")
        program = jobs["driver"][0]
        off, said = run(program, None)
        if said or off["pixels"] != dict(drew="1", equal="1") or any(off[n]["headroom"] != "0.0" or off[n]["range"] != "standard" or off[n]["tone"] != "automatic" for n in STATES):
            raise SystemExit("The option does something although it is off.")
        for value in ("0", "", "on"):
            if run(program, value) != (off, []):
                raise SystemExit(f"Something changes at DXMT_LAB_STEADY_HEADROOM={value!r}.")
        for variant, (program, _) in jobs.items():
            found = errors(off, *run(program, "1"))
            if (variant == "driver") == bool(found):
                raise SystemExit(f"{variant}: " + ("; ".join(found) or "not noticed"))
            print(f"{variant:10}" + ("passes" if not found else f"noticed: {found[-1] if variant == 'mapped' else found[0]}"))
    print(f"PASS {args.arch}: {len(STATES)} states, off by default, HDR stays off for the driver, equal pixels")


if __name__ == "__main__":
    main()
