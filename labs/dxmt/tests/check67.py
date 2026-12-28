#!/usr/bin/env python3
"""Check the even presentation of patch 67 without a GPU, a window, Wine or a game.

Compiles tests/check67.c with present_even.h, for both CPU types and with the
sanitizers, and runs it. Then breaks the header on purpose, one line at a time.
The test must notice every change.
"""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
HEADER = HERE.parent / "present_even.h"
FLAGS = ["-std=gnu11", "-Wall", "-Wextra", "-Werror"]
MUTANTS = {
    "one proof is enough": ("EVEN_PROOFS = 4", "EVEN_PROOFS = 1"),
    "proofs may be far apart": ("since < EVEN_NEXT ? e->proofs + 1 : 1", "since < 1e9 ? e->proofs + 1 : 1"),
    "early pictures count": ("shown - end > EVEN_LATE && ", ""),
    "any step counts": ("&& even_on_grid(step), proof", "&& step > 0, proof"),
    "frames may be missing": ("ticket == e->last + 1 && ", ""),
    "windows are not left alone": ("__builtin_popcountll(e->direct) > 32", "true"),
    "the rule never stops": ("shown - e->proof <= EVEN_QUIET", "e->proof > 0"),
    "the rule stops at once": ("shown - e->proof <= EVEN_QUIET", "proof"),
    "a held picture can be overtaken": ("e->asked != e->known || e->due > now", "now < 0"),
    "the end of the rule never comes": ("  if (rule == '-') {\n", "  if (rule == '-') {\n    e->known = 0;\n"),
    "episodes never close": ("since > EVEN_SAME", "since > 1e12"),
    "no space between pictures": ("even_guess(e, before)) + EVEN_SPACE", "even_guess(e, before))"),
    "waiting pictures are not foreseen": ("if (!e->waits || p->ticket <= e->last) return", "if (true) return"),
    "no bound": ("  target = fmin(target, end + EVEN_MOST * EVEN_GRID);\n", ""),
    "the delay is ignored": ("(rule - '0') * 1000.", "(rule - rule) * 1000."),
    "the delay ends in a jump": ("  e->held = target > end + EVEN_FREE;\n", ""),
    "our own delay counts as proof": ("proof = grid && !ours", "proof = grid || ours"),
    "a new layer keeps the state": ("  e->open = e->near = e->held = e->waits = false;\n  e->last = e->asked = e->known = 0;\n", ""),
}


def run(name, text, folder, *extra):
    place = folder / name.replace(" ", "-")
    place.mkdir()
    (place / HEADER.name).write_text(text)
    exe = place / "check"
    subprocess.run(["/usr/bin/clang", *FLAGS, *extra, "-I", place, HERE / "check67.c", "-o", exe], check=True, timeout=120)
    env = {k: v for k, v in os.environ.items() if not k.startswith("DXMT_")}
    return subprocess.run([exe], capture_output=True, text=True, env=env, timeout=120)


def main():
    text = HEADER.read_text()
    with tempfile.TemporaryDirectory() as folder, ThreadPoolExecutor(4) as pool:
        folder = Path(folder)
        good = {name: pool.submit(run, name, text, folder, *extra) for name, extra in {
            "x86_64": ("-O2", "-arch", "x86_64"), "arm64": ("-O2", "-arch", "arm64"),
            "sanitized": ("-O1", "-g", "-fsanitize=address,undefined", "-fno-sanitize-recover=all")}.items()}
        bad = {}
        for name, (old, new) in MUTANTS.items():
            assert text.count(old) == 1, (name, text.count(old))
            bad[name] = pool.submit(run, name, text.replace(old, new), folder, "-O1", "-Wno-unused")
        for name, job in good.items():
            r = job.result()
            assert r.returncode == 0 and r.stdout.endswith("OK\n"), (name, r.stdout, r.stderr)
        print(good["arm64"].result().stdout, end="")
        missed = [name for name, job in bad.items() if job.result().returncode == 0]
        assert not missed, missed
        print(f"{len(good)} builds agree, {len(bad)} broken versions noticed")


if __name__ == "__main__":
    sys.exit(main())
