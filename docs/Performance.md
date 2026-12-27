# PoE 2 performance on an M5 Pro

[DXMT](../labs/dxmt/) is the focus of current work. Our target is a steady **90 FPS**, or **11.11 ms per frame**, with low input delay. Averages alone can hide hitches. The most useful results separate the cost of the renderer, the image quality settings and the timing of displayed frames.

## DXMT in Clearfell

These were game sessions on development builds in a stationary early-game area with two companion overlays active. The public [Finder setup](../labs/dxmt/Desk.md) has separate launch and compatibility checks. We have no end-to-end gameplay result for that setup yet.

| Question | What stayed fixed | Result |
| --- | --- | --- |
| Does overlapping geometry with pixel work help? | 3016 × 1702 at the same checkpoint, seven complete off/on/on/off cycles | **70.11 → 72.52 displayed FPS**, about 0.47 ms saved per frame |
| Can a reduced workload clear 90? | 2432 × 1368 reconstructed to 3008 × 1692, lower screen-space shadow detail | **100.5 FPS** over 4,800 frames with the map closed and **97.1 FPS** over 2,400 frames with the map open |

The first experiment [starts independent vertex work earlier](../labs/dxmt/README.md#texture-aware-vertex-scheduling-in-0130). Each policy had 2,520 measured display intervals. It tests a specific code change. We didn’t change the resolution between its two policies.

The second uses [grid 76](../labs/dxmt/Grid.md#local-observations), a shorter queue and several renderer changes together. The game shades 34.6% fewer pixels than the final image contains. Text and distant detail can look softer. The game used Low screen-space shadows, high sun shadows, high textures, 16× filtering and no dynamic resolution. Earlier shorter samples in the same configuration reached about 101 and 99 presentations per second. **The difference between the two experiments cannot be attributed to a single optimization.**

We still saw occasional 25–32 ms gaps in the longer run. A populated endgame map with combat, movement and particles could behave very differently.

## What happened in combat

One M5 Pro development session on the built-in panel used the same graphics settings throughout, with a 2432 × 1368 backbuffer reconstructed at 3008 × 1692. The game also had NIS Ultra Quality selected. Dynamic resolution and dynamic particle culling were off. We counted frames over complete foreground timing windows.

| Period | Frames | Time | Average FPS | Mean GPU time per frame | Longest displayed gap |
| --- | ---: | ---: | ---: | ---: | ---: |
| Before the encounter | 4,091 | 40.99 s | 99.8 | 8.50 ms | 41 ms |
| Fighting | 3,006 | 46.99 s | 64.0 | 15.25 ms | 40 ms |

Every one of the 47 combat windows exceeded the 11.11 ms GPU budget for 90 FPS. We would need to remove about 4.14 ms from the average frame, and more in the busiest moments. The slowest window averaged 47.5 FPS. This was one campaign encounter on an earlier development renderer. Endgame performance and any gains from the new shader settings remain open questions.

The longest pauses were at scene changes. One gap reached 329 ms in a window where the longest recorded GPU work was 19 ms. The aggregate counters cannot tell us how the remaining time was spent. [Optional interval diagnostics](../labs/dxmt/Play.md#investigating-pauses) can help separate submission, GPU and presentation delays in a future run.


## Repeated shader compilation

When two effects use the same shader with different blend settings, DXMT can now reuse the compiled shader and still build each pipeline separately. This could shorten a hitch when loading an effect. It won't make a shader run faster once it's on the GPU. [Shader reuse](../labs/dxmt/Desk.md#shader-reuse) starts off.

We measured the time spent inside DX12 graphics pipeline creation on this M5 Pro. The [standalone test](../labs/dxmt/RUN.md#graphics-pipeline-reuse) creates all 768 pipelines from eight original DXIL shaders under Wine. Each process checks 49,152 rendered pixels in all four channels.

| Work in one process | Off | Reuse |
| --- | ---: | ---: |
| All 768 creations, including the first call and eviction | 1,373.1 ms | 847.4 ms |
| 112 new pipelines using warmed shader stages | 153.6 ms | 4.2 ms |
| 95th percentile for one of those 112 calls | 2.02 ms | 0.10 ms |
| 128 repeats with copied shader bytes | 175.3 ms | 2.4 ms |
| 256 calls cycling beyond capacity, no cache hits | 482.3 ms | 483.4 ms |

The smaller groups are part of the full run. We verified the translations first, then alternated separate processes in the order off, reuse, reuse, off, reuse, off, off, reuse. Each cell is the median of four run totals or four per-run percentiles. The full totals ranged from 1,232 to 1,446 ms off and 826 to 1,025 ms with reuse. Rendering and readback are outside the timer.

Each reuse run hit 316 vertex and 316 pixel stages out of 1,536 lookups, with 776 evictions. The verify run found zero disagreements. A separate DXBC control took 1,716 ms off and 1,095 ms with reuse overall, but the no-hit group took 568 and 616 ms respectively. This is one synthetic workload. We haven't measured a reduction in PoE 2 hitches from this change.

### Simultaneous requests in 0.22.0

With reuse enabled, earlier builds could retranslate a shader simply because another worker was reading its entry. Now readers can share it. Publication and eviction still require exclusive access. The [four-worker probe](../labs/dxmt/RUN.md#four-workers-using-the-same-shaders) used the same workload and reuse setting for both builds, with parallel translation disabled. We ran four fresh processes per block in old, new, new, old order. All 16 processes passed the 16,384-pixel check.

| Four workers, 256 warm requests per process | Exclusive readers | Shared readers |
| --- | ---: | ---: |
| Median sum of 64 wave spans | 17.48 ms | 2.15 ms |
| Median of the eight p95 call times | 467.65 µs | 46.75 µs |
| Stages retranslated across 4,096 measured requests | 267 | 0 |

The roughly tenfold change applies to the p95 cost of a warm pipeline call in this fixture. It does not predict the change in game FPS or how often the game asks for a matching shader.

### First use of new shaders

The separate **Parallel** option can translate the vertex and pixel shader for one new pipeline concurrently. We measured [56 new pipelines](../labs/dxmt/RUN.md) after eight warmup requests in each fresh process, four runs per mode in interleaved order. The medians for one creator were 40.76 ms with normal translation and 31.60 ms with pairing. With four creators the same measure rose from 13.54 to 14.65 ms. With eight creators it fell from 11.42 to 10.14 ms but the p95 call time increased slightly. The system's compiler caches may have been warm. Keep this option off if you see new stalls.


## Creating COPY allocators

An app streaming new assets can create a burst of DX12 command allocators. The original path built ten Metal compute pipelines even for COPY lists that cannot use them. [Reuse](../labs/dxmt/Desk.md#shader-reuse) skips those builds and defers unused storage. The [offline test](../labs/dxmt/RUN.md#command-allocator-reuse) measured the following on one Apple silicon Mac.

| Work in one burst | Off | Reuse |
| --- | ---: | ---: |
| Create 64 COPY allocators | 2.611 ms | 0.095 ms |
| Transfer 4 MiB across 32 lists with new allocators | 3.484 ms | 1.250 ms |
| Same transfer with an existing allocator pool | 1.211 ms | 1.120 ms |

Each cell is the median of eight process medians per mode, with launches interleaved. The creation test measured nine warm batches per process. Transfer timings include allocator creation or reset, list recording, submission, GPU completion and cleanup. Each process alternated 12 measured pairs after two warmup pairs. All 1,879,048,192 bytes matched on readback outside the timed interval.

The fresh-allocator test saved about 2.2 ms. With a pool the difference was small enough to treat as inconclusive. We have yet to measure how often the client creates new allocators during play. These results apply only to the tested operation.

## Repeated depth states

When a scene needs many new graphics pipelines, the same depth-test rules often recur. In [a 37-pipeline test](../labs/dxmt/RUN.md#depth-state-reuse), 35 pipelines could share a small table. Building the relevant Metal states went from **210 creations to 15** beyond the existing default. Median time spent creating these states fell from **126.10 to 25.25 µs** across eight processes per mode. All 40,960 pixels matched the expected result.

This covers one part of pipeline creation. Building the table can cost extra if the device uses fewer than three eligible pipelines. On x64 each pipeline keeps six additional borrowed handles (48 bytes). [Reuse](../labs/dxmt/Desk.md#shader-reuse) remains optional.

## Render pass setup

The 0.23.0 bridge checks the platform defaults on a fresh Metal pass descriptor. When an unused color attachment exactly matches those defaults, the bridge skips the calls that would write those same values. Active or nonstandard attachments still use the full setup path.

With one color texture plus depth and stencil, a CPU-only test of the descriptor setup took **2.43 µs before and 0.60 µs after** per pass in the x64 process. An arm64 control went from 0.84 to 0.24 µs. These are times for one step on the CPU. We have no gameplay FPS measurement for this change.

## Texture layout requests

In the [texture probe](../labs/dxmt/Play.md#repeated-texture-sizes-and-mip-levels), 4,096 repeated size and alignment queries took **3.97 ms with the table off and 0.89 ms with reuse**. These are medians of eight interleaved processes per mode. Two verification processes compared 8,216 hits with Metal and found no mismatches. Each of 18 processes checked 3,044,704 bytes across 63 texture subresources. Reusing layouts can help if textures of the same shape repeatedly arrive together. The cache is off by default.

## Recording changing draws

The driver used to bind buffers for Metal's object and mesh stages even on ordinary draws that could never use them. [Patch 48](../labs/dxmt/patches/48-draw-bindings.patch) keeps the latest arguments in the command list and emits those bindings only if a later draw needs them.

One offscreen M5 Pro run used four processes with 16 measured pairs per case in each process. Each image contained 1,036 draws. These times cover CPU recording and submission.

| Draw state | Eager | Deferred | Paired saving |
| --- | ---: | ---: | ---: |
| Unchanged | 75.25 µs | 72.25 µs | 2.75 µs |
| Root arguments change | 210.75 µs | 186.00 µs | 26.88 µs |
| Vertex buffers, roots and signatures change | 248.75 µs | 207.00 µs | 36.88 µs |
| Changing state with pass boundaries | 285.00 µs | 239.75 µs | 46.00 µs |

We [alternate the two paths inside one process](../labs/dxmt/RUN.md#draw-bindings) because separate runs showed large GPU timing swings even on the unchanged control. Paired savings are calculated before aggregation. In the changing-state case, the paired saving through the fence was 36.25 µs and GPU execution differed by less than 0.1 µs. We have no gameplay FPS result for this change.

The same tests caught two independent geometry errors. A non-indexed draw could fetch from vertex zero despite a nonzero starting vertex. An indirect draw could fetch 16-bit indices as 32-bit values or vice versa when the command supplied its own index view. The corrected driver passed the pixel checks on both paths.

## Building texture views

A game can describe thousands of slices and mip levels for a single texture. Binding just one used to build wrappers for the entire list. [Patch 49](../labs/dxmt/patches/49-texture-views.patch) creates only the requested ones and indexes larger descriptor sets. It also prevents concurrent recorders from growing the same list under a shared lock.

These are median CPU times for registration and initial binding in an [offscreen render target test](../labs/dxmt/RUN.md#texture-views) on an M5 Pro. Each cell has six samples across two processes. The prior build includes patch 48. The last two columns use one new binary with its synchronized eager control and its default path. Timings exclude 8,192 separate hot binds, release, readback and the GPU wait.

| Registered | Bound | Prior build | Eager control | On demand |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 1 | 4.10 µs | 3.25 µs | 2.60 µs |
| 24 | 5 | 36.60 µs | 36.10 µs | 11.65 µs |
| 24 | All | 34.75 µs | 40.70 µs | 47.80 µs |
| 512 | 5 | 659.45 µs | 669.35 µs | 28.75 µs |
| 512 | All | 678.50 µs | 703.35 µs | 695.80 µs |
| 8,192 | 5 | 21.02 ms | 19.83 ms | 0.31 ms |
| 8,192 | All | 21.01 ms | 19.16 ms | 11.29 ms |

Sparse sets saved the most. When every view was bound, setup took a little longer for 24 and 512 views. These results measure one setup operation. They do not establish a frame rate increase or show that PoE uses such large arrays. The [optional texture counts](../labs/dxmt/Play.md#interpreting-texture-counts) can check that assumption in a real session.

## Sharing typed buffer views

[Patch 50](../labs/dxmt/patches/50-buffer-views.patch) lets a reader use an existing Metal view while another thread creates a different format for the same buffer. The allocation publishes its newest view after construction. Each view points to its predecessor. Lookup can take longer with many formats, especially for an older key.

On one M5 Pro the previous serial path took **39.26 ns** per warm descriptor. A test that paused list growth between two reads showed why the old implementation was unsafe to benchmark with concurrent writers. We compared three synchronized versions.

| Implementation | One worker | Four workers |
| --- | ---: | ---: |
| Lock registration and lookup separately | 53.52 ns | 219.75 ns |
| Combine both under one lock | 34.08 ns | 79.96 ns |
| Publish stable views | 25.02 ns | 36.23 ns |

Each number is a median of 48 means from [offscreen DX12 tests](../labs/dxmt/RUN.md#typed-buffer-views) with two shader compilers, both clear settings, three layouts, two warm phases and two typed descriptor kinds. Each mean covers 64 batches of 32 calls. This measures worker time including contention. It excludes barriers, GPU work and readback. Cold construction still pays for Metal objects. With four workers the combined lock took 7.72 µs per cold descriptor and the published path took 8.49 µs. We have no evidence that the old race caused a particular game freeze.

## Updating offsets between draws

After a shader table moves within the same Metal buffer, [patch 51](../labs/dxmt/patches/51-draw-offsets.patch) can record its new location alone. The [offset probes](../labs/dxmt/RUN.md#offset-updates) held mesh deferral constant and compared lists on the same queue. Each image contains 1,036 draws. Positive paired savings mean less CPU time recording and submitting the draws.

| Direct draw pattern | Full packets | Offset updates | Paired saving |
| --- | ---: | ---: | ---: |
| Unchanged | 69.25 µs | 72.25 µs | −1.75 µs |
| Infrequent changes | 73.00 µs | 74.50 µs | −0.50 µs |
| Changing root arguments | 174.00 µs | 157.25 µs | 17.38 µs |
| Changing vertex buffers, arguments and signatures | 201.50 µs | 172.25 µs | 31.75 µs |
| Changes with pass boundaries | 232.00 µs | 205.75 µs | 26.12 µs |

Four processes each ran 16 measured pairs per direct case after warmup. Savings use pair differences, so they can differ from the difference between the two medians. All 1,040 offset images and 1,040 mesh control images matched, including indirect, geometry and mixed index widths. The direct cases showed no consistent reduction in GPU time. Do not add these numbers to the measurements of patch 48 from a different run.

## Allocating large descriptor heaps

DX12 lets a game reserve more texture and buffer slots than it immediately needs. [Patch 52](../labs/dxmt/patches/52-heap-payloads.patch) initializes one byte per slot and sets aside uninitialized storage for later clears. Only unordered access views need that extra CPU record. Tracking vertex textures still initializes the visible heap’s separate mirror.

| Visible heap, direct writes | Through patch 51 | With patch 52 |
| --- | ---: | ---: |
| Create 65,536 slots, tracking on | 528 µs | 91 µs |
| Create 1 million slots, tracking on | 12.59 ms | 1.48 ms |
| Create 1 million slots, tracking off | 11.95 ms | 0.22 ms |
| Fill 256 of 1 million slots, full sequence, tracking on | 13.36 ms | 1.67 ms |
| Fill all 1 million slots, full sequence, tracking on | 26.52 ms | 13.81 ms |

These are medians of five [offscreen runs per pattern](../labs/dxmt/RUN.md#descriptor-heaps) after one warmup on an M5 Pro. Creation rows use the sparse pattern. The full sequence includes creation, first fill, another direct fill, a copy and release. GPU checks run outside the timers. We have no count of large heaps created during PoE 2 combat, so these savings do not translate directly into FPS.

The change saves initialization work. With tracking on, a staging heap reserves 41 bytes of CPU storage per slot instead of 40 on this build. Data pages are touched on demand. A workload that fills every slot with unordered access views can still pay the full cost of writing those pages.

## Frame delivery and input

When an FPS counter looks fine during a freeze, use the [one-run timing report](../labs/dxmt/Play.md#investigating-pauses). As of 0.24.0 the renderer can time the actual calls that hand commands to Metal. Check the longest displayed interval first. Compare time between GPU completions with the change in the wait for display. A long interval with only a short GPU workload deserves investigation outside that workload.

In a [standalone DX12 scene](../labs/dxmt/README.md#motion-and-input-timing-in-0190) with bursts of CPU and GPU work, **Responsive** had 36 display intervals over 20 ms out of 528. **Smooth** had 3 out of 528. The mean age of the rendered state when shown rose from 29.2 to 32.9 ms. That tradeoff is why the [timing choice](../labs/dxmt/Desk.md#frame-timing-on-grid-76) stays optional.

This test times synthetic motion from sampling to presentation. It excludes controller hardware, network delay and panel response. For play, judge long frames and how quickly controls respond as well as FPS.

## Earlier Apple D3DMetal and CrossOver comparison

Both paths below used Apple’s renderer. The independent Wine configuration led CrossOver by **1.7% on a normal relaunch** and **11.5% in the fastest run**. Neither result establishes a DXMT advantage over CrossOver. That would require a matched comparison with the same game version, scene, output, internal resolution, shadow settings and background load.

### Same game settings, different launch paths

These are development runs from December 25, 2026. Each row combines two windows from one session. The last row repeats the fastest Wine configuration after reopening the app normally, with the optional Wine trace off.

| Setup | First window FPS | Second window FPS | Display intervals | Seconds | Combined FPS |
| --- | ---: | ---: | ---: | ---: | ---: |
| CrossOver, D3DMetal 3, borderless | 61.37 | 60.37 | 2,799 | 45.9832 | 60.87 |
| Wine, Metal 4, three drawables | 64.91 | 63.46 | 2,953 | 46.0081 | 64.18 |
| Wine, Metal 4, two drawables | 65.93 | 64.23 | 2,801 | 42.9998 | 65.14 |
| Wine, Metal 3, two drawables | 68.37 | 67.42 | 3,122 | 45.9832 | 67.89 |
| Wine, Metal 3, normal relaunch | 61.04 | 63.06 | 2,476 | 39.9998 | 61.90 |

**Conditions.** The Mac ran macOS 27 on AC power with Low Power Mode off and its built-in 120 Hz display. The same character stood still at the same Clearfell checkpoint with the same area layout, two companion overlays active and the map closed. The game used DX12 at 3016 × 1702, NIS, dynamic resolution off, high textures and shadows, 16× filtering and global illumination off.

**What changed.** The independent setup used Wine 12.0-rc3, Apple’s 4.0 beta 4 evaluation environment and a native macOS full-screen Space. The [launcher menu](Setup.md#display-and-timing) can request Metal 3 and a shorter queue of two drawable images. These options are separate from the default setup. The comparison covers the whole launch configuration. Run order, background load and temperatures varied, so the data cannot isolate one patch or predict performance on another Mac.

**How we counted.** We used Apple Metal reports for the foreground game process, dropped partial startup and ending reports, and kept complete intervals of the same size and pixel format. Combined FPS is the sum of displayed intervals divided by total seconds. The samples do not measure controller-to-screen delay or combat performance.

[Try DXMT](../README.md#set-up-the-launcher) · [Use the Apple launcher](Setup.md) · [Check moving detail offscreen](../labs/dxmt/Iteration.md#check-moving-detail-offscreen)
