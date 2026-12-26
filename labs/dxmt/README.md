# DX12 to Metal lab

This is an independent source experiment on Apple silicon. The driver takes Direct3D 12 command lists, translates shaders to Apple IR with LLVM, and submits Metal command buffers. The lab uses a separate Wine directory. It neither changes the launcher nor requires a game, account, evaluation kit or CrossOver bottle for the offline probes.

## Reproduce the source build

Start at the repository root on macOS 26 or later with Rosetta, Xcode command line tools, Python 3.9+, Git, Meson, CMake and Ninja. Use new output directories on a local APFS volume. Keep the DXMT checkout clean. This downstream experiment is separate from upstream development.

1. Build Wine with `python3 -I engine/build.py wine-build` or reuse a verified build with its matching `target` directory. The lab needs the Wine build tools as well as the engine.
2. Obtain [llvm-project-15.0.7.src.tar.xz](https://github.com/llvm/llvm-project/releases/tag/llvmorg-15.0.7) and optionally [dxc_2026_11_26.zip](https://github.com/microsoft/DirectXShaderCompiler/releases/tag/v1.10.2611). Keep the original archives. The tools verify the expected SHA-256 digests.
3. Run the following commands. The 34 LLVM libraries target x86_64 to match the Wine process. LLVM-MinGW from the Wine build compiles the Windows DLLs.

```sh
git clone --no-checkout https://github.com/3Shain/dxmt.git dxmt-upstream
git -C dxmt-upstream checkout --detach f9bff574266e135291e00099de2268738b1f72ce
git -C dxmt-upstream submodule update --init include/native/directx
python3 -I labs/dxmt/llvm.py --archive llvm-project-15.0.7.src.tar.xz --output llvm-local
export PATH="$PWD/wine-build/llvm/bin:$PATH"
export MACOSX_DEPLOYMENT_TARGET=26.0
python3 -I labs/dxmt/build.py --upstream dxmt-upstream --llvm llvm-local/prefix \
  --wine-build wine-build/target --output dxmt-out
```

The builder verifies both Git revisions and the contents of each source file before applying patches to a fresh copy. It compiles the internal Metal helper library from upstream source at runtime. It signs the local bridge ad hoc and prints its digest. Retain that digest for [the offline suite](RUN.md). The hash identifies the exact local build. It is not a publisher signature.

## What the measurements mean

- The draw probe compares every pixel of a 3016 × 1702 target. The pass probe separates full clears, repeated bindings, disjoint strips and a single draw. The compute probes compare four channels per pixel across three threadgroup shapes.
- The switch probe checks a shader that has multiple edges from one block into a join. The compiler must retain one incoming value per edge. The runner rejects this case on the original v0.81 bridge.
- `DXMT_LAB_TIMING=1` records up to 4,096 command buffers per queue during short probes. The transcript includes encoder counts and GPU timestamps. The runner rejects missing or incomplete batches.
- `DXMT_LAB_FRAMES=1` instead reports totals per 60 presents on the presenting queue. `LABFRAME` fields are presents, buffers, render encoders, compute encoders, blit encoders, clears, GPU interval union in ns, present buffer time in ns, first start, last end and invalid samples. Clears are included in the render count for standalone clear passes. Discard invalid timing bins. Never sum times across overlapping queues.
- `DXMT_LAB_PRESENT=1` reports when Metal actually displays or drops a drawable. This is independent of command completion. The probe does not capture any images.

## Scope

The lab includes a reusable command allocator, queue ordering fixes, a subset of newer device and resource interfaces, and shader translation changes. Unsupported features such as tessellation and protected resource sessions remain unavailable. A passing synthetic result does not establish game compatibility or a gameplay frame rate.

An isolated local test reached the Clearfell checkpoint with the source renderer at 3016 × 1702 output. In this first run it trailed the installed Apple renderer. No performance claim or default switch follows from this milestone. No game binaries, shader caches, login information or personal profiles belong in this repository.
