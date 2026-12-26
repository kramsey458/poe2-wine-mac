# Offline D3D12 probes

Run from the repository root on Apple silicon macOS with Rosetta, Python 3.9+
and the x86_64 LLVM-MinGW Clang wrappers on `PATH`. Use trusted local builds
from `engine/build.py` and `labs/dxmt/build.py`. Choose a **new directory**
under an existing parent outside both builds for every run.

```sh
export PATH="$PWD/wine-build/llvm/bin:$PATH"
python3 -I labs/dxmt/run.py --engine wine-build/engine --build dxmt-out \
  --scratch lab-01 --case draw --case passes --case clears
python3 -I labs/dxmt/run.py --engine wine-build/engine --build dxmt-out \
  --scratch lab-02
python3 -I labs/dxmt/run.py --engine wine-build/engine --build dxmt-out \
  --scratch lab-03 --dxc dxc_2026_11_26.zip
```

Omit `--case` for draw, passes, clears, device4, cast4, list4, list4-entry, allocator
and compute. A local, hash-checked DXC 1.10.2611 ZIP adds dxil. To run just
that case, use `--case dxil --dxc dxc_2026_11_26.zip`.

The passes probe expects 1, 8, 1 and 1 render encoders for the four workloads.
The clears probe checks 81,528 pixels plus guard regions across 14 executions.
It covers scissor changes, descriptor replacement, array slices, a copy between
passes, multiple color targets, reversed depth and a depth-only prepass.

**DXMT v0.81 can crash on the switch shader.** The runner blocks switch on
that bridge. For a trusted source build containing the fix, set `BRIDGE_SHA256`
to the independently recorded SHA-256 of the new `winemetal.so` and use
the matching build directory. With this digest and `--dxc`, the default
suite also runs switch. Each of the three group sizes must retain a duplicate
predecessor in a DXIL float phi instruction.

```sh
python3 -I labs/dxmt/run.py --engine wine-build/engine --build dxmt-fixed \
  --scratch lab-04 --bridge-sha256 "$BRIDGE_SHA256" \
  --dxc dxc_2026_11_26.zip --case switch
```

The runner verifies Wine before and after cloning, stages DXMT only in the
clone and uses a private home and prefix. Wine is not a security sandbox.
Scratch retains `*.out` transcripts, build logs and, after all checks and
server shutdown succeed, `results.json`. Recompute GPU summaries with
`python3 labs/dxmt/report.py lab-02/passes.out lab-02/compute.out`.
These measurements describe synthetic offscreen workloads.
