# Offline D3D12 probes

To check the [input pacing](README.md#input-pacing-in-0150) logic without running Wine, use the following commands at the repository root. This replaces the clock and wakeups, so it checks timing decisions without measuring real latency.

```sh
out="$(mktemp -d)" &&
  xcrun clang++ -std=c++17 -Wall -Wextra -Werror -fsanitize=undefined \
  labs/dxmt/tests/present_lead.cpp -o "$out/present-lead" &&
  "$out/present-lead"
```

For [fresh pacing](README.md#fresh-pacing), build `tests/fresh_pacing.cpp` the same way. It runs the driver's header against a simulated CPU, GPU and display, with the late wakeups we measured under Wine. Without arguments it plays invented loads and CPU stalls and fails if pacing costs more than its limits. With a file, it plays recorded frames, compares reserves of 0, 5 and 8 ms, and counts the gaps over 25 and 33 ms that pacing made.

`tests/check80_wine.py` repeats frame times in a real DX12 window. It needs LLVM-MinGW on the `PATH`, the output of an [iterative build](Iteration.md#compile-only-the-affected-files) and a display that is on:

```sh
python3 -IB labs/dxmt/tests/check80_wine.py setup "$RUN/fight" --engine grid-wine/engine --build "$RUN/edited"
python3 -IB labs/dxmt/iterate.py --workspace "$RUN/cache" measure -- \
  python3 -IB labs/dxmt/tests/check80_wine.py bench "$RUN/fight" --loads blocks
```

`--loads stalls --frames 1400` puts CPU frames of 12, 26 and 47 ms into an even load, far enough apart for pacing to come back. `--arms turns --frames 1960` compares the on and off blocks within one process. If macOS composes the window (`screen95` over 5 ms), read `done`, the time to the end of the GPU's work, instead of `age`.

## Graphics pipeline reuse

Use a trusted [source build](Play.md#build-and-prove-the-local-combination) to run these optional checks from the repo root. Set `BRIDGE_SHA256` to the bridge digest printed **during** that build. This differs from the final `--source-sha256` used for launching. The scratch path must be new.

```sh
export PATH="$PWD/grid-wine/llvm/bin:$PATH"
python3 -IB labs/dxmt/run.py --lab-grid --engine grid-wine/engine \
  --build grid-launch/driver --bridge-sha256 "${BRIDGE_SHA256:?use your local bridge digest}" \
  --dxc dxc_2026_11_26.zip --scratch pipeline-trial \
  --case pipelines-verify --case pipelines --case pipelines-reuse
```

Each case starts a separate process using the same executable and eight locally compiled DXIL shaders. Each creates 768 graphics pipelines and checks all four channels of 49,152 offscreen pixels against a CPU reference. The runner rotates through distinct root layouts and places different data in unused bindings so a stale offset changes the image.

- `pipelines-verify` compiles every stage, compares the outputs and catches inconsistent entries.
- `pipelines` gives the ordinary uncached path.
- `pipelines-reuse` uses cached functions and metadata on exact matches.

Read the three `.out` files under the scratch directory. `PIPELINES GROUP` reports total, median, 95th percentile and maximum creation time in microseconds, excluding rendering and readback. The **state** group makes 112 different pipelines after warming the individual shaders. **Repeat** replays 128 descriptors using independent copies of the shader bytes. **Evict** deliberately cycles past capacity. **Resident** revisits the most recent half first. Timing varies with machine activity and driver caches.

The two enabled cases must report 316 hits per stage, 776 evictions and zero mismatches. In order, the fields after `LABSTAGES` are mode, lookup attempts, vertex hits, pixel hits, reuses, verified hits, stores, evictions, bypasses, retained bytes and mismatches. The counts are per device and cumulative. Concurrent workers can finish in a different order.

### Cold graphics pipeline creation

For a separate concurrency check, use the source-build command above with a new scratch directory and replace the three cases with `--case cold --case cold-verify --case cold-reuse`. Each case also works alone. The x64 LLVM-MinGW toolchain needs `dxcapi.h`. One short-lived helper compiles 72 distinct vertex shaders and 72 distinct pixel shaders with the pinned DXC in the disposable prefix. All cases share a separately built measurement executable.

To check parallel translation on the same cold workload, select `--case paired-cold` alongside `--case cold`. The optional `paired-cold-verify` and `paired-cold-reuse` modes also work independently. A single creator must report parallel checkpoints 1, 32 and 64. Multiple creators may fall back to serial translation. The ordinary cases require no pairing markers.

Each mode starts fresh processes for 1, 4 and 8 workers and an extra 8-worker error control. Each process shares one device, creates 64 pipelines with unique shader pairs and checks every channel of a 4,096-pixel atlas. The error control first submits eight additional descriptors with blending and logic operations both enabled. The same workers continue with their valid requests. The control checks for `E_INVALIDARG` and null outputs on all eight failures. Keep this control separate from timing comparisons.

Read `COLD SAMPLE` in the `*cold*.out` files or `results.json`. `first8_us` reports the first eight successful requests separately. For the remaining 56, `span_us` sums the intervals from first call to last return in each wave. `outer_us` also includes worker wakeup. The percentiles describe individual calls. `overlap` counts waves with a common interval across all workers. Zero such waves for multiple workers makes the run inconclusive. Raw `COLD CALL` ticks are relative to wave release at the `COLD BEGIN` frequency.

Compare the same mode and worker count over several interleaved runs. These timings exclude DXC, drawing and readback. The stage keys are cold on each device. System and Metal caches may be warm. Overlapping API calls alone cannot show whether the driver compiled stages concurrently. Use the regular `pipelines` cases above for warm hits and eviction coverage.

### Four workers using the same shaders

Use the same source-build probe with `--case readers-off --case readers-reuse` and the pinned DXC. Both cases use the same executable, device per process and eight shader keys. After 256 warmup requests, four workers build 256 graphics pipelines in 64 waves. The workers share shader content and root signatures, use distinct storage and rotate the color masks. The test requires overlapping calls and checks all four channels of 16,384 pixels. With reuse enabled, all 512 measured shader stages must hit, with no retranslations or evictions.

The `READERS SAMPLE` row gives microseconds. `span_us` adds the time from the earliest start to the latest return within each wave. It excludes time between waves, GPU work and readback. `call95_us` measures the 95th percentile of the 256 calls. `wave95_us` measures the 95th percentile of the 64 spans. To isolate the reader lock, compare the same executable with reuse enabled on both builds. Disabling reuse also restores all translation work.

### Reusing a shader that reads vertex textures

Add `--case lead-cache-off --case lead-cache-verify --case lead-cache-reuse` to the same command to check scheduling. The additional cases use the DXBC dependency fixture. They release five texture pipelines before drawing with the sixth, then change bindings and replay command lists. A cache hit must restore the shader’s texture reads so a vertex can start early only when its input is ready.

Every mode must match 8,810,064 offscreen pixels, join 48 passes and start 18 texture-dependent draws early. Verify and reuse must each report five hits per stage, six stores and zero mismatches. These checks exercise correctness, not the speed of a game.

To check cache ownership and contention with synthetic handles, build this CPU test against the source tree produced above. Repeat with `-fsanitize=thread,undefined` for race detection.

```sh
out="$(mktemp -d)" &&
  xcrun clang++ -std=c++20 -O1 -pthread -fsanitize=address,undefined -fno-sanitize-recover=all \
  -Ilabs/dxmt -Igrid-launch/driver/experiment/src/airconv \
  labs/dxmt/tests/shader_cache.cpp -o "$out/shader-cache" &&
  "$out/shader-cache"
```

## Draw bindings

Use a build with [patch 48](patches/48-draw-bindings.patch) on Apple silicon and an unused scratch path. These offscreen tests do not require DXC or the game.

```sh
export PATH="$PWD/grid-wine/llvm/bin:$PATH"
python3 -IB labs/dxmt/run.py --lab-grid --engine grid-wine/engine \
  --build grid-launch/driver --bridge-sha256 "${BRIDGE_SHA256:?use your local bridge digest}" \
  --scratch draw-trial --case bindings --case bindings-indirect --case bindings-gs --case bindings-inline
```

The [probe](tests/bindings.cpp) records 1,036 draws per image. It checks every byte after the fence, including untouched pixels. The direct case varies root constants, vertex buffers, root signatures and pass boundaries. The indirect case inherits state. The geometry cases exercise direct draws, indirect draws, vertex IDs, both index widths, nonzero start offsets and a negative base. Inline index views deliberately differ from the index buffer set on the list. Even a wrong width lands inside a valid buffer.

Each process compares two command lists on one queue using identical inputs. Both lists include the geometry corrections. Only the timing of object and mesh bindings differs. Four warmup pairs exercise all geometry variants. The next 16 pairs balance the two orders for each variant.

The report gives eager, deferred and paired savings in microseconds for three durations.

- CPU recording through return from `ExecuteCommandLists`, excluding reset.
- The same work through signal and fence completion, before image validation.
- The GPU execution interval for that submission.

For each process the first two groups are medians per arm. For the third group the reader subtracts the two samples in each pair, then averages the two order-specific medians. The final report takes the median across processes. The [measured savings](../../docs/Performance.md#recording-changing-draws) belong to these fixtures.

The runner sets `DXMT_LAB_BIND_PAIR=1` in test processes. For an independent diagnostic run, set `DXMT_LAB_NO_LAZY_MESH=1` in the driver environment before launch to keep eager emission. This leaves the corrected geometry addressing intact.

### Offset updates

With [patch 51](patches/51-draw-offsets.patch) you can add `--case offsets --case offsets-indirect --case offsets-gs --case offsets-inline` to the same command. These four cases compare full bindings against offset updates. Both lists defer mesh bindings. The original four cases still use full packets on both lists so they isolate mesh deferral. A mixed or missing policy fails the run.

The default uses offsets only after a full binding in the same encoder and only if the allocator supplies the same Metal buffer. Geometry, tessellation or indirect consumers first receive the latest full bindings for the stages they need. Use `DXMT_LAB_DRAW_OFFSETS=0` on the DX12 process to return to full packets. Disabling mesh deferral also disables this optimization.

For a CPU check, run `python3 -IB labs/dxmt/tests/check51.py /path/to/patched/src`. It tests the actual packet writer with synthetic handles, including a change in the upper 32 bits, zero offsets, mesh transitions, encoder boundaries and both diagnostic controls.

## Descriptor heaps

Add `--case heaps --case heaps-tracked` to the grid command. For a comparison, use this runner on a separate build through patch 51, then on a build with [patch 52](patches/52-heap-payloads.patch). The tracked case enables vertex texture tracking and grouped buffer reads. Only one large heap is live at a time.

[The probe](tests/heaps.cpp) times allocation, first fill, overwrite with different descriptors, a third pass by the opposite method, and final release. Direct fills alternate constant buffers with null shader resource views. Copy fills read a staging table. Sparse passes visit 256 slots spread across four regions. Dense passes visit every slot. The order varies across six rounds. The report keeps the first round separately and gives the median and maximum of the remaining five for each operation and for each full sequence.

After timing, each size gets two GPU checks with the last slot of the large heap in use. A typed buffer clear and a compute dispatch write into guarded ranges. The test checks all 256 words across the two readbacks. It exercises both staging and visible placement, independently of the timed fills.

For CPU checks under AddressSanitizer and UndefinedBehaviorSanitizer, run `python3 -IB labs/dxmt/tests/check52.py /path/to/patched/src` from the repository root. It extracts the heap and clear methods and supplies synthetic Metal resources. It checks adjacent writes, copied descriptors, grouped reads, both clear methods and failures during allocation or view lookup.

## Stage store

The portable check needs a Mac and Xcode's command line tools. It has no GPU, Wine or game dependency. Pass the patched source directory from a [local build](Play.md#build-and-prove-the-local-combination) that includes patch 59.

```sh
python3 -IB labs/dxmt/tests/check59.py grid-launch/driver/experiment/src --full-disk
```

It compiles the patched bridge functions against a mock converter that writes every input it receives into its output. A key that misses an input therefore returns visibly wrong output. The cases change one input at a time, including every shader option in the source's header, and cover a second converter build, every damaged byte and truncation of an entry, links in place of files, concurrent and killed writers, the size limit, timestamps that arrive after an entry was removed or replaced, a wrong entry with a valid checksum, a marker that cannot be written, folders that cannot be used, and a handle whose shader memory was already released. On Intel code it also covers the paired conversion of patch 42. `--full-disk` fills a small temporary disk image. The check repeats under AddressSanitizer, UndefinedBehaviorSanitizer and ThreadSanitizer.

[Patch 90](README.md#entries-that-outlive-a-renderer-build) has its own check. Add `--build` with a finished Meson folder to look at a real bridge.

```sh
python3 -IB labs/dxmt/tests/check90.py grid-launch/driver/experiment/src --build grid-launch/driver/obj
```

With the same mock converter it compares five renderers: two with one converter, one with another converter, one that has the first converter but looked for other settings, and one without a name for it. Entries must pass between the first two only. The cases cover both kinds of key in one folder, every input outside the arguments, a wrong entry that one renderer writes and another finds, and the paired conversion. The name itself is tested on tiny libraries. Each change of code, flag, library or architecture must give a name that did not occur before, and each damaged or unusual library must give none. For a real build it proves that the bridge contains nothing else, lists the system functions that the converter can call, and fails if one of them could be an input that no key knows. Run it with `--build` whenever a patch adds a `getenv` to the converter. The build itself finds only whole names in capital letters.

To exercise real shaders, run any offscreen case twice with `DXMT_LAB_STAGE_STORE=reuse` and a private `DXMT_LAB_STAGE_STORE_PATH`, then once with `verify`. Use a new executable name for a fresh system cache. Otherwise an earlier run can make the first result look fast.

Two grid cases count log lines that only a conversion prints. Give `groups` an empty store folder each time. Run `paired-pipelines` with the store off, because it repeats shaders within one run and those come from the store.

## Command allocator reuse

The portable test needs Clang or another C++20 compiler with thread support. It compiles the changed code against mock handles and forces creation races, incomplete program sets, failed allocations and failed mappings. Set `SANITIZE=1` to enable address and undefined behavior checks.

```sh
sh labs/dxmt/tests/check44.sh labs/dxmt/patches/44-allocator-reuse.patch
```

Use a [local build](Play.md#build-and-prove-the-local-combination) containing patch 44 on Apple silicon for the hardware test. Run this from the repository root with an unused scratch path. This case does not need DXC or the game.

```sh
export PATH="$PWD/grid-wine/llvm/bin:$PATH"
python3 -IB labs/dxmt/run.py --lab-grid --engine grid-wine/engine \
  --build grid-launch/driver --bridge-sha256 "${BRIDGE_SHA256:?use your local bridge digest}" \
  --scratch allocator-trial --case allocators
```

The probe exercises COPY, COMPUTE and DIRECT allocators with one, four and eight workers. It checks output, bounded program construction, reset, growth, immediate writes and an over-capacity failure. Separate processes run without diagnostic logging for the [timed transfers](../../docs/Performance.md#creating-copy-allocators). Each result gives medians in microseconds for Off and Reuse. The singular `--case allocator` runs the older reset check alone.

When using [hitch diagnostics](Play.md#investigating-pauses), normal device destruction can also emit one `LABALLOCLOAD` row per active type. Values 0, 1, 2 and 3 mean DIRECT, BUNDLE, COMPUTE and COPY. `calls`, `totalNs` and `maxNs` count successful creations, cumulative time and longest call. Concurrent calls overlap. Totals cover the device lifetime and cannot identify which frame stalled. An absent row can also mean the device was never destroyed.

## Depth state reuse

After a [source build](Play.md#build-and-prove-the-local-combination) with patch 45, use the same local toolchain, DXC archive and bridge digest as for the graphics pipeline checks. Choose a new scratch directory.

```sh
export PATH="$PWD/grid-wine/llvm/bin:$PATH"
python3 -IB labs/dxmt/run.py --lab-grid --engine grid-wine/engine \
  --build grid-launch/driver --bridge-sha256 "${BRIDGE_SHA256:?use your local bridge digest}" \
  --dxc "${DXC_ZIP:?path to your pinned DXC archive}" --scratch depth-trial --case dss
```

The test runs 16 fresh processes interleaving Off and Reuse. Each draws 543 triangles across 37 pipeline states and compares 2,560 pixels with a CPU model. It covers all depth comparisons, writes, read-only views and stencil operations. The driver must count 35 eligible pipelines per process. Each uses six native depth states on the ordinary path. Reuse builds 15 states per device and shares the existing default as the sixteenth. The two stencil pipelines keep the ordinary path.

The timer covers creation of the eligible native states, including table setup in Reuse. The reported medians exclude shader translation, later state lookup and drawing. See the [results and limitations](../../docs/Performance.md#repeated-depth-states).

## Wine and Metal probes

Run from the repository root on Apple silicon macOS with Rosetta, Python 3.9+
and the x86_64 LLVM-MinGW Clang wrappers on `PATH`. Use trusted local builds
from `engine/build.py` and `labs/dxmt/build.py`. Choose a **new directory**
under an existing parent outside both builds for every run. For the [source build](README.md#reproduce-the-source-build),
set `BRIDGE_SHA256` to the 64 hexadecimal digits printed after `--bridge-sha256`
by your trusted local builder. Its value depends on the build.

```sh
: "${BRIDGE_SHA256:?Set BRIDGE_SHA256 to the local builder digest}"
export PATH="$PWD/wine-build/llvm/bin:$PATH"
python3 -I labs/dxmt/run.py --engine wine-build/engine --build dxmt-out \
  --bridge-sha256 "$BRIDGE_SHA256" --scratch lab-01 --case draw --case passes --case clears
python3 -I labs/dxmt/run.py --engine wine-build/engine --build dxmt-out \
  --bridge-sha256 "$BRIDGE_SHA256" --scratch lab-02
python3 -I labs/dxmt/run.py --engine wine-build/engine --build dxmt-out \
  --bridge-sha256 "$BRIDGE_SHA256" --scratch lab-03 --dxc dxc_2026_11_26.zip
```

Omit `--case` for draw, passes, clears, device4, cast4, list4, list4-entry, allocator
and compute. A local, hash-checked DXC 1.10.2611 ZIP adds dxil and dispatch. To run just
that case, use `--case dxil --dxc dxc_2026_11_26.zip`.

The passes probe expects 1, 8, 1 and 1 render encoders for the four workloads.
The clears probe checks 101,910 pixels plus guard regions across 20 executions.
It covers scissor changes, descriptor replacement, adjacent lists with and
without a resource transition, array slices, a copy between
passes, multiple color targets, reversed depth and a depth-only prepass.

For a source-built bridge with `--bridge-sha256`, the suite also runs `tiles`.
It repeats the same readbacks with `DXMT_LAB_TILES=1` and `DXMT_LAB_COLOR=1`.
Both replays of adjacent compatible lists and both replays of a matched
release and acquire must each use a single render encoder. A pair of copy
transitions at the start of the second list must keep two encoders. The
runner checks for exactly four joins and compares all pixels and padding
in both modes.

Use a source build and the pinned DXC archive for the grouped-read probe.
Pass the printed bridge hash from that build.

```sh
python3 -I labs/dxmt/run.py --engine wine-build/engine --build dxmt-out \
  --bridge-sha256 "$BRIDGE_SHA256" --scratch lab-groups \
  --case groups --dxc dxc_2026_11_26.zip
```

The probe uses four structured strides, four lengths, three starting offsets
and four combinations of live, short and null descriptors. It draws from a
heap populated directly, with a contiguous copy, and with a split copy.
It releases the staging heap before submission. The CPU reference checks
1,925,616 integer pixels and 475,392 padding bytes. It includes an index
whose byte offset wraps to zero if multiplied in 32 bits before validation.
`LABREAD 7 1 5` confirms that the shader compiler actually grouped seven
pairs, one triple and five four-word reads. Leave `DXMT_LAB_GROUP_LOG`
unset for normal use.

Add `--case records` for the same checks on 36, 64, 140 and 2,048-byte
strides with `DXMT_LAB_RECORDS=1`. `LABRECORD 27` confirms that 27 loads used
the check for a whole record.

With [patch 57](patches/57-near-zero-reads.patch), add `--case near
--case near-committed --case near-placed --case near-written`. They also set
`DXMT_LAB_NEAR_ZERO=1`. Each checks 3,851,232 pixels, half of them from a
second run of the same command list after its records change. `near` reads one
upload buffer. The others end every buffer with its last record and refill it
on a copy queue. `near-placed` first poisons a full heap through an
overlapping buffer and render target, and checks that nothing can be placed
past its end. `near-written` first clears each buffer and stores past its end
on a compute queue. `LABNEAR 27 2` confirms 27 loads with one check and two
whose field offset is not a constant. `LABRECORD` must not appear.

Also add `--case stray`. It stores and runs atomics up to 32 KiB past the end
of a view and just below a 4 GiB offset, from compute, pixel, vertex and
geometry shaders in shader model 5 and 6.2. Each of the 234 writer runs must
fill its own view, change nothing else in the buffer and leave the zeros
intact. The 22 reader runs load past a live view and from null views with
nonzero memory around them. The driver does not check the loads of shader model
6.2, so past the end of a live view those are not judged. In another 72 runs a
compute queue drops stores and atomics while a pixel shader reads null, empty
and live views, written in place or copied from heaps that are gone by then.
8 runs count through a null and a live writable view that came into the heap
in the same ways. The live counter must have the right value, and the null views
next to it must still read zero.
The case also writes a little too much into two mapped buffers and requires a
logged refusal of a 16 GiB buffer. Wine's HLSL compiler has no atomics on raw
buffers, so shader model 5 uses structured ones. It has no counters at all, so
only shader model 6 counts.

`--case near-store` needs patch 59. It runs the `near` program with grouped
reads, with `DXMT_LAB_RECORDS` and with `DXMT_LAB_NEAR_ZERO`, and gives all
three one folder of converted shaders. In the first round no set may find a
shader of another. In the second every shader comes from the store. In the
third each one is converted again and compared. The pixels are checked in
all nine runs. The conversion counts must match: two shaders in the first and
third rounds, and no line in the second.

On Apple GPU family 9 and newer, add an explicit `--case filters` with the
source bridge digest to exercise 16 × 16 tiling. This probe uses a 188 × 106
output and checks 597,840 pixels with guard bytes. The lab must report 18
eligible encoders and exactly four joins. Depth, array and multi-target
workloads retain the default tile size. On older hardware leave this optional
probe out. The driver keeps the default tile size there.

Add `--case filters-mid --case filters-wide --case filters-limit` to check
the larger grid. The first two cases render the same 377 × 212 image with
the old and new policies. Each checks 2,397,720 pixels. The encoder count
must go from zero to 18. The last case uses 385 × 226, which requires
104 default tiles. It checks 2,610,300 pixels and requires zero selections.

With the source-built bridge, `--case color-copy` enables `DXMT_LAB_COLOR`
and round-trips arbitrary bits through nine render-target formats. It checks
589,824 pixels without a draw, including packed HDR NaNs and every 16-bit
value at each half-float lane. A second submission reads the same typed
R8, RGBA8 and sRGB RGBA8 targets through unsigned integer shader views.
It checks all four output channels for 196,608 pixels. Both submissions
must finish and the final line must report `casts=3 cast_pixels=196608`.

### Compressed HDR targets

With [patch 56](patches/56-packed-color.patch), `--case packed-color` runs [one
binary](tests/packed-color.cpp) with `DXMT_LAB_PACKED_COLOR` off and on, each
with and without the other renderer options. All four processes must match
the CPU reference and each other. The words include every pattern of each
channel, and a third of them contain NaNs. The probe covers

- copies through committed, placed, mipmapped and ordinary textures, partial boxes and chains
- scissored draws, UAV writes, blending, clears and a multisample resolve over previously copied words
- both UAV clears with rectangles, subnormal values, infinity and NaN payloads
- replayed lists, a read recorded before the first upload, and draws split across lists with depth and stencil
- copies between a depth plane and a packed target, which DX12 forbids but the driver performs in two steps
- a copy queue that uploads after the reader was submitted, and a cast that DX12 forbids

The original layout already loses NaN payloads in pixels that a pass loads
and stores without drawing. There the reference only requires a NaN. With
the option on, the probe also checks the exact bits. The runner requires 35
packed copies on the main queue, 33 of which need the raw words.

`--case packed-setup` checks that no submission waits for the merge shader. It
renames the shader inside the private copy of `d3d12.dll`, so Metal must compile
it again, then times device creation and the first two raw copies. It also breaks
the shader on purpose. The driver must then report one error, keep the original
layout and return the same pixels.

`--case packed-bench` measures 2432 × 1368 passes in 16 alternating processes.
The pass structure is synthetic, so the result does not predict frame rate.

For the merge shader and the clear conversion alone, run `python3 -IB
labs/dxmt/tests/check56.py /path/to/patched/src` on a Mac with a Metal GPU.

On Apple GPU family 9 and newer, use `--case lead --case lead-tiles` with
the source-built bridge digest. Both cases enable `DXMT_LAB_LEAD=1`. The
second also enables render-pass sharing. A writer draws a changing pattern
and a distinct corner. Two overlapping draws read either the texture or a
freshly copied index buffer, constant buffer and structured view. Their
order alternates so a late texture read still forces a wait for the entire
group. A third target exercises two indexed draws.

Each case runs adjacent lists, separate submissions, copy transitions and
two overlapping placed input buffers, then replays the lists. The probe
compares all 8,810,064 pixels to the CPU reference, verifies row padding
and guards, and checks the replay. The runner also checks the queue
sequence and the two `LABLEAD` counts for independent and buffer-only waits.

Use the same engine and bridge with a fresh scratch directory to test
texture dependencies and partial heap aliasing on Apple GPU family 9 or newer.

```sh
python3 -I labs/dxmt/run.py --engine wine-build/engine --build dxmt-fixed \
  --scratch lab-tex --bridge-sha256 "$BRIDGE_SHA256" \
  --case lead-textures --case lead-texture-tiles --case lead-mixed --case lead-overlap
```

The texture cases change a descriptor after recording and replay the same
lists. They alternate between a texture written before the fence and one
that still depends on the previous draw. A second run exercises tile
sharing. The placed cases add a buffer after the first submission, then
release it. The runner requires the second submission to keep its early
starts on separate pages and lose them on overlapping pages. All four
cases compare the three output images with the CPU reference.

### Vertices behind a clear

```sh
python3 -I labs/dxmt/run.py --engine wine-build/engine --build dxmt-fixed \
  --scratch lab-waits --bridge-sha256 "$BRIDGE_SHA256" --case vertex-waits --case vertex-waits-off
python3 -IB labs/dxmt/tests/check76.py /path/to/patched/src
```

The first command tests [patch 76](README.md#vertices-behind-a-clear) through DX12, with the option on and off. Each of 34 modes draws frames that fill an image slowly, clear another one and then draw with vertices that read a buffer or a texture. Vertices that start too early see the values of the frame before. The inputs include the cleared image itself, another mip level or layer of it, an image on the same bytes of a heap, an older image, one that was written twice, and an empty descriptor or one that was never written. The recorded frames run twice. The runner compares all pixels and requires the exact number of clears that kept the overlap open and of vertex stages that waited for one pass.

`check76.py` takes the bookkeeping from the patched source and compares it with a plain model of memory: random textures on heaps, random passes and random vertex inputs. No vertex stage may start before the last pass that wrote one of its bytes. It needs no Wine or GPU.

`vertex-waits.exe cost FRAMES PIXEL_LOOPS VERTEX_LOOPS DRAWS [neighbor]` repeats one frame for timing. With `neighbor`, the vertices read an image next to the cleared one on its heap.

### Even starts

```sh
python3 -IB labs/dxmt/tests/check81_wine.py setup lab-even --engine wine-build/engine --build dxmt-fixed
python3 -IB labs/dxmt/tests/check81_wine.py check lab-even
python3 -IB labs/dxmt/tests/check81_wine.py window lab-even
python3 -IB labs/dxmt/tests/check81_wine.py fresh lab-even
```

These test [patch 81](README.md#even-starts) through DX12. Every frame is a chain of passes in which each one reads what the pass in front drew, so the last image depends on all of them. `check` runs 16 modes offscreen with every value of the option, with and without patch 76. It compares all pixels with a CPU reference and requires the exact number of passes that the rule held. In ten modes the marked pass differs in one point, for example in a second color, a depth image of another size or a pass in between, and the rule must not start. `window` tests the values that depend on Present in a small window without input, so the display must be on. Its recording for `abba` must also pass `abba.py --even`.

`fresh` repeats these frames together with [patch 80](README.md#fresh-pacing), in the picture and window size that it accepts. It compares the last image, requires the same number of held passes as without patch 80, and requires that patch 80 was on and kept frames waiting. `--set NAME=VALUE` adds another option to every run.

`tests/pass-beat.m` shows the stop at every 80th pass without DXMT, Wine or a window:

```sh
clang -O2 -fobjc-arc -framework Metal -framework Foundation labs/dxmt/tests/pass-beat.m -o pass-beat
./pass-beat
```

Each line is one setting: command buffers of other sizes, compute or blit passes in between, passes without a draw, larger vertex outputs, other target sizes, two queues, and vertices that may only run a fixed number of passes ahead. The last numbers are the passes at which the vertices stopped for the pixels eight passes back. On an M5 Pro with macOS 27.0 they are the multiples of 80 in every setting in which the vertices run further ahead than that, counted separately for each queue. A few other places can appear by chance. With at most eight passes ahead (`cap-8`) the stop is gone, with twelve it is still there. A pass without a draw keeps the vertices behind it from running ahead at all (`empty`), and so does a command buffer for each pass.

The dispatch probe enables concurrent compute for its own process. It checks
empty grids on all three axes and 1,584 nonempty dispatches across 16 submissions,
compares 4,353,024 results with an
integer CPU reference and checks guard bytes on every run. It requires 16
concurrent encoders and alternates global UAV barriers, resource UAV barriers
and pairs of transitions. Run it with `--case dispatch --dxc dxc_2026_11_26.zip`.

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

### Clears that nothing draws into

```sh
python3 -IB labs/dxmt/tests/check92_wine.py check lab-even
python3 -IB labs/dxmt/tests/check92_wine.py window lab-even
```

These test [patch 92](README.md#clears-that-nothing-draws-into) in the folder that `check81_wine.py setup` made, with a build that has the patch. The frames are those of patch 81, and seven modes clear another target in the middle without drawing into it. A later pass reads its color. `check` runs offscreen with every value of the option. It compares all pixels with a CPU reference and requires the exact number of clears that got the triangle and of passes that even starts held behind them. Targets on a heap, with unordered access or with several samples and clears in a color with a -0 or a negative NaN must stay as they are, and so must every clear without even starts or without compressed targets. Two runs repeat this with Metal's own validation, which ends the program at the first call that breaks a rule. `window` presents each frame in a window that is never shown. Its recording must show that the clear waits for all earlier pixels in every frame without the triangle and in none with it, and that the turns of `abba` follow the order that `shader_abba.py` expects. A last run adds many light vertices behind the clear. With the triangle, its frames must be shorter by at least half the time of those vertices.

`tests/lone-clear.m` shows the stop and what ends it, without DXMT, Wine or a window:

```sh
clang -O2 -fobjc-arc -framework Metal -framework Foundation labs/dxmt/tests/lone-clear.m -o lone-clear
./lone-clear
```

It clears a target between two passes with many vertices. The kinds of clear take turns from frame to frame. For each one, it prints how long before or after the end of all earlier pixels the clear and the next heavy pass start their vertices, and the GPU time. All images must be the same byte for byte.

### Commits near the end of a frame

```sh
xcrun clang++ -std=c++17 -Wall -Wextra -Werror -fsanitize=undefined labs/dxmt/tests/commit_window.cpp -o commit-window && ./commit-window
python3 -IB labs/dxmt/tests/check91_wine.py lab-even
```

These test [patch 91](README.md#a-moment-to-avoid). The first one runs its rule against a simulated clock, without Wine or a GPU. It checks where the rule holds a commit and where it must not, and that the clock ends every hold.

The second one uses the folder that `check81_wine.py setup` made, with a build that has patch 91. Its frames begin at uneven times, so that some reach the GPU just before the frame in front is done. It runs without the option, with `hold`, with `aim`, and with a program that signals only behind its present, where nothing may be held. It also compares off and `hold` beside patches 80 and 81, and with a copy in front of each frame's passes, sometimes a long one. Each run must give the exact last image, and the log must count every frame. With the rule of `hold`, no recorded commit may come beside the last small job in front of it. Beside patch 80, that patch must also keep over 600 frames waiting. The program then prints when the commits came. In the small window, the time between the end of the passes and the end of the frame is shorter than in the game. `--grid --spread 7000` makes it about as long, and more commits then come close to the end. **It cannot show that the pauses are gone:** no test program has made one at that moment. Only recordings of the game can.

### Steady brightness

```sh
python3 -IB labs/dxmt/tests/check85.py dxmt-fixed/experiment/src
python3 -IB labs/dxmt/tests/check85_window.py dxmt-fixed/experiment/src measure
python3 -IB labs/dxmt/tests/check85_window.py dxmt-fixed/experiment/src show
```

All three run the driver's own functions from the prepared source for [patch 85](README.md#steady-brightness), without Wine. The first needs no window. It walks one layer through ten combinations of format and color space, with the option on and off, and compares the pixels that Core Animation draws from it offscreen. Six altered versions of the patch must fail. That method does not cut colors at white, so it says nothing about colors outside the panel's, as BT.2020 has them.

`measure` fills the screen for about a minute per run, off, on, on, off. It draws a frame about every 9.5 ms and shows a banner of its own from second 21 to 26. Then it reads from the system's log when the brightness reserve changed, and from the frames how long pictures took from the end of the GPU's work to the screen. Both kinds of runs count the same seconds. Without the option, changes must begin at about 15, 21 and 41 seconds, or the run proves nothing. It also prints the power of the backlight and of the whole Mac, which macOS shows without `sudo`.

`show` is for your eyes. After 18 seconds of waiting it shows two equal pictures side by side for 10 seconds, and then for 10 more with the option in the right half. Look for a change in brightness, and for an edge in the middle.

The Mac must be unlocked. Neither takes a picture of the screen or changes a setting. Escape ends them.

## Wrong blocks in compressed targets

Both checks run offscreen on a Mac, without Wine or a game.

```sh
python3 -IB labs/dxmt/tests/check71.py /path/to/patched/src
python3 -IB labs/dxmt/tests/check72.py
```

`check71.py` takes the function that [patch 71](README.md#wrong-blocks-in-compressed-targets) adds from the patched source. It cuts 78,000 random copies and requires every pixel exactly once, and parts that cover all of their blocks alike. Then it copies into real Metal textures of six formats, from textures and from buffers, half of the time up to an edge that cuts a block. The next pass has to read what the copy wrote. The same copies in one piece show the fault.

`check72.py` compiles a small Metal program that draws into a compressed target and reads it in the next pass. It lists 19 kinds of pass. The renderer may only use kinds that never read a wrong block. On an M5 Pro with macOS 27, 10,000 reads per kind and format:

| Pass with 16 × 16 tiles | `RG11B10` | `RG16F` |
| --- | --- | --- |
| Opaque draw over a part of the target | 135 | 25 |
| Opaque draw over all 380 × 250 pixels | 353 | 198 |
| The same with 32 × 16 tiles | 30 | 42 |
| Blended, but the shader returns alpha 1 | 224 | 107 |
| Blended draws and one opaque draw | 81 to 112 | 13 to 46 |
| Blended or additive draws only, or a shader that reads the old color | 0 | 0 |
| Opaque after a clear, or without loading the old pixels | 0 | 0 |
| Any of the opaque draws with 32 × 32 tiles or `PixelFormatView` | 0 | 0 |

The rates change from run to run. All of it fits one rule: a pass is at risk if some of its tiles load their old pixels and others do not, because an opaque draw covers them. That is a conclusion from these results, not something that Apple documents. If another GPU shows no fault at all, both checks say so.

`check68_wine.py layouts` tests the same rules [through DX12](#small-tiles-for-effects). It counts the passes that get small tiles without the option, with `tested` and with `off`, and requires the same pixels every time.

## Texture setup

Add `--case textures` to a source-built grid run. This case needs no shader compiler. A first and final verification run compare every eligible hit with Metal. Sixteen interleaved runs in between time only 4,096 size requests per process. Each process also exercises the placement bounds and round-trips 3,044,704 bytes across 63 mip and array subresources on the GPU. Mip tracker counters cover host allocation capacity, not video memory. The fixture repeats a small set of shapes by design. Its timings do not measure a game frame.

For a CPU-only check on a Mac, run `python3 -IB labs/dxmt/tests/check46.py /path/to/patched/src` from the repository root. Point it at the applied source from the build. It exercises the cache and placement checks with address and undefined behavior sanitizers, including 80,000 concurrent lookups, reentry, collisions and invalid sizing results.

## Texture views

Use `--case views --case viewthreads --case companion` with a source build and a new scratch directory. These probes use no shader compiler. Avoid running the concurrent test on versions before [patch 49](patches/49-texture-views.patch). The old implementation could write the same list from multiple recorders.

- `views` registers 1, 24, 512 or 8,192 render target views. Each process submits one warmup and three rounds of seven cases. Each case binds one or five views first, rebinds them 8,192 times and optionally binds the whole array. The probe clears and reads back the sampled views. The two instrumented processes check the exact number of wrappers created. The four timed processes use eager, demand, demand, eager order with those counters off. Read the medians as microseconds spent registering and binding the initial and optional full set. The logs separately time the repeated binds and release.
- `viewthreads` uses one, four and eight recorders with separate command allocators, lists and descriptors. They resolve a shared key or distinct keys, record while a peer publishes more views, then register duplicate keys. Each run submits nine rounds and compares every layer and mip plus the recorder snapshots. The report counts how often all cold calls overlapped. Scheduling can make that count zero even with several workers.
- `python3 -IB labs/dxmt/tests/check49.py /path/to/patched/src` compiles the patched registration and lookup methods with simulated Metal objects. It holds a reader or a publisher across other calls, forces allocation failures and verifies that old references remain valid. Address and undefined behavior sanitizers are enabled.

The diagnostic control combines `DXMT_LAB_VIEWS=eager` and `DXMT_LAB_VIEW_INDEX=off`. It still synchronizes access to the old list. The default creates views on demand and uses an index starting at the 65th unique key on a texture. Small groups keep linear lookup. The index always checks the full descriptor and falls back to a scan on allocation failure.

## Typed buffer views

With [patch 50](patches/50-buffer-views.patch) applied, pass `--case typed --case typed-sm5 --case companion` to a fresh grid run with `--dxc`. Use just `--case typed-sm5` without DXC for a shorter run. Older drivers may race during the concurrent test.

Both paths run the same compute shaders. The first builds DXIL with the pinned compiler. The second uses the runtime SM5 compiler. Each runs one and four workers with and without typed clears. Workers target distinct slots. The GPU gets each completed table once the workers join. Readback includes every word in both outputs, including the ranges that must stay untouched.

The three cohorts use separate pages, a shared page and a shared page with the first format already registered. Each writes one cold staging table, repeats the staging writes, then writes the shader-visible table directly. `LABTYPED` timing rows give workers, cohort, phase, descriptor kind (raw control, typed read, typed write), sample count, calls per sample, ticks per second, sum, median, p95 and maximum ticks. A `LABTYPED check` row gives both mismatch counts for a cohort and phase. Both must be zero.

For the CPU test run `python3 -IB labs/dxmt/tests/check50.py /path/to/patched/src` on a Mac. It uses real lookup code with a synthetic allocation, holding a new format in construction while other threads reuse earlier keys. It also checks retry and allocation lifetime.

## Metal render pass setup

For a CPU measurement with real Metal texture handles on an Apple silicon Mac, run `python3 -IB labs/dxmt/tests/check47.py /path/to/patched/src` from the repository root. The default is the x86-64 process used by this Wine build. Add `--arch arm64` for the native control. The check compares both sides of the patch on fresh Metal descriptors. It binds depth and stencil, varies the color mask, and deliberately changes one native default to exercise the fallback.

Each timing measures descriptor creation, population and release. It excludes command encoding and GPU execution. The output shows the original and revised medians in nanoseconds across 12 paired runs, with each pair in alternating order. For Windows-side output checks use the source-built Wine probes above with `--case clears --case tiles --case color-copy --case lead-heaps --case lead-overlap`.

## Pass recorder

With [patch 58](patches/58-pass-capture.patch) applied, run `python3 -IB labs/dxmt/tests/check58.py /path/to/patched/src` on an Apple silicon Mac. It calls the patched Metal bridge directly with an invented scene of 125 passes and compares every recorded number with what the scene asked for. It also covers lost display callbacks, full storage, a stopped writer, a command buffer that never runs, a pass that is still open when its frame's storage is reused, four threads that encode at once and a killed process. Add `--arch arm64` for the native control, `--sanitize address` or `--sanitize thread` to run the same checks under a sanitizer, `--measure 6` for the cost of recording, or `--calls` for the cost of single recorder calls. `--measure` opens a small window that takes no input.

`python3 -IB labs/dxmt/tests/check58_wine.py` repeats the comparison through DX12 and Wine in a new private prefix. Run `setup`, then `check`, then `bench`. The analyser has its own CPU-only tests in `python3 -IB labs/dxmt/PassCheck.py`. `python3 -IB labs/dxmt/FightCheck.py` tests the reader for the slowest fight frames on invented recordings. [Record freezes and what a fight costs](Capture.md) explains how to use it.

`session.py` makes the throwaway copy for a supervised recording. `python3 -IB labs/dxmt/SessionCheck.py` tests it on invented folders with interrupted runs, missing space, a running game, a game that dies while it starts, a restarted Mac, failed clones and links that lead elsewhere. It starts no Wine and opens no window. One test compares the copy's settings with the launcher's own source. It is skipped unless `KESTREL_SOURCE` names a git checkout of the launcher with its release tags. A copied list is always compared.

With [the pixel counts of patch 68](patches/68-pass-pixels.patch) applied, `python3 -IB labs/dxmt/tests/check68.py /path/to/patched/src` first compares them with a scene whose covered pixels are known exactly. It has scissored layers, draws behind others, discarded pixels, four samples per pixel, an indirect draw, the game's own occlusion query and more pipeline changes than there is room for. Then it repeats every case of `check58.py` with the counts on. It takes the same `--arch` and `--sanitize` options and opens no window.

### What the recorder keeps

Every displayed frame gets a short record with its GPU time, encode time, display time and totals. Pass details are kept for one frame in seven and for every frame that takes 20 ms or more of GPU time, or that follows the previous one by 20 ms or more. The choice happens after the frame is finished, so it never holds one back. Averages use only the one-in-seven sample. Slow frames would bias them.

Storage is fixed and allocated at launch. A background worker writes finished frames. If it falls behind, frames are skipped and counted, and the game keeps running. A frame with details takes about 21 KB, and a recording stops adding them at 1 GiB. After a crash, the file still holds everything up to the last second or so.

Set `DXMT_LAB_PASSES` to the absolute path of a new file and `DXMT_LAB_HITCHES=all` to use the recorder outside the launchers. `DXMT_LAB_PASSES_RULE="7,20000,1024,0"` sets the sample rate, the slow frame limit in microseconds, the size limit in MiB, and an optional block length. A block length pauses the recorder in alternating groups of frames so that the reader can compare it against itself in the same scene.

### Cost and limits

Measured on an M5 Pro with an invented scene of 125 passes and 1,744 draws, through the real Metal bridge. The recorder alternated between off and on inside one process. The table shows the median change across cycles, then the lowest and highest cycle.

| Per frame | Off | Change, unpaced (6 cycles, 996 frames each) | Change, paced to the display (5 cycles, 830 frames each) |
| --- | --- | --- | --- |
| GPU time | 7.9 ms | −0.03 ms (−0.15 to +0.03) | +0.04 ms (−0.05 to +0.12) |
| Encoding | 1.2 to 1.3 ms | +0.08 ms (+0.06 to +0.10) | +0.07 ms (+0.05 to +0.12) |
| CPU time of the whole process | 4.3 ms | +0.27 ms (+0.19 to +0.38) | +0.15 ms (+0.10 to +0.50) |
| Display interval, median, p95 and p99 | equal | equal | 8.33 ms in both |

A second scene ran through DX12 and Wine with 125 passes and 1,797 draws, limited by the GPU at about 16.9 ms a frame. Four launches with recording took 0.02 ms longer per frame than four launches without. **These are fixture results. The cost inside the game has not been measured.**

- Metal reports times only at the edges of a stage on this GPU. A single draw cannot be timed, so **per draw** is an average over a pass.
- When two stages run at the same moment, the reader gives each half of that moment. Row totals therefore match the GPU time. How a shared moment is divided is an assumption.
- Counts for indirect draws exclude the vertices and instances, which exist only in GPU memory.
- The numbers describe the presenting queue. Work on other queues has its own total.
- `DXMT_LAB_PASSES_PIXELS=1` adds one number per pipeline and pass: the samples that passed the depth test and were not discarded. Pixels that were shaded and then rejected are missing, so they make the others look dearer. A pass in which the game runs its own occlusion query keeps the game's counters and reports zero. A frame with more than 8,192 pipeline changes has no counts. In an invented scene of blended sprites the counts cost less than the measurement could resolve, about 2 %. Inside the game this has not been measured.

## Effects that have faded out

Three checks cover [zero alpha](README.md#effects-that-have-faded-out). None needs the game.

```sh
python3 -IB labs/dxmt/tests/check75.py /path/to/patched/src
python3 -IB labs/dxmt/tests/check75_wine.py setup /path/to/new-folder --engine /path/to/engine --build /path/to/driver-build --dxc /path/to/dxc
python3 -IB labs/dxmt/tests/check75_wine.py check /path/to/new-folder --name first
```

`check75.py` runs the renderer's rule on 86,700 blend states and compares each accepted one with the arithmetic of DX12. `check75_wine.py` draws eleven kinds of pipeline through DX12 and Wine in a private prefix. Color, depth and stencil must stay the same, and an occlusion query must lose samples for exactly the four kinds that qualify.

The native `faded`, `faded-strict` and `faded-depth` fixtures compare 532,316,160 color words each, from full-screen layers down to specks of one to three pixels, and require the exact number of discarded samples. They also fill the targets with every pattern of the packed format and blend completely faded layers over them, as the GPU does without the option. Everything but the payload of a NaN must survive. Seven more fixtures (`faded-solid`, `-late`, `-moves`, `-skips`, `-early`, `-wave`, `-write`) require identical compiled bytes for shaders that the option must leave alone.

On one M5 Pro, 20 paired blocks per line gave these median savings for three blended layers into two packed targets:

| Shape | None faded | About a quarter | About two thirds | Nearly all |
| --- | ---: | ---: | ---: | ---: |
| Sprites | 0.004 of 2.06 ms | 0.27 ms, 13 % | 0.86 ms, 42 % | 1.24 ms, 60 % |
| Small quads | 0.001 of 0.65 ms | 0.03 ms, 5 % | 0.19 ms, 28 % | 0.37 ms, 56 % |
| Specks | 0.001 of 0.49 ms | 0.03 ms, 6 % | | 0.14 ms, 28 % |

A vote of each 2 × 2 group, as the quad exit uses it, saved less in every case and cost 2 to 4 % if nothing had faded.

## Counted pixels

Two checks cover [the counter for effect pixels](README.md#what-becomes-of-effect-pixels). Neither needs the game or shows a window.

```sh
python3 -IB labs/dxmt/tests/check83.py /path/to/patched/src
python3 -IB labs/dxmt/tests/check83_wine.py setup /path/to/new-folder --engine /path/to/engine --build /path/to/driver-build --dxc /path/to/dxc
python3 -IB labs/dxmt/tests/check83_wine.py check /path/to/new-folder --name first
```

`check83.py` calls the patched Metal bridge directly with shaders of its own. The fate of every pixel is known in advance. The scene has triangles that cover one to three pixels, slopes, hidden pixels, prepared commands, the game's own occlusion query and a frame with more pipeline changes than there is room for. It takes the same `--arch` and `--sanitize` options as `check58.py`.

`check83_wine.py` tests the converter and the renderer. It draws 210 frames through DX12 and Wine in a new private prefix and compares the counts with a CPU model of the scene. One shader computes its own depth, the other does not. Every image must stay the same with the option off, set to 0 and on, also together with patches 75, 77 and 79.

On one M5 Pro, counting added at most 0.025 ms of GPU time for a million pixels that enter a counted shader. Five converted effect shaders ran with invented data and with none, half or all of their pixels dropped. **This is a fixture result.** Inside the game it has not been measured.

## Small tiles for effects

`python3 -IB labs/dxmt/tests/check68_wine.py` tests [effect tiles](README.md#effects-in-many-layers) through DX12 and Wine in a new private prefix, without a visible window. It needs llvm-mingw in `PATH`, a clean Wine engine and a driver build.

```sh
python3 -IB labs/dxmt/tests/check68_wine.py setup /path/to/new-folder --engine /path/to/engine --build /path/to/driver-build
python3 -IB labs/dxmt/tests/check68_wine.py check /path/to/new-folder --name first
python3 -IB labs/dxmt/tests/check68_wine.py packed /path/to/new-folder --name both
python3 -IB labs/dxmt/tests/check68_wine.py layouts /path/to/new-folder --name layouts
python3 -IB labs/dxmt/tests/check68_wine.py turns /path/to/new-folder --name turns
python3 -IB labs/dxmt/tests/check68_wine.py bench /path/to/new-folder --name timing
```

`check` draws 16 kinds of pass, on both sides of every condition: with and without a depth target, too few sprites, opaque draws in between, four samples, two layers, an occlusion query, a narrow target, and raw words that come in by copy. Both colors, depth and the query must be identical, and only the expected passes may use small tiles. `packed` repeats this with [compressed targets](README.md#compressed-hdr-targets), so that both options meet on the same targets. The renderer's own counts must prove that they did, and raw words next to the sprites must keep every bit. `layouts` tests the [rules for compressed targets](README.md#wrong-blocks-in-compressed-targets). The other actions switch them off, because they test which passes the option chooses. `turns` presents a scene that gets heavier and lighter within a second to a window that is never shown. It records every frame and compares its tiles with the rule in `fight.py`. A dry run must find no difference, and switching must not make a frame later. Do not compare its whole launches with each other. This scene leaves the GPU idle for a third of the time, so the GPU lowers its clock when small tiles save work, and a pass that never changes then takes longer. The two halves of one launch share a clock. `bench` reads the GPU times from the renderer's own log, in alternating processes. On an M5 Pro, medians of 8 processes each:

| Invented pass | Default tiles | Small tiles |
| --- | --- | --- |
| 600 sprites spread over 2400 × 1350 | 7.36 ms | 6.91 ms |
| The same sprites stacked in the middle | 11.70 ms | 9.58 ms |
| 60 sprites at 600 × 338 | 0.41 ms | 0.26 ms |
| One costly layer at 600 × 338 | 0.31 ms | 0.25 ms |
| 200 tiny, cheap sprites at 2400 × 1350 | 0.05 ms | 0.07 ms |

**These are fixture results, one pass at a time.** In a game other passes can fill idle GPU cores meanwhile, so less may remain.

## Early discard

`python3 -IB labs/dxmt/tests/check77_wine.py` tests [the early discard](README.md#discard-faded-pixels-early) through DX12 and Wine in a new private prefix, without a window. It needs the same things as the check above.

```sh
python3 -IB labs/dxmt/tests/check77_wine.py setup /path/to/new-folder --engine /path/to/engine --build /path/to/driver-build --dxc /path/to/dxc
python3 -IB labs/dxmt/tests/check77_wine.py check /path/to/new-folder --name first
```

`check` draws an effect with values around its limit into a packed and a plain float target. The colors must be the same without the option, with an unknown value and with `1`, and only `1` may change a shader. Then it gives both settings one folder of converted shaders. Neither may find a shader of the other. The translator itself is tested by `native.py --fixture factor` and its variants.

## Depth first

`python3 -IB labs/dxmt/tests/check78_wine.py` tests [the depth before the effect](README.md#the-depth-before-the-effect) through DX12 and Wine in a new private prefix, without a window. It needs the same things as the check above.

```sh
python3 -IB labs/dxmt/tests/check78_wine.py setup /path/to/new-folder --engine /path/to/engine --build /path/to/driver-build --dxc /path/to/dxc
python3 -IB labs/dxmt/tests/check78_wine.py check /path/to/new-folder --name first
```

`check` draws an effect with its own depth in 31 kinds of passes: through a read-only view, a writable one, with either direction of depth, with a stencil, after a clear, after a draw that takes a wall away, across two lists, with an indirect draw, with a depth bias, after a copy into the depth buffer, with many passes and submissions in a row, while samples are counted and so on. The depth buffer holds the same depth, its next neighbors, a bit more or less, nothing and a wall. Every pixel must be the same without the option, with an unknown value, with `1`, with the shader store and beside the other options. The log must show that only the right passes read the depth buffer, and 2,000 hidden layers must take less than half the time.

## Outputs in selections

`python3 -IB labs/dxmt/tests/check79_wine.py` tests [narrow outputs](README.md#only-the-numbers-a-pixel-shader-reads) through DX12 and Wine in a new private prefix, offscreen. It needs llvm-mingw in `PATH`, a clean Wine engine, a driver build and the pinned DXC archive.

```sh
python3 -IB labs/dxmt/tests/check79_wine.py setup /path/to/new-folder --engine /path/to/engine --build /path/to/driver-build --dxc dxc_2026_11_26.zip
python3 -IB labs/dxmt/tests/check79_wine.py check /path/to/new-folder --name first
```

`check` draws triangles of every size, some of them behind the eye, into a 32-bit float target. The pixel shaders read all or a few of the numbers, by index, with slopes, and with every kind of interpolation: perspective, linear, flat, centroid, per sample and at a chosen place. They also read whole numbers and 16-bit ones. In four cases Metal would round differently if the unread numbers were simply dropped. In three of them they are harder to keep in use: one was never written, two are equal, or the selection begins with a number that was never written. One case draws depth alone first and then only the pixels with exactly that depth. Each case runs from DXBC and from DXIL. Every bit must stay the same with the option off, on, from the shader store and off again. The stored shaders must show which pipelines used it.

## Two versions in one launch

`python3 -IB labs/dxmt/tests/check82_wine.py` tests [the comparison within one launch](README.md#two-versions-of-a-shader-in-one-launch) through DX12 and Wine in a new private prefix. It has a window that is never shown. It needs llvm-mingw in `PATH`, a clean Wine engine, a driver build and a native DXC.

```sh
python3 -IB labs/dxmt/tests/check82_wine.py setup /path/to/new-folder --engine /path/to/engine --build /path/to/driver-build --dxc /path/to/dxc
python3 -IB labs/dxmt/tests/check82_wine.py check /path/to/new-folder --name first
```

`check` presents a still scene 132 times for each patch. Its passes reach the queue in several ways: recorded for the frame, recorded once and run again, recorded on another thread 13 frames ahead, two kinds of indirect draws, with a pipeline set for an earlier pass, as two lists that share one pass, as the launcher's settings allow, with other pipelines in between, and with a wall in front of a shader that has its own depth. Every frame must show the same pixels as without the setting. The recording must show one version in each frame, in the right order, with the pixel counts of a whole launch without or with the patch. Both versions must find all their shaders in a store that two such launches have filled, which shows that they are the same shaders. The part `others` covers lists of shaders, unknown values and other patches beside it. `--part` runs one part alone.

## Quads that repeat corners

`python3 -IB labs/dxmt/tests/check84_wine.py` tests [quads without indices](README.md#quads-without-indices) through DX12 and Wine in a new private prefix. It presents to a window that is never shown, so Wine needs its display driver. It also needs llvm-mingw in `PATH`, a clean Wine engine, a driver build and a native macOS build of DXC. The pinned DXC archive holds a Windows program and does not work here.

```sh
python3 -IB labs/dxmt/tests/check84_wine.py setup /path/to/new-folder --engine /path/to/engine --build /path/to/driver-build --dxc /path/to/native/dxc
python3 -IB labs/dxmt/tests/check84_wine.py check /path/to/new-folder --name first
```

`check` draws a trail into a 32-bit float target. The pixel shader writes out what it got, with the triangle number and flat values. In 18 cases the corners repeat, with other first vertices and instances, an incomplete quad or triangle at the end, few and very many corners, many instances of one quad, lines instead of areas, a list between two strips, and depth that must be equal. In 13 cases the draw must stay as it is: a first vertex beyond the signed range, one quad too many, a single triangle, five corners, a strip, an indirect draw, corners in another order, a corner that differs from its twin in one value, a shader that also uses the plain number, one with a vertex buffer, one that writes to memory, and one whose corners are only equal if fractions are multiplied exactly. The game's own indices in the right and in a wrong order show that a mistake would be seen. Each case runs with the option off, off with odd settings, on, from the shader store and in turns, without and with narrow outputs. Every bit must stay the same, and the recording must show the right kind of draw in every frame.

## Freeze causes

`python3 -IB labs/dxmt/tests/check61_wine.py` causes 29 known situations in a DX12 window, such as a pipeline on the presenting thread, a pipeline another thread needs first, a burst nobody waits for, a wait for a busy worker through the game's own event, a sleep, a full submission queue and a slow GPU frame. `check` compares each with the side and cause that `freezes.py` names. Two of them have a launch of their own: steady game work with some extra GPU work, and more threads than the recorder has room for. `bench` measures the cost against no recording and against frame intervals alone. `python3 -IB labs/dxmt/tests/check61.py /path/to/patched/src` runs the scenes of the pass recorder's test with both recorders on. Seven more threads make nested calls, and one of them stays in a single call from the first frame to the last. It also covers a stopped writer, the size limit, a killed process and the default path, and takes the same `--arch` and `--sanitize` options. The reader has its own CPU-only tests in `python3 -IB labs/dxmt/StallCheck.py`. See [Name the cause of a freeze](Capture.md#name-the-cause-of-a-freeze).

### How a cause is named

A gap is compared with the usual frames around it. Only what **grew** counts: the time of the presenting thread, the GPU and the display. Work that is there in every frame never names a gap. A cause needs at least half of the extra time. Otherwise the gap says **unexplained**, or **several** when the parts are known and none leads. **Several** can still have a side, such as outside DXMT, if at least half happened there.

Many games present from a pool of job threads, so another thread can present every frame. The reader then follows the frame on the thread that presented it and compares it with usual frames of any presenting thread. What that thread did before its first call for the frame can have been another job. The gap says so, and time the game spent computing there counts as **undecided** if another renderer call ended just then.

The threads of such a pool sleep and wake together. The presenting one then says nothing about the wait, and a list that closed after it woke did not wake it. The reader looks at the threads that prepare frames and were busy with this one, or left the renderer, within 1 ms of the wake. It follows the one that had been awake longest. This rests on timing. The game's own signals are not recorded.

A display shows a frame only at a refresh, so a steady 16.7 ms frame can take 25.0 ms on screen. Gaps with less than 12.5 ms extra are left out if the frame itself was late for less than half of it. The line **LEFT OUT** counts them, and `--lines` still lists them with `rounding=1`.

The first words say where the time went: **inside DXMT**, **outside DXMT**, **GPU**, **after the frame**, **undecided** or **unknown**. They follow from the cause, whichever thread it was on. The word before the cause says how strong the evidence is.

| Word | Meaning |
| --- | --- |
| **same_thread** | The presenting thread was inside that renderer call. The frame had to wait. |
| **via_list**, **via_pipeline** | The frame used a command list or pipeline from another thread, and the pause ended within 1 ms of it. The cause is what that thread did meanwhile. It can be the game's own code. |
| **via_pool** | The presenting thread slept with the rest of its job pool. The cause is what **thread** did meanwhile, the one that prepared the frame. |
| **via_lock** | The presenting thread waited for a lock. **holder** is what its owner was doing. |
| **gpu_wait** | GPU work ended the pause, and the GPU was busy for the time named. |
| **outside** | The presenting thread made no renderer call and nothing points at one. The game computed, waited or loaded. |
| **undecided** | The presenting thread waited, and the record cannot tell for what. **ended_with** names renderer work on another thread that ended with the pause, **busy_in** work that ended earlier in it. The game may have waited for either. **still_in** names work that went on after the pause. The game cannot have waited for its result, but both may have competed for the processor. **gpu_busy_ms** means that the GPU was busy throughout, so the game may have polled or slept until it was done. If the thread waited more than once for different reasons, the hint holds for **hint_share** of that time. **not_recorded** means that notes or threads are missing. |
| **gpu**, **display** | The present was on time. The GPU or the display took longer than before. |
| **none** | Nothing recorded covers half of the gap. |

Work on another thread without such a link is listed as an **overlap**. It ran at the same time, and nothing shows that the frame waited for it. Undecided time can still be the renderer's fault: the game's own locks and events are not recorded.

**Page-ins** are counted for the whole process from one present to the next, and shown next to the usual number. The line **hint, not a cause** appears if the frame waited for most of the gap and the wait comes to 0.08 to 0.16 ms for each extra page-in, as if one thread read page after page from disk. Quick frames can have as many page-ins, and the file does not say which thread they belong to.

Lines that start with **NOT RECORDED** say what the file cannot show: dropped notes, threads past the 512 the recorder has room for, presents without times, gaps presented by another thread than before, a reached size limit or a Mac that slept. Read them before the table.

**Late pictures** counts the gaps in which the GPU ended on time and the picture still appeared late. **Pipelines built in the background** appears when threads that do not present spent more than a second building pipelines. It lists how many each thread built, how long they took and in which step, how many used the same shaders again, and how frames compare by the number of threads that were building. It also counts how often a late frame waited until one of these pipelines was ready. Frames can be slower next to such work because the scene differs, so the comparison alone names no cause.

**Waits of 1 ms or more for the memory lock** lists every recorded wait for the lock around memory registration, also in frames without a long gap. It shows the waiting thread and its renderer call, the thread that held the lock, that thread's innermost call and the time it spent there. **residency** as innermost call means that the holder was handing new memory to macOS. **nobody ms** is time in which no recorded thread can have held the lock, so the waiting thread woke up late. The totals are a lower limit, because short waits are only listed around slow frames.

The recorder stores numbers only: times, thread numbers, sizes and shader hashes. Calls and pauses shorter than 1 ms are added up instead of listed. Details are written only around gaps of 20 ms or more. Under Rosetta the CPU time of a pause separates a computing game from a waiting one. It does not say what the game computed or waited for.

Outside the launchers, set `DXMT_LAB_STALLS` to the absolute path of a new file and `DXMT_LAB_HITCHES=all`.

### How the time of a freeze is divided

`DXMT_LAB_PAUSES=1` needs `DXMT_LAB_STALLS`. One thread of the renderer sleeps until a present is 8 ms later than usual. Until the next present it asks macOS once a millisecond for the run state, user time and kernel time of every thread that presents or records lists, and for the counters of the process. It looks at all other threads every 4 ms. After 3 seconds it looks eight times less often, and after 20 seconds it stops. At the begin and the end of the pause, a second thread asks for the list of memory regions.

In the game, one walk takes long enough that a short pause is watched by a busy extra thread for most of its length.

It never suspends a thread, and never reads registers, stacks, code or memory of the game. Sampling where a thread is would need a short stop of that thread and a look at its registers. Debuggers and cheats do the same, so this recorder does not.

macOS measures some of it for each thread: user time, kernel time, and whether the thread was running, asleep, or asleep inside the kernel. It counts faults, page-ins and decompressions only for the whole process. `pauses.py` divides those in steps of 8 ms:

- A thread gets the share that it has in the kernel time of the process.
- Each kind of work gets what one operation cost a translated process in the fixture: 0.6 µs of kernel time and 0.33 µs of user time for the first use of a page, 2 µs for a decompressed page, 10 µs for a page-in without its wait. What remains is **other kernel work**.
- New memory raises the footprint of the process. The first write to memory that the renderer had already registered with Metal does not, so the two can be told apart.
- Waiting for pages of a file goes to the sleeping threads that used the kernel in between, because each page wakes its thread.
- Rosetta tags the regions that hold its translated code. For each KiB that its tables grew, 45 µs count as translation. This is shared by the threads that ran code.
- The files are the mapped ones of which macOS holds more pages at the end than at the begin, or that got new views in between. Any program can have read the pages. **If macOS drops as many pages of a file as it reads, the gain is zero**, so look at the new views as well. For `Content.ggpk` the gain is wrong in any case: it stayed far below the size of the new views that were in memory. Views that the game removed before the end are missing, and so are macOS's own libraries.
- The time on each kind of core, its cycles and its instructions come from macOS, for each thread. XNU has no public name for that question, so a later macOS may stop answering. The lines are then missing.
- What the fastest cores would have saved is the time on the other cores, less what the same instructions take at the thread's own speed on the fastest ones. That compares different parts of the program, so take it as a rough limit.
- Game Mode is the state of the notification `com.apple.system.console_mode_changed`. Apple does not document it. It was 1 during launches of the game and 0 between them.

**A thread listed below a wait was busy at the same time. That is no proof that the frame waited for it, even if it stopped at the same moment.** The first 17 to 20 ms of every pause are not looked at, so a pause of 30 ms is mostly unseen. A shortage of free pages was never caused on purpose, so that line is an interpretation.

`python3 -IB labs/dxmt/tests/check65_wine.py` causes 12 kinds of pauses in a DX12 window under Wine, each twice in a launch, and prints a table of caused and named. `python3 -IB labs/dxmt/tests/check65.py` does the same inside the bridge alone, without a window. Its action `clean` checks that the recorder is off by default and runs the address and thread sanitizers, and `cost` measures ordinary frames and the work done during a pause. `python3 -IB labs/dxmt/PauseCheck.py` tests the reader without any of them.
