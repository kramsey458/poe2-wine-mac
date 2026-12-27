# A shorter DXMT edit loop

Use these tools to answer three questions before opening a game. Does the edit build? Does the presentation shader still handle moving details? Can the machine run a timing sample without a second participating build starting?

Run the commands from the repository root. The tools use local files only. They never prepare a game profile, sign in, change a Wine installation or select a driver for play.

## Check the clock and log readers

On a Mac with Python 3.9+ and Xcode Command Line Tools, run this first.

```sh
python3 -IB labs/dxmt/quick.py
```

The result includes workspace tests, synthetic trace checks and the C++ pacing tests with a fake clock and undefined-behavior checks. The small native compiler cache defaults to `~/.poe2-quick`. To move it, pass `--cache` with a new leaf directory under an existing parent or an owned directory with mode 700 on a local volume.

## Rebuild one native shader test

With the [native toolchain](README.md#reproduce-the-source-build) in place, keep a private compiler cache and use a fresh output directory for each change. Run this shell function from the repository root. Replace the DXC path with the path to your native compiler.

```sh
native_shader_check() {
  local output="$1"
  shift
  python3 -IB labs/dxmt/native.py --upstream dxmt-upstream \
    --llvm llvm-arm/prefix --dxc /path/to/native/bin/dxc \
    --output "$output" --object-cache "$HOME/.dxmt-native" "$@"
}

native_shader_check metal-first
native_shader_check metal-edited --fixture loop --fixture loop-fixed
native_shader_check metal-final
```

The first and final commands check all 28 fixtures. The middle command compares a loop the compiler can expand with a fixed loop it must leave alone. Repeat `--fixture` to select more cases. Focused runs print their count and names. Only those shaders are built and run. Add `--time` for fixtures that support GPU timing.

On this Mac the cold and warm builds linked identical executables. Editing one translator source recompiled one of 26 objects and matched a clean build in two offline trials. Caching saves compile time. Both paths still verify the upstream checkout, apply the patches to a fresh copy, rebuild the selected HLSL and relink the Metal harness.

Use a new directory under an existing parent or a private directory you own with mode 700. Keep it outside the source, toolchain and output directories. Only use objects built locally by you. A writer with access to the cache could replace both an object and its digest. The cache checks the compiler, flags, SDK build, include filenames, dependency contents and object bytes. Use a new cache after changing a toolchain in place. Omit `--object-cache` for an independent clean build. A second writer to the same cache fails immediately.

`python3 -IB labs/dxmt/NativeObjectCheck.py` exercises dependency changes, identical timestamps, header shadowing, corruption, and cache ownership without Wine or a game.

## Compile only the affected files

Use the [pinned DXMT checkout, LLVM prefix and toolchain](README.md#reproduce-the-source-build). For the [optional display grid](Grid.md#build-and-check), substitute `grid-wine` for `wine-build` in both paths. Keep the SDK, dependencies and environment stable while reusing a workspace.

```sh
export PATH="$PWD/wine-build/llvm/bin:$PATH"
export MACOSX_DEPLOYMENT_TARGET=26.0
RUN="$(mktemp -d "$HOME/dxmt-run.XXXXXXXX")"
dxmt_build() {
  python3 -IB labs/dxmt/iterate.py --workspace "$RUN/cache" build \
    --upstream "$PWD/dxmt-upstream" --llvm "$PWD/llvm-local/prefix" \
    --wine-build "$PWD/wine-build/target" --jobs 7 "$@"
}
dxmt_build --output "$RUN/base"
python3 -IB labs/dxmt/quick.py --tree "$RUN/cache/driver/experiment"
python3 -ISB labs/dxmt/tests/DirectCheck.py "$RUN/cache/driver/experiment"
```

The last check exercises the DX12 presentation code with a fake clock and a mock Metal bridge. It covers absent, previous and matching bridge versions, including the rule that a frame can be submitted only once. Use a prepared tree from the same source revision.

For each edit, supply a fresh output path and the **complete** list of local patches for that variant, in order. Only build source and patches you trust. Each experiment starts from the pinned, patched baseline. Omitting a patch reverses its changes.

```sh
dxmt_build --patch "$HOME/presentation.patch" --output "$RUN/edited"
python3 -IB labs/dxmt/quick.py --tree "$RUN/cache/driver/experiment"
dxmt_build --output "$RUN/restored"
```

The first compile builds the companion driver too. On subsequent runs, Meson retains its build graph and Ninja handles dependencies. The workspace accepts edits to existing C, C++, Objective-C, header and Metal files in `src` or `include`. Leave the workspace untouched between runs. Start a fresh workspace for new files, build rules, changed dependencies, interrupted rebuilds or a validation failure. The checks cover the prepared source, selected toolchain files and compiler output. They do not fingerprint every SDK file.

Each successful build exports local test binaries and a `trial.json` with source and file hashes. Save the printed bridge digest for the [Wine probes](RUN.md#wine-and-metal-probes). Run the Metal check before changing the workspace again. It reads the current experiment source. A snapshot alone cannot reproduce the Metal check or authorize an installation.

## Check moving detail offscreen

With `--tree`, the tool checks that the prepared Metal source agrees with the string embedded in the driver. It renders moving lines, small sparks and interface marks through the presentation shader on the Mac GPU. It compares the output to a supersampled reference, measuring spatial error and error in the change from frame to frame. Smaller values are better.

- Two antialiased sources, 304 and 324 pixels wide, must both beat linear sampling on both metrics at 376 pixels wide.
- A point-sampled input exposes aliasing. Its error is reported separately because reconstruction can make fine, aliased detail worse.
- All three cases must repeat the first image exactly and keep each output channel inside the local color range to within one code value.

The test also runs the [Stable filter](Grid.md#stable-filter) on the same scenes and on separate moving diagonals, grass and saturated two-color strokes. In the JSON, compare `delta` and `stable_delta` for motion and `rmse` and `stable_rmse` for individual frames. `ink_p99` measures color fringing at edges. The test rejects identical outputs across the two modes, excessive motion or spatial errors, and 99th percentile stroke errors above four color codes. Rebuild the driver first if the prepared source predates patch 41.

The command exits 0 for success, 1 for a failed image check and 2 for a setup or validation error. Add `--negative` with `--tree` to replace the filter with linear sampling in memory. Expect exit 1 and `"negative":true`. The GPU time covers the entire synthetic workload, including reference renders. It cannot predict game FPS or physical input latency.

## Reserve the Mac for a measurement

```sh
python3 -IB labs/dxmt/iterate.py --workspace "$RUN/cache" measure -- \
  python3 -IB labs/dxmt/quick.py --tree "$RUN/cache/driver/experiment"
```

Replace the command after `--` with a foreground measurement. Each workspace is exclusive. Separate workspaces under the same parent may compile concurrently. A measurement takes an exclusive lock on the shared `.dxmt-lane` directory and conflicting operations fail immediately. For workspaces under different parents, pass the same `--lane` path before `build` or `measure`. Other applications, independent compiler commands and detached games do not participate.

## Optional second Mac

```sh
python3 -IB labs/dxmt/quick.py --export "$RUN/checks.zip"
```

Transfer that ZIP to the other Mac, compare its SHA-256 with the printed value and extract it in an empty directory. Run `python3 -IB quick.py` there. The fixed list includes nine source files for CPU checks. No game, profile, logs, GPU test, Wine installation or build cache travels with it. The second Mac can catch a regression while the first one runs a game. Measure frame times on the machine you play on.
