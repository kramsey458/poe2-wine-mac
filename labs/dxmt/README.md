# DXMT for PoE 2 on Apple silicon

DXMT is the project’s main renderer development path. Wine runs the Windows client. This driver turns Direct3D 12 commands into Metal command buffers and translates shaders into Apple IR with LLVM. Both layers can be built and changed locally, without CrossOver or Apple’s evaluation kit.

**First visit?** [Prepare the inputs](Inputs.md) → [build and launch in Finder](Desk.md) → [refresh or restore a driver](Desk.md#refresh-without-importing-the-game-again). There’s also a [Terminal workflow](Play.md). The top-level [Apple launcher](../../docs/Setup.md) has its own Wine build and profiles.

**Current status.** The public Finder path is experimental. An initial client trial reached character selection and then stalled on area entry. [Clearfell measurements](../../docs/Performance.md) came from separate development builds. The offline tests run without the game or an account.

## Where to start

| Goal | Guide |
| --- | --- |
| Keep normal Retina rendering or try the lower-resolution profile | [Display reconstruction and its limits](Grid.md) |
| Tune input response or smoothness on grid 76 | [Frame timing choices](Desk.md#frame-timing-on-grid-76) |
| Reduce shimmer on grid 76 | [Picture filter](Desk.md#picture-filter-on-grid-76) |
| Try reusing shaders within one run | [Shader reuse](Desk.md#shader-reuse) |
| Work on shader translation or Metal presentation | [Incremental builds and motion checks](Iteration.md) |
| Investigate delays from repeated file reads | [Overlapped reads in the Wine experiment](../../docs/ReadCompletions.md) |
| Check DX12 draws and compute through Wine | [Offline probes](RUN.md) |
| Understand exactly what changed | [Patch sources](patches/) and the notes below |

## What changes in 0.24.0

This build fixes geometry draws, handles simultaneous requests for buffer views and cuts setup work on the CPU. These changes are automatic. Resolution, filtering, queue depth and shader reuse settings stay as you left them. The [measurements](../../docs/Performance.md#recording-changing-draws) cover isolated tasks. They cannot predict a fight’s frame rate.

The optional [pause report](Play.md#investigating-pauses) now measures when the renderer actually submits work to Metal. If you see a freeze, it can help distinguish late commands from a frame that finished rendering but waited to appear.

## Texture views on demand

When a game describes hundreds of ways to draw into one texture, DX12 now builds the Metal views as it uses them. It can also register large groups of views faster. [The measurements](../../docs/Performance.md#building-texture-views) show when this helps and when it costs a little more. The [recorder tests](RUN.md#texture-views) also cover multiple CPU threads recording draws against the same texture.

## Typed buffer views

Two DX12 threads can ask to read the same buffer using different number formats. Growing the old list of views could leave another thread reading a slot that had just moved. [Patch 50](patches/50-buffer-views.patch) gives completed views stable addresses. See [CPU timings](../../docs/Performance.md#sharing-typed-buffer-views) and [data checks](RUN.md#typed-buffer-views).

## Draw submission and geometry

Current source builds defer unused Metal object and mesh bindings for ordinary DX12 draws. They also fix vertex offsets and index widths on geometry draws. The [paired tests](RUN.md#draw-bindings) check direct and indirect output against a CPU reference. See the [CPU measurements](../../docs/Performance.md#recording-changing-draws) for the cost on changing and unchanged draws.

A direct draw that stays on the same Metal buffer can now update just the offset. [Patch 51](patches/51-draw-offsets.patch) keeps the full binding on first use and after a buffer change. See [when this saves CPU time](../../docs/Performance.md#updating-offsets-between-draws).

## Loading large descriptor heaps

A descriptor heap tells shaders where to find data. [Patch 52](patches/52-heap-payloads.patch) avoids initializing a full CPU record for each empty slot. This helps programs that reserve large tables before they fill them. See the [offscreen timings and tradeoffs](../../docs/Performance.md#allocating-large-descriptor-heaps).

## Converted shaders across launches

Every DX12 shader is first converted to Apple's intermediate form, then compiled for the GPU. macOS keeps the second result on disk. DXMT used to repeat the first step in every process, for every shader, on the thread that asked for the pipeline. [Patch 59](patches/59-stage-store.patch) and the [store header](stage_store.h) can keep converted vertex, pixel, compute and geometry stages in a private folder. It’s experimental and off by default. [Turn it on](Play.md#stages-kept-between-launches) or [run the checks](RUN.md#stage-store).

This shortens pipeline creation for shaders this Mac has already converted with the same build. It does nothing for a shader seen for the first time, and it does not shorten Apple's own compile when that cache is empty. It never delays or skips a draw.

Each lookup reads and checks one file on the thread that asked for the pipeline. In a simulation with 12,000 entries of 10 KB, a lookup took 0.05 ms on average and at most 0.8 ms on one thread. With eight threads reading at once the average was 0.08 ms and the longest 5.7 ms. A file that is no longer in memory takes about 1 ms. Writing, eviction and timestamps run in the background.

A key covers the shader bytes, every compile argument, the entry name, the macOS build, the Mac model and the linker's content identifier of the bridge that contains the converter. An unknown argument is never stored. Entries are checksummed files, written in the background and renamed into place. A damaged, foreign or missing entry means an ordinary conversion. If verification ever finds a wrong entry, it removes the entry and leaves a marker that keeps the store off for that bridge build until you delete the folder. The folder is limited to 512 MiB and drops the least recently used entries first.

### Entries that outlive a renderer build

That identifier covers the whole bridge, so any change of the renderer empties the store, even one that never touches the converter. [Patch 90](patches/90-lasting-store.patch) adds a second kind of key. Set `DXMT_LAB_STAGE_STORE_KEY=converter` beside the store. It is off by default.

The build names the converter by its own code. After the converter was compiled and before the bridge is, [a small step](converter_id.py) hashes every object in the two converter libraries, every object in the LLVM libraries of the link, the store header, the two headers of the converter's interface and the bridge functions between a request and the converter. No list of files and no number has to be kept up to date. Another source, header, patch, compiler flag, compiler, LLVM or architecture that changes the code changes the name. A comment does not.

| What else can reach the output | Where it is covered |
| --- | --- |
| Shader bytes, stage, entry name and every compile argument, with the shader options and the Metal version | In each key, as before. An unknown argument is never stored |
| Environment variables that the converter or LLVM can read | The build finds their names in the objects. Names and values are in the key |
| Rounding, small numbers taken as zero, and x87 precision of the calling thread | In each key |
| macOS with its C++ library and Rosetta, and the Mac model | In every key, as before |

The step runs on every build, so a library that was exchanged without a newer date is noticed too. When the bridge is finished, `build.py` computes the name again from the files that the link used and refuses a bridge that carries another one. If the name cannot be made, for example with a shared LLVM, the build warns and goes on. That bridge does not know the setting and keeps the key of the whole build.

Entries of the two kinds can share a folder. Their keys start with different text, so neither can answer for the other. A wrong entry found under either kind also shuts the lasting one, for every build with that converter, until you delete the folder.

The [in-memory cache](Desk.md#shader-reuse) of patch 40 is separate. It keeps Metal functions for vertex and pixel stages within one run. Both can be on.

## Finding what slows a fight down

[Patch 58](patches/58-pass-capture.patch) adds an optional recorder for the GPU passes of a session. The reader matches passes between a quiet scene and a fight and shows whether the extra time comes from more passes, more pixels, more draws or a higher cost per draw. It stores numbers only and is off by default. [Record a session](Capture.md) from a throwaway copy of the installed DXMT Preview.

[Patch 61](patches/61-stall-causes.patch) adds the cause of every long gap to the same recording: a renderer call, a wait, the game itself, the GPU or the display. [Name the cause of a freeze](Capture.md#name-the-cause-of-a-freeze).

[Patch 65](patches/65-pause-owner.patch) divides the time a frame spent outside the renderer: running code, the kernel, the disk, waiting, or no free processor. It is off by default and only works while a frame is late. [See who used the time of a freeze](Capture.md#see-who-used-the-time-of-a-freeze).

[Patch 68](patches/68-pass-pixels.patch) can also count the pixels that each shader puts on screen. That separates more layers of effects from a costlier shader, which draw counts cannot do. `DXMT_LAB_PASSES_PIXELS=1` turns it on for a recording. [Read the slowest fight frames](Capture.md#find-what-makes-the-worst-fight-frames-slow).

## Effects in many layers

A fight stacks blended sprites on a small part of the screen. The GPU divides a pass into tiles, and with its default size a few tiles then hold most of the work. [Patch 68](patches/68-effect-tiles.patch) can split such passes into 16 × 16 tiles, so that more cores share it. The shaders, samples, blending order and pixels stay the same.

Set `DXMT_LAB_EFFECT_TILES=1`. `abba` takes turns between both tile sizes in halves of 12 presents, and `dry` does the same without changing a tile. [Compare them in one fight](Capture.md#compare-two-tile-sizes-in-one-fight). The option is off by default and needs Apple GPU family 9 or newer. A pass qualifies if it has a depth target, one sample and one layer, at most one opaque draw for every four blended ones, and no resolve, query or shader that writes memory. A target with more than 512 default tiles also needs 128 blended instances, because small tiles add a fixed price to large passes. By default, a pass that [stores its depth target or draws into a compressible one](#wrong-blocks-in-compressed-targets) keeps the default tiles. `DXMT_LAB_TILE_LAYOUTS=tested` allows those that only test depth. The [small filters](#small-filters-in-050) below cover passes without depth.

In [the fixture](RUN.md#small-tiles-for-effects), stacked sprites became faster by about a sixth and passes at reduced size by a tenth to a third. A large pass with little to shade got slower, by up to a tenth of a millisecond. The effect in a real fight has not been measured.

## Effects that have faded out

*Pending review. Not in a released build.*

The edge of a sprite is transparent. Many effect shaders compute alpha, discard the pixel if alpha is below a limit, and then compute light. With a limit of zero, a pixel without any alpha passes. It gets all the light, and blending then multiplies the result by zero.

Set `DXMT_LAB_ZERO_ALPHA=1` in a source build with [patch 75](patches/75-zero-alpha.patch). The existing test then also catches an alpha of exactly zero, and Metal stops the pixel there. There is no new branch. The option is off by default and applies to a pipeline only if such a pixel cannot change anything:

- Every written target blends with source alpha times color, added to the target or covering it by that alpha.
- Depth and stencil are not written, and there is one sample per pixel.
- The DXIL shader has a discard after its alpha is known, and no other result depends on that branch, because a neighbor may still need this pixel for a gradient. The shader writes no memory, does not force early tests and compares no other pixels except for gradients. It may compute its own depth.

[The fixtures](RUN.md#effects-that-have-faded-out) found no different color word in normal or strict math. If no pixel had faded, the time changed by less than half a percent. With about a quarter of the pixels faded, large sprites took 13 % less time, and with two thirds 42 %. How many pixels of a real fight have faded out is not known.

The number of pipelines stays the same. A pixel shader gets a second version only if pipelines with and without such blending share it, which is rare. The first launch with the option converts and compiles the affected shaders once more, so warm up before you compare.

Results can differ in three cases. An occlusion query around such draws counts fewer samples, and the log warns about that once. A color of infinity or NaN times an alpha of zero is a NaN, which the target no longer receives. The usual packed and UNORM targets keep every bit under a pixel without alpha, but SNORM, RGB9E5 and float targets can hold values that blending rewrites with other bits, such as denormals. There the option keeps the old bits.

## What becomes of effect pixels

*Pending review. Not in a released build.*

Some effect shaders compute their own depth. Metal then knows the depth of a pixel only once its shader has ended, so every pixel is shaded, even behind a wall. `DXMT_LAB_PASSES_PIXELS=1` counts only the pixels that arrive on screen. [Patch 83](patches/83-depth-count.patch) and its [converter pass](count_pixels.hpp) count the others too:

| Number | Meaning |
| --- | --- |
| **entered** | Pixels that the shader ran for |
| **scene** | Dropped by the shader's own comparison with the depth of the scene |
| **alpha** | Dropped by a test of alpha, including the tests that patches 75 and 77 add |
| **other** | Dropped by any other test in the shader |
| **depth** | Dropped by the depth test after the shader |
| **landed** | Arrived on screen |

Each pixel counts once, for the first test that drops it. Patch 77 puts a test of alpha in front of the comparison with the scene, so with both reasons a pixel then counts under **alpha**.

`DXMT_LAB_DEPTH_COUNT=1` counts eight shaders whose pixels cost the most in recorded fights. A list of names such as `29e999e1,5b16b57f` counts those instead. It also needs `DXMT_LAB_PASSES` and `DXMT_LAB_PASSES_PIXELS=1`. It is off by default, and then every converted shader stays the same byte for byte.

**The counter must not change what it counts.** A shader that writes to memory loses Metal's early depth test. So only two kinds of shader get a counter:

- **A shader that computes its own depth.** It never had the early test, so its pixels take the same path with and without the counter.
- **Any other shader, if its pipeline writes neither depth nor stencil.** Its counting version demands the early test by name. Metal tests early there anyway, because the order makes no difference to the picture. A pixel behind the scene never enters, so **depth** stays empty for it.

Everything else is refused, also a shader that writes to memory itself or promises Metal a limit for its depth. The log counts the refusals, and the reader says how many pixels on screen that leaves out.

Each pipeline on the list gets a second, counting version. Both are made together when the game creates the pipeline, so none is made later, when a frame wants to count. One frame in 101 uses the counting versions. [Every pixel stays the same](RUN.md#counted-pixels), but counting takes GPU time. The reader therefore leaves these frames out of all comparisons of time. [Read the numbers](Capture.md#what-becomes-of-effect-pixels).

## Vertices behind a clear

*Pending review. Not in a released build.*

With [vertex overlap](#overlap-vertex-and-fragment-work-in-060), vertices can start while earlier passes still shade pixels. Two rules stopped that in the frames of a real fight. A clear ended the overlap, so the next pass waited for every pixel in front of it. And a vertex shader that reads any texture written since then waited for every pass, not only for the one that wrote it. The second wait hides behind the first, so removing one alone gains nothing.

[Patch 76](patches/76-vertex-waits.patch) removes both. Set `DXMT_LAB_VERTEX_WAITS=1` together with `DXMT_LAB_LEAD=1`, `DXMT_LAB_HEAP_LEAD=1` and `DXMT_LAB_TEXTURE_LEAD=1`. It is off by default, and `abba` takes turns in halves of 12 presents. [Compare them in one recording](Capture.md#compare-early-vertices-in-one-recording).

- A clear takes part in the overlap like a draw into the same target. It still ends it next to an aliasing, UAV or split barrier, inside a query, on a heap page that has held a buffer, and at the end of a submission.
- Each pass has its own fence. A vertex stage waits for the last pass that wrote one of its textures, or for the last possible buffer writer if there is none. Every pass still waits for the pixels of the pass in front of it, so one fence covers all passes up to its own.
- Placed textures conflict only if they share a 4 KiB page. Before, all textures on one heap conflicted with each other.
- An empty descriptor or a buffer in place of a texture causes no wait. A descriptor that was never written still waits for everything.

A shader can declare a texture that it never reads. The driver cannot tell, so it treats the texture as read. This only costs time if one of the latest passes wrote that texture.

Pixels wait exactly as before. In [the fixture](RUN.md#vertices-behind-a-clear), removing the first wait alone changed nothing. Removing both made a frame full of small triangles faster by about a fifth, and one with costly vertex shaders by a twenty-fifth: vertices can only use what the pixels leave free. The effect in a real fight has not been measured.

## Even starts

*Pending review. Not in a released build.*

Metal has a stop that no driver asks for. **At every 80th render pass of a command queue, no new vertex work starts until the pixels of the pass eight places back are done.** [A small Metal program](RUN.md#even-starts) without DXMT shows the same, whatever the passes draw. We only know this for an M5 Pro with macOS 27. The count goes on from frame to frame, so in a frame of 208 passes the stop moves by 32 or 48 places each time.

Usually it costs nothing, because the vertices are not that far ahead. But if they run further ahead at the end of a frame, and the stop falls about 50 passes before the end, the next Present returns some 2 ms late. The frame after it starts late, and the picture stutters every fifth, seventh or twelfth frame.

[Patch 81](patches/81-even-starts.patch) keeps the vertices at most eight passes ahead in that part of every frame. The stop then has nothing to hold, and all frames start alike. Set `DXMT_LAB_EVEN_STARTS=1` together with `DXMT_LAB_LEAD=1`. It is off by default and works with and without [patch 76](#vertices-behind-a-clear).

- The rule starts at a pass that clears its only color and tests against the depth that the pass in front drew, with nothing but that depth as its target. The game draws its half-size effects this way. It holds until Present. Without such a pass in a frame, nothing changes.
- From there on, vertices that could start early also wait for the pixels of the pass eight places in front. Each pass gets a fence for that. Vertices that wait for all pixels anyway do not change.
- It adds no passes, pipelines or shaders, and no frame waits in a queue for longer.

| `DXMT_LAB_EVEN_STARTS` | Use |
| --- | --- |
| `1` | The rule above |
| `abba` | Off, on, on, off in blocks of 240 presents, for [a comparison within one launch](Capture.md#compare-on-and-off-within-one-launch) |
| `full` | The vertices of that one pass wait for all pixels instead. Simpler, but it costs more in heavy frames |
| `tail` | Starts 50 passes before the end that the last frame suggests, whatever the passes do. This also covers fights without such a pass |

## Clears that nothing draws into

*Pending review. Not in a released build.*

Metal has a second stop. **If a pass clears a compressed target and draws nothing, no later pass starts its vertices until all earlier pixels are done.** Metal does such a clear outside the pixel stage, in under a microsecond at any size. The driver asks the clear to wait for earlier pixels, and that wait then holds the vertices. [A small Metal program](RUN.md#clears-that-nothing-draws-into) without DXMT shows it. The same clear without the wait stops nothing, and neither does one on a heap or in a target that allows other formats. We only know this for an M5 Pro with macOS 27.

In the game, one or two such clears stand in most frames of a fight, right in front of its effects. All vertices of those effects then run alone.

[Patch 92](patches/92-drawn-clears.patch) adds a triangle that writes nothing. The clear then has a pixel stage, the wait stays there, and later vertices run beside the earlier pixels. Set `DXMT_LAB_DRAWN_CLEARS=1` together with [`DXMT_LAB_VERTEX_WAITS=1`](#vertices-behind-a-clear) and [`DXMT_LAB_EVEN_STARTS=1`](#even-starts). It is off by default.

- It leaves a clear alone if its color has a -0 or a negative NaN, because a draw would change their bits.
- It only acts on a clear of a whole `R16G16B16A16_FLOAT` target that Metal compresses, so with `DXMT_LAB_COLOR=1`. No other clear in our recordings stopped the vertices. A clear that a draw follows into the same target was never affected.
- Without the stop, vertices could run far ahead, and frames would start late again. So the rule of even starts begins at this clear, and without that rule the patch does nothing.
- The pass takes some 10 to 60 microseconds of pixel time instead of none, depending on the size of the target. If only few vertices follow, this can cost more than it gains.
- It adds one small pipeline for each direct queue, made with the queue, and no shaders.
- `abba` takes turns of 11 presents, without, with, with, without, for [a comparison within one launch](Capture.md#compare-a-shader-patch-within-one-launch).

How much it gains depends on the vertex shaders. Vertices beside pixels are not free. In a larger version of the Metal program, light vertices saved 70 to 80 % of their time this way. With vertex shaders built like those of the game's large effect meshes, it was 36 to 57 %, and with calculations alone only 8 to 17 %, because then they just take the cores away from the pixels. **The gain in a real fight has not been measured.**

More vertices wait for their pixels at the same time. In the Metal program, the driver did not take more memory for them, because its size follows the largest single pass.

## A moment to avoid

*Pending review. Not in a released build.*

Sometimes the GPU stands still in the middle of a frame while the driver gets more memory for geometry. The driver can also get such memory without a pause.

**In recordings of the game, most of these frames had reached Metal while the GPU ran only the last small job in front of them:** the present of the frame before, or a copy of their own. Few ordinary frames do that.

**What a test in the game showed:** `aim`, below, put frames into that moment on purpose. Whenever the driver had little memory for geometry, it took more at the first such frame. That frame came at another place in each block and was named beforehand. With the rule of `hold` behind the same moments, the driver never took more.

**What nobody has shown yet: that pauses in play go away.** The test ran in one quiet scene, with the character standing still. Without `aim`, no such frame was recorded there. A few of the recorded pauses came with nothing in front of the frame at all, and the patch does not reach those. The moment alone is also not enough, because a Metal program that repeats it shows no pause.

[Patch 91](patches/91-commit-window.patch) and its [rule](commit_window.hpp) avoid the moment. `DXMT_LAB_COMMIT_WINDOW=hold` turns it on. It is off by default.

- **When it holds:** the game signals an event between its last command list and its present. If that signal has arrived but the queue still has something to do, only small jobs are left. Then the first command buffer with at least 256 draws waits until everything in front of it is done, also the frame's own copies.
- **For how long:** at most 0.7 ms by the clock and once per frame. It only looks and never waits for the GPU or a lock. The submission lock stays taken, so other threads of the game can wait as long.
- **When it does not:** if nothing is left in front, or if the frame in front has no such signal, had fewer than 256 draws, or took over 50 ms. The game's loading screens have fewer draws.
- It adds no passes, pipelines or shaders and changes no commands, only the moment of a commit. The log counts the frames, the time and the limits that were reached in `LABCOMMIT` lines.

`aim` is a test of the cause and of the rule, and makes frames later on purpose. Behind 1,200 presents as usual, it commits 0 to 0.25 ms behind the signal, for 200 presents without the rule of `hold` or for 1,200 with it. In each such block, the first frame right before the end comes at another place. The driver gives unused memory back after some seconds, so each block starts with little. `aim` waits for up to 15 ms and keeps a processor busy meanwhile.

## Only the numbers a pixel shader reads

A vertex shader hands numbers to the pixel shader in groups of four. Metal drops a group that the pixel shader never reads. If it reads one number of the four, Metal keeps them all, and the GPU stores each of them for every vertex. Game shaders often read only one or two.

[Patch 79](patches/79-narrow-outputs.patch) and its [converter pass](narrow_varyings.hpp) let a vertex shader offer each group in every selection of its numbers. The pixel shader takes the selection it needs, and Metal drops the others. `DXMT_LAB_NARROW_OUTPUTS=1` turns it on. It is off by default. Positions, clip distances, 16-bit numbers, the kind of interpolation and the order of the inputs stay the same. There is one such form of each shader, whatever it is combined with, so the option adds no shaders or pipelines. The first launch with it converts and compiles each shader again. If Metal refuses a pipeline in this form, the renderer creates it in the usual one. Pipelines with geometry or tessellation shaders keep the usual form.

In [the fixture](RUN.md#outputs-in-selections), every pixel stays the same. The gain depends on how many numbers a shader leaves unread. The effect in a real fight has not been measured.

Shaders allow fast math, and Metal may round a vertex output differently once its neighbors are gone. So the vertex shader keeps every unread number in use, through a condition that never comes true. Metal still computes such a number, but it no longer hands it over. **This is tested, not guaranteed.** Compare the vertex shaders of a game bit by bit before you rely on the option.

**One case can change a pixel.** A pixel shader can read a number that its vertex shader never writes. D3D12 leaves that number undefined, with or without the option, and the two forms can give different values for it. Other numbers of the same group stay the same.

## The depth before the effect

The GPU usually tests the depth of a pixel before it runs the pixel shader, so an effect behind a wall costs little. A shader that writes its own depth loses this: the GPU learns the depth only at the end, runs the shader for every hidden pixel and then drops the result.

[Patch 78](patches/78-depth-first.patch) and its [converter pass](depth_first.hpp) put a short block in front of such a shader. It computes only the depth, reads the depth buffer at the same place and discards the pixel if it is clearly behind. `DXMT_LAB_DEPTH_FIRST=1` or `--option depth-first` turns it on. It is off by default.

**Which shaders:** one, by the first eight digits of its SHA-1. It costs the most of all shaders with their own depth in recorded fights, and nearly all of that goes to pixels that never land. The list decides only what gets faster. If a game changes the shader, the option does nothing. Each pipeline with it is made in both forms at the same time, and each draw picks one, so nothing is compiled at a first draw. `DXMT_LAB_DEPTH_FIRST_SHADERS` replaces the list for tests.

**When it reads the depth buffer:** only in a pass that loads it and in which no draw writes depth. Then the depth buffer is the same from the first draw to the last, and the shader can read it without a copy. D3D12 allows the same through a read-only view. In any other pass the block does nothing. Indirect draws, other depth ranges, several samples, 16-bit depth and stencils that count hidden pixels keep the usual form.

Apple does not promise that a shader can read the depth buffer it is tested against. On an M5 Pro with macOS 27, 53 setups gave no wrong pixel, also with tiles stored and loaded in the middle of a pass. Run `tests/check78_wine.py` again after an update of macOS.

**Why the pixels stay the same:** the depth test would have dropped each of these pixels anyway. Metal may round the depth in the new block differently from the shader itself, because shaders allow fast math. So the block only discards what is behind by more than 0.2% of the depth and leaves the rest to the depth test. A NaN is left to it too. **This is tested, not guaranteed:** a shader that loses more than 0.2% to rounding would need a wider margin.

**What it costs:** Metal makes a shader with this block a little slower, even where the block does nothing. On an M5 Pro, with made-up data, a hidden full-screen layer of the game's shader went from 10.3 to 0.17 ms and a visible one got 1 to 7% slower. So it pays once about one pixel in fifteen is hidden. Two shorter shaders lost up to 20% on visible pixels and are not on the list. The effect in a real fight has not been measured.

## Two versions of a shader in one launch

*Pending review. Not in a released build.*

Two fights are never the same, so two launches cannot show a gain of a few percent. [Patch 82](patches/82-shader-abba.patch) switches one shader patch on and off within a launch: 11 frames without it, 22 with it, 11 without. Set `DXMT_LAB_SHADER_ABBA` to `zero-alpha`, `early-discard`, `narrow-outputs` or `depth-first`. It is a measuring tool, off by default, and makes nothing faster. [Compare a shader patch within one launch](Capture.md#compare-a-shader-patch-within-one-launch).

- A pipeline that the patch changes gets a second version. The renderer makes both before the game receives the pipeline, never at a first draw, so creation takes longer. Each one also takes memory, between 0.05 and 0.2 MB in a fixture. If the converted code is the same, there is no second pipeline. The log counts them and the time in `LABVERSIONS` lines.
- Command lists hold both versions. The queue picks one when a list arrives, and only a present can change the choice. So a frame never mixes them, even if a list was recorded frames ago or runs again.
- Indirect draws take the pipeline of their pass, so they use the same version. D3D12 bundles are not implemented here. Pipelines with geometry or tessellation shaders have one version.
- A pipeline that the comparison leaves out follows the patch's own option, such as `DXMT_LAB_ZERO_ALPHA`. If macOS refuses the second version, which the log counts as `refused`, the pipeline stays without the patch in every frame.
- `DXMT_LAB_SHADER_ABBA_ONLY` limits the comparison to pixel shaders, by the 8 digits that a recording shows, with commas between them. Use it for `narrow-outputs`, which changes most pipelines.
- `depth-first` also needs `DXMT_LAB_DEPTH_FIRST=1`. [Patch 78](#the-depth-before-the-effect) makes both forms of its pipelines anyway, so nothing is added. Only the draws that can use the second form take turns.

Without the setting, no pipeline, command or shader changes.

## Quads without indices

*Pending review. Not in a released build.*

A game can draw quads from the vertex number alone, with six corners for each. Two of the six are the same places as two others, but Metal cannot know that and runs the vertex shader for all six. Trails and ribbons can have tens of thousands of such corners.

[Patch 84](patches/84-quad-reuse.patch) and its [proof](quad_corners.hpp) find vertex shaders in which corner 4 always gives the same as corner 2, and corner 5 the same as corner 1. Their draws then share one index buffer, `0 1 2 3 2 1` and so on, and Metal uses the finished corners again. `DXMT_LAB_QUAD_REUSE=1` turns it on. It is off by default. `abba` takes turns for whole frames: 11 presents without, 22 with it and 11 without.

- **What counts as proof:** the shader uses the vertex number only minus the first one, and that only divided by 6 or as the remainder. The pass follows the code once for each of the two corners. Every number that depends on the corner must come out the same, from whole numbers and choices alone. It never works out a fraction itself, so the answer does not depend on rounding in our code. Metal's own compiler comes after it, so the fixture compares the pixels too. A shader that writes to memory or that the pass does not understand keeps its usual draw.
- **Which draws:** triangle lists without indices, from 6 to 65,532 corners for each instance. The first vertex, the first instance, the vertex and triangle numbers and flat values stay the same. Indexed, indirect and mesh shader draws do not change, and neither does anything with geometry, tessellation or stream output.
- **What it costs:** one buffer of 128 KiB, made when the game starts. The first launch with it converts the vertex shaders again. It adds no pipelines and no Metal shaders.

In [the fixture](RUN.md#quads-that-repeat-corners), every pixel stays the same. The gain depends on how costly the vertex shader is. The effect in a real fight has not been measured. A game that brings its own indices gains nothing. The launch report says how many draws took part.

## Compressed HDR targets

*Pending review. Not in a released build.*

Metal can compress a render target on the GPU, unless the app asks to read its raw bits through another format. DXMT asks for that on every packed HDR target. Set `DXMT_LAB_PACKED_COLOR=1` in a source build with [patch 56](patches/56-packed-color.patch) to stop asking for committed `R11G11B10_FLOAT` targets, including those with unordered access. The option defaults to off and works independently of `DXMT_LAB_COLOR`.

Drawing, sampling and unordered access give the same bits either way. The exception is a raw copy. On the M5 Pro, Metal then replaces the payload of any NaN. The driver keeps a second texture with the raw words for a target once a copy could have brought in such a payload. It decides while submitting work, when the order of earlier writes is known. If a queue waits for a signal that nobody has issued yet, later submissions can run first. From then on every raw copy of these targets keeps the words.

- A clear with integer values becomes the same clear with exact float values. If it contains a NaN, the driver also clears the raw words.
- DX12 [never allows](https://microsoft.github.io/DirectX-Specs/d3d/RelaxedCasting.html) a cast between float and other formats, even for a fully typed resource. The driver refuses such a view on these targets and logs an error.
- Placed, shared, multisampled, array and mipmapped targets keep the original layout. So does every other format.

The driver compiles the one shader this needs while it creates the device, so no submission waits for it. If that fails, it logs one error and every target keeps the original layout.

Compression reduces memory traffic, not memory use. On the M5 Pro, Metal allocates about 2 % more for a compressible target of 2432 × 1368 pixels, and relatively more for small ones.

## Wrong blocks in compressed targets

*Pending review. Not in a released build.*

Metal compresses a target in blocks of 16 × 16 pixels. On an M5 Pro with macOS 27, some copies and draws leave a block unready. The next pass then reads NaN or magenta from it, although the same block is correct a moment later. A Metal program without DXMT shows the same fault with fences, with events and with Metal's own hazard tracking. It affects every format that `DXMT_LAB_COLOR=1` or `DXMT_LAB_PACKED_COLOR=1` makes compressible, and copies into depth targets with any setting. Three patches avoid the cases we found, except [one](#several-partial-copies):

- [Patch 71](patches/71-copy-blocks.patch) cuts a copy that fills some blocks and covers others only in part, so that each part treats all of its blocks alike. Copies of a whole mip level, copies at multiples of 16 pixels and targets that Metal does not compress keep their single copy. `DXMT_LAB_COPY_BLOCKS=off` turns it off.
- [Patch 72](patches/72-tile-layouts.patch) keeps the default tiles for a pass with a compressible color target. Tiles of 16 × 16 and of 32 × 16 pixels showed the fault and the default of 32 × 32 did not, so the rule covers every smaller size. It limits the [small filters](#small-filters-in-050) and [effect tiles](#effects-in-many-layers). `DXMT_LAB_TILE_LAYOUTS=off` turns it off.
- [Patch 73](patches/73-effect-depth.patch) does the same for effect passes that store a depth target. No test has seen a wrong depth value after a draw, but Metal documents no guarantee. `DXMT_LAB_TILE_LAYOUTS=tested` allows small tiles when the pass cannot change depth or stencil.

Blending alone does not make a pass safe. If the shader always returns an alpha of 1, Metal treats the draw as opaque. [Run the tests](RUN.md#wrong-blocks-in-compressed-targets).

### Several partial copies

Patch 71 looks at one copy at a time. When several partial copies go into the same compressed target before a pass reads it, a wrong block is still possible, even though each copy is cut. A review counted 3 to 6 wrong reads in 64,000 after 12 thin lines, and 1 in 8,000 after two ordinary copies into a slice of a `D32_FLOAT` array. Copies in encoders of their own fail as well. Targets with `PixelFormatView` do not. It looks as if a later copy touches a block that an earlier one wrote, but this is not confirmed.

Our recordings of the game show no such copies, so this is not fixed. One idea is to remember for each target that it had a partial copy since a pass last read it, and to send the next one down a path that is always safe.

A copy that keeps raw words costs an extra copy and, when reading, one compute pass. It also needs a second allocation of the same size. A game that repeats such copies every frame may lose more than it gains.

`DXMT_LAB_COLOR_LOG=1` reports once per 60 presents how often render passes attached each kind of target. A `LABCOLOR` line starts with the number of presents, then gives a count and an area in pixels for `native` (compressible), `placed`, `typeless`, `castable` (may legally be viewed as integers) and `other`. The remaining values are running totals: raw copies of packed targets (`copies`), those that needed the raw words (`exact`), integer views of castable targets (`casts`), discarded resources (`discards`) and whether a queue ever waited ahead (`ahead`). Use this to check what a game allocates before choosing a layout. See the [offline checks](RUN.md#compressed-hdr-targets).

## Long frames and render setup in 0.23.0

[Patch 47](patches/47-empty-attachments.patch) skips setup for empty Metal attachments when the new descriptor has matching defaults. The change is automatic. [See the CPU measurements](../../docs/Performance.md#render-pass-setup).

For a pause during play, use the [one-run timing report](Play.md#investigating-pauses) to separate a late presentation request from a long wait to display it. Use [texture verification](Play.md#repeated-texture-sizes-and-mip-levels) to check whether your run repeats enough layout requests to try the optional cache.

## Faster setup for bursts of transfers

In current source builds, [Reuse](Desk.md#shader-reuse) also cuts the cost of recording DX12 copies. COPY allocators skip the shaders used to clear render targets. Their CPU storage starts at 16 KiB and the larger GPU argument buffer is allocated only for immediate writes. Other allocators on the same device can share a complete set of immutable clear programs. Recordings, mappings and render pipeline maps stay local to each allocator.

The [transfer test](../../docs/Performance.md#creating-copy-allocators) shows where this matters. If the game already keeps a pool of allocators, expect much less benefit. [Patch 44](patches/44-allocator-reuse.patch) and the [offline checks](RUN.md#command-allocator-reuse) are available for inspection.

## Depth state reuse

[Patch 45](patches/45-depth-reuse.patch) shares common depth-test states across graphics pipelines when **H → 2** or **H → 5** is selected. Each device owns its own table. Pipelines with stencil tests and devices with an incomplete table keep their own states. The GPU still runs the same comparisons and writes. [Check the pixels and setup cost](RUN.md#depth-state-reuse).

## Shader compilation and frame intervals in 0.22.0

[**H → 2 · Reuse**](Desk.md#shader-reuse) allows overlapping requests for already compiled vertex and pixel stages. Each reader pins the matching entry while building its own pipeline. An exclusive writer still owns replacement. The shader key, capacity and eviction policy stay the same. See [the four-worker test](../../docs/Performance.md#simultaneous-requests-in-0220).

[Patch 42](patches/42-parallel-stages.patch) adds optional parallel translation when both stages of an eligible DXIL graphics pipeline are new. A single additional native worker can translate the vertex stage while the calling thread translates the pixel stage. The caller waits for both results. A busy worker, a change of creator or unsupported input keeps the ordinary path. The shader cache, device and Metal pipeline remain on the caller. This can help a serial workload and slow one that is already parallel. Both experiments default to off.

[Patch 43](patches/43-frame-intervals.patch) adds [opt-in timing diagnostics](Play.md#investigating-pauses) for long frames. You can inspect the numeric records locally, without capturing game images or inputs.


## Moving detail in 0.21.0

[Stable](Grid.md#stable-filter) is an optional filter for grid 76. It changes how the final draw combines the same eight samples, using a shared color adjustment to keep saturated strokes from splitting into different colored edges. The default is Original. The new filter has passed offscreen Metal checks. Its effect on live play is unverified.

## Shader reuse in 0.20.0

Many effects can use the same vertex or pixel program with a different blend or write mask. Compiling that same program again can cost more than building the new pipeline. [Shader reuse](Desk.md#shader-reuse) lets the 64-bit DXMT device keep recent Metal functions in memory for one run. It’s experimental and off by default. [See the timing results and limitations](../../docs/Performance.md#repeated-shader-compilation).

[Patch 40](patches/40-shader-cache.patch) and the [cache header](shader_cache.hpp) cover ordinary DX12 graphics pipelines. Compute, tessellation and geometry paths stay separate. A hash is a lookup hint. A match requires the shader bytes, root signature, stage, compiler flags and stage arguments to agree. The vertex stage restores texture reads. Each request still validates its input layout and builds its own Metal render pipeline. On contention the driver compiles normally.

The cache keeps at most 128 entries and 8 MiB of retained byte payload per device. Verification keeps compiled bytes for comparison. Reuse keeps native functions instead. These limits exclude temporary copies, bookkeeping and the Metal objects themselves. Detected disagreement disables reuse on that device. [Run the checks](RUN.md#graphics-pipeline-reuse) before experimenting.

## Texture detail in 0.19.5

The game can ask for a sharper or softer version of the same texture at a given distance. The DXIL path could ignore that request and select the same level in all three cases. The source build now passes the requested bias to Metal for both fixed and changeable samplers. It handles cube textures too. When a DX12 shader specifies a minimum level for a sample, the translator now honors that limit.

A color-coded test at a base level of 2 returned levels 2, 2, 2 for biases of −1, 0 and +1 before the change. With the Metal sampler it returned 1, 2, 3. This is a correctness fix. It leaves the game’s resolution, filtering preferences and frame timing choices alone.

Use [**R · Refresh renderer**](Desk.md#refresh-without-importing-the-game-again) with the game closed. Keep the Windows DXMT libraries and Mac bridge together. The reference v0.81 bridge lacks the new sampler call. If Metal cannot allocate a biased sampler, the driver retries both views using the older behavior and logs a warning. A separate minimum level on a resource view is outside the scope of this fix.

## Texture compatibility in 0.19.4

DX12 lets a game render color into a texture and then read the same bytes as integers. An optimization in grid 76 could prevent Metal from creating those views. The driver now keeps the required flag on R8 and RGBA8 targets, including sRGB. Eligible floating-point and BGRA targets keep their previous layout policy.

Use [**R · Refresh renderer**](Desk.md#refresh-without-importing-the-game-again) with the game closed to update an existing profile. In the [offscreen Wine test](RUN.md), all 589,824 raw copies and 196,608 integer-view pixels matched on an M5 Pro with Metal validation enabled. This checks texture correctness. The area-entry issue remains under investigation.

## Check the installed client before building in 0.19.3

Open **DXMT.command** at the repository root. Choose [**G**](Desk.md#first-use) to check your existing Windows game folder without preparing the build inputs. **B** and **M** also reject an incompatible client, volume or grid 76 display before they compile DXMT. Existing drivers, game files and profiles need no refresh for this menu update.

## Faster shader experiments in 0.19.1

[Reuse the native compiler objects](Iteration.md#rebuild-one-native-shader-test) to check a shader edit on the Mac GPU without opening the game. In one M5 Pro run, all 22 fixtures took 24.6 seconds cold and 13.6 seconds warm. A warm run of just the bounds fixture took 3.0 seconds and reports its limited scope. These numbers measure developer turnaround. The renderer and play settings are unchanged.

## Motion and input timing in 0.19.0

Try **T · Timing** in [the Finder menu](Desk.md#frame-timing-on-grid-76) after refreshing a grid 76 profile. **Standard** keeps the original behavior. **Responsive** limits CPU lead when there is headroom. **Smooth** asks Metal to schedule each eligible frame with the current host timestamp and adjusts the CPU wait after Metal accepts the request.

On one M5 Pro, an instrumented DX12 test scene alternating steady motion with CPU and GPU stalls recorded **36 intervals over 20 ms with Responsive and 3 with Smooth**, out of 528 intervals per mode. Mean age of the rendered state at presentation increased from 29.2 to 32.9 ms. That measures the time from sampling synthetic motion to Metal reporting a displayed frame. It excludes physical input, display response and network delay. These are standalone measurements. There is no new gameplay frame-rate claim.

The comparison used 2,460 submissions at 2432 × 1368 reconstructed to 3008 × 1692. Each mode appeared twice in a mirrored sequence of four variants. The first 35 frames of each 300-frame block and a partial final block were excluded. No frames dropped in the scored blocks. The test scene requested two drawable slots explicitly. The game uses the existing Wine display policy.

The optional path requires DX12 grid 76, an unsynchronized two-drawable Metal layer, an ordinary full-frame present with zero sync interval, and no waitable swap chain. A missing bridge or ineligible layer leaves ordinary input pacing in place. Only an accepted timed submission can use the adaptive wait. The first success logs `LABDIRECT active` once per swap chain. Neither option changes render quality.

## Early frame handoff

macOS handles frames from Rosetta programs differently. Unless the window has the display to itself, Core Animation waits for each frame's GPU work to end before giving it to the window compositor. The compositor also needs the GPU, so it can wait behind the game's next frame. Finished frames then arrive late and in clumps. Arm programs hand the frame over early and let the compositor wait on the GPU instead.

`play.py --early-handoff` sets `CA_DISABLE_PRESENT_ON_FINISH=1` for the game only. It changes no pixels, adds no frames and does not touch the renderer. The setting is off by default. Core Animation reads it while AppKit starts, before DXMT loads, so changing it needs a relaunch. The variable is undocumented. A macOS release that drops it gives the original behavior.

[The standalone check](tests/handoff.mm) shows the difference without Wine. It opens a small panel for about seven seconds and needs an awake, unlocked display.

```sh
/usr/bin/clang++ -arch x86_64 -std=c++17 -O2 -fobjc-arc labs/dxmt/tests/handoff.mm \
  -framework AppKit -framework Metal -framework QuartzCore -o handoff
./handoff
CA_DISABLE_PRESENT_ON_FINISH=1 ./handoff
```

On one M5 Pro, that check recorded **56 of 1,080 intervals over 20 ms without the setting and 6 with it**. An Arm build recorded 0 of 540. No GPU interval exceeded 20 ms in any of them, so the delay came from the handoff.

We repeated it through Wine and DXMT with a DX12 motion scene, a two-drawable queue and Responsive timing. Each mode ran twice in a mirrored order.

| Scene | Mode | Intervals over 20 ms | Over 25 ms | Mean state age, each run |
| --- | --- | --- | --- | --- |
| About 10 ms of GPU work with stalls | Responsive | 54 of 1,060 | 17 | 30.0 and 24.4 ms |
| | Smooth | 11 of 1,060 | 0 | 33.5 and 32.8 ms |
| | Responsive with early handoff | **8 of 1,060** | **0** | **23.3 and 22.7 ms** |
| About 15 ms of GPU work | Responsive | 103 of 1,060 | 39 | 38.0 and 35.2 ms |
| | Smooth | 4 of 1,060 | 0 | 42.5 and 40.4 ms |
| | Responsive with early handoff | **5 of 1,060** | **0** | 39.2 and 38.5 ms |

Late frames used to hold the CPU back by accident. Removing them can add state age when GPU work exceeds the range Responsive covers, about 2 ms in the heavier scene. With Standard timing it added about 2.5 ms in the lighter scene. Smooth was older in both.

These scenes ran in a small window. We also ran a Rosetta test program without Wine in a window covering the display. With nothing above it, macOS showed frames directly and recorded no late intervals in 528, with or without the setting. A small overlay on top brought back 7 late intervals in 528 without the setting and none with it. We have no gameplay result.

The setting helps only when the presented image depends on that frame's own rendering, as DXMT's does. An early version of the check broke that link and got worse, because the GPU finished frames out of order.

## Update graphics in place in 0.18.0

Already have a DXMT lab profile? Open **DXMT.command**, choose **R** and select **DXMTInputs**. The [refresh command](Desk.md#refresh-without-importing-the-game-again) rebuilds and checks the graphics driver while keeping the game and settings in place. **V** restores the previous driver. **X** recovers an interrupted update. Use **B** only for a fresh profile.

## Launch from Finder in 0.17.0

[Prepare your local inputs](Inputs.md) once and open **DXMT.command**. The menu can verify the tools and sources before you select a game. Once you build and import an installed standalone Windows x64 client, **Start DXMT.command** checks the saved profile and opens it. Use [the Finder menu](Desk.md) or [the terminal workflow](Play.md). The Apple launcher keeps its own settings.

This is an experimental client path. Character selection worked in a local trial. Entering the area stalled, so end-to-end gameplay remains unverified. For renderer work, use the offline checks first.

## Faster renderer development in 0.16.0

[Check an edit offline](Iteration.md) with incremental builds, offscreen Metal motion tests and a small source bundle for a second Mac. A shared lock prevents participating builds from starting during a measurement. Existing play settings stay unchanged.

## Input pacing in 0.15.0

When a game runs ahead of the GPU, the controls it reads can be several frames old by the time the picture appears. This experiment gives the game a chance to read them later. It delays the return from `Present` **after** submitting the current frame. It does not change the picture or read any input. The Apple launcher has its own queue controls.

Use the [grid build](Grid.md#build-and-check) with the source bridge. Request two drawables with `POE_WINE_TWO=1` and set `DXMT_LAB_INPUT_PACING=1` for the DX12 client alongside `DXMT_LAB_EDGE=1`. Unset the pacing variable and relaunch to go back. It only runs on a reconstructed swapchain with immediate presentation, no waitable frame-latency object and no special flags except optional tearing.

The existing completion worker signals a per-swapchain timer. After five consistent GPU intervals the presenter can wait once for the previous completion and add at most one requested millisecond. The total planned wait stays under 6.7 ms. The OS can oversleep. The predictor backs off after a late wake or a long CPU frame. A missing timestamp or skipped frame resets its history. Ordinary non-waitable swapchains also skip an unused semaphore operation.

### What we measured

On one M5 Pro in a stationary Clearfell scene, an earlier prototype alternated modes every 300 frames. Each result below uses 960 frames after discarding the first 60 of each block. We measured **previous Present return to next display**. The game may read controls at another time, so this is only a proxy for input delay.

| Map | Average interval in ms | Displayed FPS | 99th percentile display gap in ms |
| --- | --- | --- | --- |
| Closed | 36.32 → 31.88 | 84.47 → 84.13 | 23.06 → 25.00 |
| Open | 37.70 → 32.30 | 77.84 → 77.24 | 25.00 → 25.00 |

The longer gaps with the map closed are why this stays optional. The prototype allowed up to two milliseconds of extra padding. The source here limits that to one. These measurements do not establish a hardware input-to-display gain or performance in combat.

## Fresh pacing

*Pending review. Not in a released build.*

In a heavy fight the GPU always has a finished frame waiting. That frame gains no speed from waiting, but the controls it read get old. [Patch 80](patches/80-fresh-pacing.patch) starts the game's next frame later, so that it arrives just before the GPU runs dry. It replaces the pacing above, which starts over whenever a frame takes the GPU more than 14.8 ms.

Set `DXMT_LAB_FRESH_PACING=1`. `abba` turns it off, on, on, off in blocks of 240 frames. It is off by default. The launcher has no switch for it. It needs the pixel grid and exactly two drawables (**Shorter Metal Queue**), and switches itself off without them. The log says `LABFRESH on` with the reserve, or `LABFRESH off` with the reason. **Smooth Frame Timing** has no effect while it is on.

After `Present` it waits, for 15 ms at most, until the GPU has only this much work left:

- the CPU time the game needs for a frame. A longer frame raises the estimate at once, and it falls by 0.11 ms a frame,
- 1.5 ms, and up to 3 ms more after a wait that ended too late,
- a reserve of 5 ms that hides a sudden long CPU frame. Set `DXMT_LAB_FRESH_RESERVE` to a whole number of milliseconds from 0 to 20. More hides longer stalls, and the controls get older by as much.

The work left comes from the GPU time of the last five frames, and the shortest of them counts. There is no wait if those five differ by more than 5 ms, if the CPU is the limit, or if a frame is missing. Near 90 FPS the queue is short and there is nothing to gain. So the waits start when all five frames take the GPU at least 12.5 ms, and end when one takes less than 11.5 ms. It adds no frame to the queue, caps nothing and does not change a pixel.

A wait that ends too late leaves the GPU idle. The driver sees that gap and adds up what it has cost. Beyond 9 ms in about four seconds, or 0.23 %, it stops for 300 frames, and for up to 1,200 if that happens again soon. A CPU frame longer than the margin and the reserve can hide ends the waits at once. After either, the waits come back over 400 frames, so a map load keeps the full queue. The log has a `LABFRESH` line every 1,200 frames with these counts.

macOS ends a wait up to a quarter late, and 2 ms at most. So the wait takes several steps that each cover four fifths of the rest.

**Simulated with invented loads.** `tests/fresh_pacing.cpp` runs the driver's own header with two drawables (**Shorter Metal Queue**) and the late timers above. Every number here comes from it, and [you can repeat it](RUN.md). The age runs from the moment the game can start a frame until that frame is on the screen. With 14 ms of GPU time and 6.5 ms of CPU time a frame, the median is:

| | Off | Reserve 0 | Reserve 5 | Reserve 8 |
| --- | ---: | ---: | ---: | ---: |
| Age | 34.8 ms | 23.2 ms | 28.2 ms | 31.2 ms |

At 90 FPS, with 11.1 ms of GPU time, not one frame changed.

**One long CPU frame can make a visible gap that the full queue hides.** This is the worst that a single one did, for any length from 8 to 80 ms and with a reserve of 5 ms:

| GPU time per frame | 14 ms | 17 ms | 20 ms | 25 ms | 30 ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| Longest addition to one gap | 6.7 ms | 10.8 ms | 15.0 ms | 15.1 ms | 15.0 ms |

The 15 ms limit on a wait is there to bound this.

Motion gets less even when the GPU time varies strongly from frame to frame. With 14 ms, a standard deviation of 2 ms and no reserve, the p95 motion error rose from 4.8 to 7.7 ms.

We also replayed private recordings of the game. We publish no figures from them.

**Measured on a real GPU, also with invented loads.** `tests/check80_wine.py` ran them in a DX12 window with two drawables, on one M5 Pro on mains power. Every frame took the GPU 20 ms, and the reserve was 5 ms. First, pacing took turns with the full queue within one process, in blocks of 240 frames. Two runs, each with 780 frames off and 800 on:

| | Off | On |
| --- | ---: | ---: |
| From the start of a frame to the end of its GPU work, median | 39.2 and 39.3 ms | 34.1 and 34.0 ms |
| The same, p95 | 39.6 and 39.6 ms | 34.5 and 34.6 ms |
| Time per frame | 20.01 and 20.01 ms | 20.04 and 20.01 ms |

Then one long CPU frame at a time, two runs of each. This is the longest step between two finished frames around it:

| CPU frame | Off | On |
| --- | ---: | ---: |
| 12 ms | 20.0 and 20.1 ms | 20.1 and 20.2 ms |
| 26 ms | 27.9 and 27.9 ms | 33.9 and 33.7 ms |
| 47 ms | 48.9 and 48.8 ms | 54.1 and 54.4 ms |

The simulation expected 6.3 ms younger frames and 7 ms longer gaps for these loads. The window showed 5 and 5 to 6 ms.

**It has not run in the game yet.** The test window gets its drawables back later than the game, so its queue is shorter. With 14 ms of GPU time there was nothing to gain in it, and nothing changed. At 90 FPS it did not wait once in two runs of 1,199 frames. Pacing does not raise the frame rate.

## Steady brightness

*Pending review. Not in a released build.*

macOS keeps some brightness above white in reserve for HDR, its headroom. On the MacBook Pro we tested, it holds the reserve at 1.2 times white while the Dock, a banner or another system window is visible. It lowers it to 1.0 exactly 15 seconds after the last one left. **Each change takes two seconds, and in that time macOS draws the screen anew instead of showing the game's picture itself.** Pictures then arrive about 14 ms later, and unevenly. Every launch has three such changes in its first 45 seconds, and each banner adds two.

[Patch 85](patches/85-steady-headroom.patch) lets the game's own layer ask for 1.2 all the time, so that nothing is left to change. Set `DXMT_LAB_STEADY_HEADROOM=1`. It is off by default and needs macOS 26 or later. The log says `LABHEADROOM 1.2` once it asks.

- The picture's format, color space and values stay as they are. macOS may not tone map it.
- It takes part only in plain sRGB with 8 or 10 bits a channel. If the game chooses HDR, BT.2020 or a floating-point format, the layer goes back to the values that macOS sets by itself.
- The driver still sees HDR as off, because it reads another property.
- It adds no pipelines, passes or shaders, and no frame waits for longer.
- Changes from the brightness keys, the light sensor or real HDR content remain.

In the game, short launches standing still had no change with the option, and neither had one session of play. That session had no comparison without it.

**In a test window** that fills the screen and draws a frame about every 9.5 ms, each of two runs without the option had three changes, at 15, 21 and 41 seconds. In the 3.4 seconds around each, 24% of the pictures took more than 6 ms from the end of the GPU's work to the screen. The two runs with the option had no change and 0.1% such pictures in the same seconds.

On this Mac, the backlight drew 0.01 to 0.02 W more at 1.2 than at 1.0, of 2.4 W, for the same still picture. Another panel may need more. Whether the picture looks equally bright is for your eyes to judge. `show` in the checks is made for that. Screenshots by macOS and external displays are untested.

[The checks](RUN.md#steady-brightness) cover the layer without a window, and the brightness and the pictures' way to the screen with one.

## Reproduce the source build

Start at the repository root on macOS 26 or later with Rosetta, Xcode command line tools, Python 3.9+, Git, Meson, CMake and Ninja. Use new output directories on a local APFS volume. Keep the DXMT checkout clean. This downstream experiment is separate from upstream development.

1. Build Wine with `python3 -I engine/build.py wine-build` or reuse a verified build with its matching `target` directory. The lab needs the Wine build tools as well as the engine.
2. Obtain [llvm-project-15.0.7.src.tar.xz](https://github.com/llvm/llvm-project/releases/tag/llvmorg-15.0.7) and optionally [dxc_2026_11_26.zip](https://github.com/microsoft/DirectXShaderCompiler/releases/tag/v1.10.2611). Keep the original archives. The tools verify the expected SHA-256 digests.
3. Run the following commands. The 34 LLVM libraries target x86_64 to match the Wine process. LLVM-MinGW from the Wine build compiles the Windows DLLs. `llvm.py` leaves out LLVM's internal assertions, see [below](#convert-shaders-without-llvms-assertions).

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

## Convert shaders without LLVM's assertions

The converter runs on the game's loading threads whenever the stage store has no answer. Until now `llvm.py` built LLVM with its internal assertions, and every conversion paid for them. It now builds without them.

* On 22 fixture shaders with two sets of options each, under Rosetta on one thread, a conversion takes 4.4 instead of 5.4 ms of CPU time, 18 % less in each of three rounds of ABBA. This is a fixture result. It says nothing about frame rate.
* The output stayed the same byte for byte: 240 DXIL fixture shaders (vertex, pixel and compute) with the option sets of a launch, and 59 shaders in the older DXBC form. All are synthetic or from Wine's tests.
* One LLVM pass names some values differently without assertions, and names are part of the bitcode. `llvm.py` keeps the names of a build with them. No fixture shader reaches this case. A small function that reads single parts of a variable does, and it needs the change.
* The converter itself was always compiled without its own assertions. It still checks each module twice with LLVM's verifier and refuses one that fails.
* Do not mix prefixes. The headers of one build and the libraries of the other do not link.

A new LLVM gives the converter a new identity, so the stage store starts empty once. A prefix built earlier, with assertions, still works and gives the same output, only slower. Keep one for tests: its checks catch wrong LLVM calls in a changed converter pass that the verifier may miss.

## Test the shader translator directly on Apple silicon

For a quick edit cycle, the native lab compiles the same pinned translator for arm64, translates original HLSL fixtures and draws offscreen with Metal. It uses local source and a native build of Microsoft's [DirectX Shader Compiler](https://github.com/microsoft/DirectXShaderCompiler). The reference run used DXC v1.10.2611 at `b6a4228f970e6900a4caaf54e8ba95bf0d22f939`. Use the DXMT checkout and LLVM archive above. Keep the two LLVM prefixes separate.

```sh
python3 -I labs/dxmt/llvm.py --arch arm64 --archive llvm-project-15.0.7.src.tar.xz --output llvm-arm
python3 -I labs/dxmt/native.py --upstream dxmt-upstream --llvm llvm-arm/prefix \
  --dxc /path/to/native/bin/dxc --output metal-out --time
```

Omit `--time` for a pixel check. After a build, run `cd metal-out` and `./material layer --time` to reuse the executable and DXIL. Rebuild in a new output directory for source edits. The native path requires no Wine prefix, game files, debugger, screen recording or network. It leaves the installed renderer alone.

* `bounds` checks 48 integer draws against an independent CPU reference. The old path can wrap an invalid index to element zero. The check permits only that specific mismatch in the reference and none in the candidate.
* `layer` and `strict` compare both packed color targets under three discard masks. The latter uses DXC's strict math option. `stress` uses a dynamic loop and mixed data types. Every candidate pixel must match before timing that material.
* Times use GPU command-buffer intervals for three draws per submission. Each mask gets two warmup blocks and twelve measured blocks alternating ABBA and BAAB. The logs show each median and the median paired saving in microseconds, followed by the fourth and tenth ordered savings. Negative values mean a slower candidate. This measures shader and render-target work only. A real frame includes CPU work, other passes and presentation.

## Stop shading discarded pixel groups in 0.10.0

Set both `DXMT_LAB_BUFFER_GROUPS=1` and `DXMT_LAB_QUAD_EXIT=1` in the isolated lab process. The early exit defaults to off. Neighboring pixels use each other to compute gradients for texture sampling. When a DXIL pixel shader reaches a discard together, the translator checks the four pixels of each 2 × 2 group before they take different branches. Every original discard still runs. The group can skip the rest of the shader only if all four pixels take that discard.

The pass targets single-sample color draws on Apple GPU family 9 and newer. It skips shaders with unordered access views, early depth tests, depth or stencil outputs, wider group operations or unknown side effects. Starting at the first branch, it follows up to eight consecutive discard conditions. It stops at any other branch or loop. A site must have at least 256 instructions or four texture operations left. Each lane reads the three other votes directly so an earlier discard cannot interrupt the exchange.

The native `edges` case cycles through all 4,096 combinations of three four-bit masks. It compares 320,936 pixels including small triangles and odd scissor edges and checks surviving horizontal and vertical gradients against a CPU calculation. The `wave`, `early` and `depth` cases require identical compiled bytes with the switch on and off. The same check covers a regular shader when grouped reads are off.

On one M5 Pro with grouped reads in both variants, `quad-records` saved a median 0.73 ms at full coverage and 0.28 ms at medium coverage. It cost 0.11 ms with heavy discard. The simpler `quad` material saved 0.25 ms at full coverage. The numbers cover individual synthetic draws. A scene can contain many different materials and coverage patterns.

Leave the exit off for a game until its own shaders have been measured. On the lit effect in `overlap` it cost 2–4% when most pixels survived and saved nothing measurable when few did. Under normal math it also changed 1–36 of 6.65 million color words there, by one or two steps of the packed format. The new branch lets Metal combine the final color arithmetic differently. Marking only that arithmetic `precise` in the fixture removed every difference, and strict math showed none. The translator cannot promise identical pixels while a shader allows fast math. `DXMT_LAB_PIXEL_LOOPS` changed no word in any fixture.

## Discard faded pixels early

Set `DXMT_LAB_EARLY_DISCARD=1` in a lab process with a build that includes [patch 77](patches/77-early-discard.patch), or use `--option early-discard` for [one launch](Capture.md#extra-settings-for-one-launch). It defaults to off.

An effect shader often discards a pixel when its alpha is below a limit, and alpha is a product. One factor, for example a fade at the edge of an area, can be known after a small part of the code. The rest of alpha takes most of the shader. If no other factor can exceed 1, the pixel is lost as soon as that one factor is below the limit. The translator then moves the code of the factor to the start and adds a discard there. Metal stops shading a group of four pixels when all of them are discarded, so no vote is needed. The shader's own discard stays and decides all other pixels.

The new test uses the factor times 1.001 plus a small margin, with strict arithmetic, so rounding cannot discard a pixel that the shader would keep. If the factor is NaN or infinite, the original discard decides, because infinity times a factor of 0 is a NaN, and the shader keeps such a pixel. If the shader also discards for `alpha == 0`, a factor of exactly 0 ends the pixel too. The translator changes a shader only if all of this holds:

- It is a DXIL shader (shader model 6). Its only outputs are colors and depth, it writes no memory, does not ask for early depth tests and does not look at neighboring pixels. Gradients are allowed.
- The other factors are certain to lie between 0 and 1, because they are saturated or built from such values.
- Every pixel runs the code of the factor exactly once. It is not part of a branch or a loop.
- The factor reads a texture, costs at most a third of what runs before the discard, and saves at least 256 instructions. A texture read counts as 32.

Each discard uses one factor, the cheapest. In one real shader, a second and more expensive factor cost 6% when no pixel was lost and changed some color values by one step.

The native `factor` fixtures compare 7.3 million pixels each, with factors just below, at and above the limit, zero, negative, infinite and NaN, also where another factor is exactly 0. Small triangles add groups that are only partly covered, and the gradients of every surviving pixel must match. Seven variants that break one of the rules above must keep their compiled bytes. As with [the group exit](#stop-shading-discarded-pixel-groups-in-0100), nobody can promise identical pixels for every shader that allows fast math, because Metal may combine its arithmetic differently after any change.

The gain depends on how many pixels the early factor discards. With none, a shader can become up to 3% slower. Measure a scene before you leave it on.

## Check a long record once

Set both `DXMT_LAB_BUFFER_GROUPS=1` and `DXMT_LAB_RECORDS=1` in a lab process with a matching source-built bridge. The switch defaults to off, and the Finder launcher does not set it. Grouped reads check a structured record once per 32 bytes, because an invalid index has to land inside a 32-byte zero row. With this switch each shader-visible resource heap ends in 2,048 zero bytes, the longest stride D3D12 allows. Every field of a record longer than 32 bytes can then share one check and one base address. Shorter records keep the same compiled bytes. The flag is part of the shader cache key.

It applies where grouped reads apply: structured SRVs in descriptor tables with constant field offsets, in DXIL graphics shaders. Compute shaders are unchanged.

The native `overlap` and `overlap-strict` fixtures blend 1, 4 or 16 layers of an original effect shader with a loop over 64-byte light records. They draw full-screen layers, sprites and small triangles, and check derivatives and discarded pixels. Both variants use grouped reads and the quad exit. Every one of 159,694,848 words matched in each math mode. `rows` compares 36, 64, 140 and 2,048-byte strides with a CPU reference, including invalid indices and null views. `short` requires identical compiled bytes for short records.

On one M5 Pro, six runs of 20 paired blocks gave these median GPU savings per submission:

| Fixture, 3% cutoff | Layers | Normal math | Strict math |
| --- | ---: | ---: | ---: |
| Full screen | 1 | 0.015 of 0.535 ms | 0.020 of 0.593 ms |
| Full screen | 4 | 0.058 of 1.993 ms | 0.081 of 2.225 ms |
| Full screen | 16 | 0.223 of 7.582 ms | 0.299 of 8.505 ms |
| Sprites | 16 | 0.247 of 11.072 ms | 0.399 of 12.268 ms |
| Small triangles | 16 | 0.085 of 3.433 ms | 0.106 of 3.762 ms |

Sprites at a 60% cutoff showed no measurable change. The opaque `whole` material saved 0.12 of 5.13 ms at full coverage. These are synthetic GPU timings. They do not predict a frame rate.

## Read zeros by index instead of by pointer

Set both `DXMT_LAB_BUFFER_GROUPS=1` and `DXMT_LAB_NEAR_ZERO=1` in a lab process with a matching source-built bridge that includes [patch 57](patches/57-near-zero-reads.patch). The switch defaults to off, and the Finder launcher does not set it. It takes the place of `DXMT_LAB_RECORDS`.

D3D12 returns zero for a structured read past the end of a view. Grouped reads get that zero by swapping the pointer for one to a zero row in the descriptor heap. The pointer then differs per pixel, and Metal has to carry and add 64 bits for each record. With this switch the driver keeps 2,048 zero bytes behind every buffer resource and writes the distance to them into the view. An invalid index becomes that distance. The base pointer stays the same for the whole draw, and the check costs one 32-bit comparison and select. Fields at an offset known only at run time use the same check for each word.

The zeros are outside the resource. A committed buffer gets a longer allocation, with the zeros in its last 2,048 bytes. A 256-byte buffer then takes 2,304 bytes, one of 16 KiB takes 32 KiB and one of 64 KiB takes 80 KiB. A heap that accepts buffers gets one extra 16 KiB page, which no resource can be placed on. `GetDesc`, views, copies and clears keep the requested size. Creation fails with a message in the log if the zeros cannot be allocated, or if a buffer or heap reaches 16 GiB, the range of the 32-bit index. A view that is empty or misaligned, or that starts past the zeros, becomes a null view. The last two are logged.

The driver sends every store that misses its view to the null address, so a read there can return what another queue has just dropped. With the switch, reads start from the third word of the view instead of the first. A live view has its own pointer there too. A null view has the address of 2,048 zero bytes at the end of its descriptor heap, which nothing writes to. The driver sets that address again when it copies the view to another heap. No writable view may hold it, null or not, because a shader changes the counter of a writable view through the third word. The first word of a null view stays null, as it does without the switch, so nothing changes for null textures and raw loads. Other stages, byte-address buffers and raw loads still read null views at the null address, with and without the switch. So do pixel shaders without the switch if the offset of the field is known only at run time.

With the switch on, a slot of a visible heap holds these four words. *Left over* means what the slot held before.

| Slot | First | Second | Third | Fourth |
| --- | --- | --- | --- | --- |
| Structured or raw buffer, readable | address | bytes | address | distance to the zeros |
| The same, empty or misaligned or past the zeros | 0 | 0 | zeros of the heap | 0 |
| Null view for reading, of any dimension | 0 | 0 | zeros of the heap | 0 |
| Structured or raw buffer, writable | address | bytes | address of the counter, or 0 | left over |
| Texture or typed buffer, writable | handle | size | 0 | left over |
| Null view for writing, of any dimension | 0 | 0 | 0 | 0 |
| Texture or typed buffer, readable | handle | size | left over | left over |
| Constant buffer, null or not | address or 0 | bytes or 0 | left over | left over |
| Copy of a slot that was never written | as in the source | as in the source | zeros of the heap | as in the source |

Acceleration structures arrive as null views for reading. Samplers have a heap of their own, without zeros. D3D12 does not allow a shader to use a slot that was never written. Its copy still gets the zeros, so that a stray read returns zero as it does without the switch.

The switch also adds bounds checks. D3D12 drops a write or an atomic past the end of a view in a descriptor table. The original translator checks shader model 5 stores, but not atomics of either shader format or the raw stores that shader model 6.2 and later uses for structured buffers too. Without a check, a valid program could overwrite the zeros. With the switch on, atomics and raw stores are checked in pixel, vertex, geometry and compute shaders, and their byte offsets of 2 GiB or more no longer count as negative. Reads change only in pixel shaders.

Shader model 6.2 and later reads records with raw loads. The original translator does not check those, so there is nothing for the switch to save, and a read past the end of a view returns whatever lies there. The switch leaves these loads as they are, because a read cannot harm the zeros. A check would return zero, but even one check per record cost 2.1% to 2.8% in `overlap`, and one per component 75% to 97%. A null view returned zero in every stage tested.

An invalid program can still reach the zeros through a root descriptor, which has no bounds, or through a mapped pointer that runs far past the end of a buffer. Out-of-range reads of that buffer would then return its data instead of zero. On Windows a small overrun is harmless because buffers occupy whole 64 KiB blocks. Here the gap that rounding leaves in front of the zeros absorbs it. Two kinds of buffer have no gap: up to 14 KiB, a size that is a multiple of 256 bytes, and above that, a size 2,048 bytes short of a multiple of 16 KiB.

`rows` compares the reads with a CPU reference. One variant puts the row more than 8 GiB away and marks it, to show that the index is not sign-extended. The `forward` fixtures shade a larger material with 144-byte and 160-byte records, and `forward-dynamic` adds offsets that vary. The five `overlap` and `forward` fixtures of shader model 6.0 each matched all 319,389,696 words. The two of 6.2, `overlap-raw` and `forward-raw`, compile to the same bytes with the switch on and off. The [D3D12 cases](RUN.md) try to dirty the zeros through aliasing, stores, atomics, clears and other queues. The driver compiles no tessellation shaders, so the checks in those stages have not run.

On one M5 Pro, three runs of 20 paired blocks gave these median GPU savings per submission over grouped reads. All rows use the 3% cutoff.

| Fixture | Layers | Normal math | Strict math |
| --- | ---: | ---: | ---: |
| `overlap`, full screen | 16 | 0.612 of 7.464 ms | 0.698 of 8.346 ms |
| `overlap`, sprites | 16 | 0.803 of 10.665 ms | 0.941 of 11.877 ms |
| `overlap`, small triangles | 16 | 0.239 of 3.393 ms | 0.273 of 3.738 ms |
| `forward`, full screen | 4 | 0.223 of 4.181 ms | 0.222 of 6.220 ms |
| `forward`, sprites | 4 | 0.298 of 5.668 ms | 0.290 of 8.511 ms |
| `forward-dynamic`, full screen | 4 | 0.311 of 4.354 ms | not measured |
| `forward-dynamic`, sprites | 4 | 0.418 of 5.933 ms | not measured |

`overlap` sprites at a 60% cutoff saved under 1%. The material with 48-byte records saved 0.177 of 5.139 ms at full coverage. The materials with shorter records (`near-short`, `near-loop`) did not change measurably. These are synthetic GPU timings and do not predict a frame rate.

## Share structured record addresses in 0.9.0

The grouped reader now handles scalar and nonadjacent fields. Adjacent fields can share a bounds check and base address even when loaded in separate instructions. The translator keeps the requested word order, skips unused lanes and starts a fresh group when a load would run past the eight-word zero row. This keeps large invalid indices from wrapping back to the start of a view. Failed heap allocations return an error before the driver writes the zero row.

Run the native suite to check sparse reads against a CPU reference, including out-of-range indices and explicit null views. The `records` fixtures also exercise 32-byte and 48-byte materials, including a field crossing a group boundary. The original reader returned 60,690 unexpected pixels on the sparse probe. The new path matched all 1,925,616 reference pixels. On an M5 Pro the full-coverage material saved 0.78 ms per draw under normal math. The strict-math version showed no clear gain.

## Expand bounded pixel loops in 0.9.2

Set `DXMT_LAB_PIXEL_LOOPS=1` in the lab process with a matching source build. Both this switch and grouped reads default to off. The translator considers one loop in a DXIL pixel shader with no unordered access views. It requires a single block, a known upper bound of 9 to 64 iterations, at least two 2D samples with an explicit level, and no writes, atomics or derivative-dependent sampling in the loop. It skips loops with existing metadata. The size limits are 640 instructions for the loop body and 8,000 for the input function.

The compiler exposes up to ten iterations to Metal at once and always keeps the factor below the proven maximum. LLVM 15 can remove the loop completely when those numbers match. Full expansion changed packed colors on the M5 Pro at bounds of eight, nine and eleven. Leave the switch off in older builds. Partial expansion keeps conditional exits where needed and never generates a separate remainder loop. Larger functions cost more to compile and can increase register pressure, especially when few pixels reach the end.

The native `loop` and `loop-strict` fixtures use grouped reads in both passes and vary only loop expansion. The harness checks every iteration count from 4 to 11 on three discard masks and two packed targets. `loop-eight` requires byte-identical compiler output, `loop-nine` exercises the first legal factor, and `loop-varying` changes the trip count across pixels. Timing uses seven iterations. On one M5 Pro, full coverage saved a median 0.87 ms per draw, or 0.44 ms in strict math. The heavy-discard strict case lost 0.09 ms. These are synthetic GPU timings. Measuring application frame time requires a separate run.

Fixed counts and counts known to be multiples of an integer greater than one can make LLVM remove intermediate exits. The compiler skips both before changing the function. The native `loop-fixed` and `loop-even` cases require byte-identical compiler output with expansion enabled or disabled.

## Share structured-buffer bounds checks in 0.7.0

Set `DXMT_LAB_BUFFER_GROUPS=1` in a lab process with a matching source-built bridge. A pixel shader can now check a whole field once before reading two, three or four consecutive words. It checks the element index before multiplying by stride so a large index cannot wrap back into the first row. Keeping the original scalar reads preserved the output of a shader that showed small rounding differences with explicit vector loads.

The driver reserves 32 bytes of zeros at the end of each shader-visible resource heap. Its address travels in a spare descriptor word. Copying a descriptor points it at the destination heap's row. An empty view or an index beyond the last complete structure selects that row. The translator requires a flag from the new driver. Both halves default to the original path.

This applies to DXIL pixel shaders reading structured SRVs in descriptor tables. Status queries, dynamic field offsets, root descriptors, raw buffers and UAVs keep their existing translation. The underlying driver still uses 32-bit view sizes and offsets.

On one M5 Pro, a synthetic 3016 × 1702 material with 33 texture samples took 5.90 ms with the original translation and 4.87 ms with the new one. All 30,799,392 output comparisons across both targets and three discard masks matched. A second shader with a dynamic loop showed no consistent gain. These numbers measure offscreen GPU work only. See [the probe instructions](RUN.md) for the D3D12 checks.

## Texture-aware vertex scheduling in 0.13.0

On a direct queue with `DXMT_LAB_LEAD=1`, set `DXMT_LAB_TEXTURE_LEAD=1` to let a vertex shader read independent textures while earlier draws finish shading pixels. Set it to `abba` to alternate off, on, on, off in blocks of 240 presents. The default is off. Pixels still wait for every earlier attachment write.

The shader converter identifies up to 16 texture descriptors per vertex shader. Each draw records table positions and checks the root layout against the shader's compiled slot. Each submission resolves the current descriptors against all color, depth and stencil writes since the last possible buffer writer. All views of one allocation conflict. All textures placed on one heap conflict with each other. Missing information, exhausted tracking capacity or a single dependent draw keeps the whole group behind the ordinary fence. A resolve ends the overlap chain. An aliasing, UAV or split barrier ends the open render pass.

With `DXMT_LAB_HEAP_LEAD=1`, eligible mixed heaps also track every 64 KiB page touched by buffer placements. A texture output can keep the chain open if its entire Metal allocation is clear of those pages. Releasing a buffer never clears its history. Shared heaps and unknown or invalid placements stay conservative. The bridge reports 32-bit placement sizes, so mixed heaps rounded to 4 GiB or more cannot use this shortcut.

With `DXMT_LAB_FRAMES=1`, each `LABTEXTUREWINDOW` reports the ending present ticket, current policy and count of texture-dependent vertex stages started early in the last 60 presents. With `DXMT_LAB_TIMING=1` instead, `LABTEXTURES` reports the count for the short probe. See [the four replay probes](RUN.md).

At a stationary Clearfell checkpoint on M5 Pro at 3016 × 1702 with both helpers, the final build displayed 70.11 FPS with this switch off and 72.52 with it on. The difference was 0.47 ms per frame across seven complete ABBA cycles, 2,520 display intervals per policy. One of eight cycles had a block with 179 intervals. Including the incomplete cycle gave 70.04 and 72.30 FPS. An earlier prototype on the same map gave 67.09 and 67.70 FPS over six cycles. Treat the size of the gain as scene and run dependent.

Both arms used concurrent compute, joined draws, native color, wide filter grids, grouped buffer reads, vertex overlap and heap tracking. The queue encoded 124 render passes per frame. Early buffer-only starts rose from 60 to 96 and early texture starts from zero to two. The comparison uses Metal display timestamps for tickets 4,800–12,480. Some command-buffer timings were invalid and none were used to estimate FPS.

To reproduce, use a single session with `DXMT_LAB_PRESENT=1`, `DXMT_LAB_FRAMES=1` and `DXMT_LAB_TEXTURE_LEAD=abba`. Select a range wholly in the same gameplay scene. The reader skips 60 settling intervals per 240-present block. It reports a paired result for complete cycles and a second result counting partial display intervals when a marker count falls short.

```sh
python3 labs/dxmt/present.py "$log" --start 4800 --cycles 8
```

## Geometry across placed textures in 0.11.0

With vertex overlap enabled, add `DXMT_LAB_HEAP_LEAD=1` to extend it to local default heaps that have only ever held textures. Use `abba` to alternate in 240-present blocks. The default is off. The fragment stage still waits for the previous render target writes.

Each eligible heap has a lifetime flag. Placing a buffer anywhere in the heap sets the flag permanently, even if the buffer is released immediately. Each submission checks all attachment flags again before choosing a vertex wait. Shared heaps, missing flags and placement on a heap that has held buffers keep the conservative wait.

The `lead-heaps` probe places three targets together, records a batch and runs it twice. Between runs it creates and releases a buffer in unused space on the same heap. Only the first batch may start its 15 buffer-dependent draws early. The probe checks that total alongside 48 independent starts, 24 clears and 8,810,064 output pixels.

## Overlap vertex and fragment work in 0.6.0

With the source-built bridge, set `DXMT_LAB_LEAD=1` in a lab process on Apple GPU family 9 or newer. The direct queue can start geometry while an earlier pass finishes shading. It still waits for the previous fragment signal before shading the new pixels. The option defaults to off. The value `abba` alternates it in 240-present blocks.

The translator classifies every draw in a render encoder before selecting the wait. A non-indexed draw that uses only generated vertex IDs can start independently. A draw with buffer inputs must wait for the last possible buffer writer. The queue keeps that signal separate only while it can prove the intervening writes target dedicated textures. A vertex texture read, an unclassified pipeline, a writable shader resource, an indirect prepass or a visibility query keeps the normal wait. If two streams share GPU tiles, the most restrictive draw determines the wait for the entire encoder. The proof ends at the submission boundary.

A prototype in Clearfell on an M5 Pro at 3016 × 1702 moved 37 of 124 render encoders per frame onto the earlier path. Metal displayed 63.07 FPS with the original waits and 65.46 FPS with the new waits, a difference of 0.58 ms per frame. The same launch kept render-pass sharing, concurrent compute and small tiles on. A separate shader experiment ran equally often on each side. We measured 16 blocks from presents 3,840 through 7,680, excluding the first 60 of each 240 and requiring 180 consecutive displayed intervals. An earlier 16-block window showed a 0.44 ms difference. These are display timings from one scene. The queue reported invalid GPU timestamps in these bins, so we excluded GPU durations. A later interruption was outside both windows.

## Medium filters in 0.12.0

`DXMT_LAB_DISTRIBUTE=wide` extends the small-filter policy to grids with up to 96 default tiles on Apple GPU family 9 or newer. For a 377 × 212 pass this gives the GPU 336 work units instead of 84. The image still contains 79,924 pixels. Depth, multisampling, array targets and other ineligible passes retain the driver default.

To measure only the extension, use `wide-abba`. Every 240 presents the queue selects the original limit or the wider limit in an A, B, B, A sequence. The small filters stay enabled on both arms. The original `1` and `abba` choices keep the 32-tile limit. An unset variable keeps automatic Metal tiles for every pass.

In one stationary Clearfell run at 3016 × 1702 on an M5 Pro, the median fragment time of one 377 × 212 filter fell from 0.359 to 0.232 ms. Whole-frame performance moved less. The original grid displayed 70.68 FPS and the extended grid displayed 70.90 FPS. The comparison used eight 180-frame intervals per policy, skipping the first 60 frames of each 240-frame block after 3,840 warmup frames. These are prototype observations from one view. The wider grid remains optional.

## Small filters in 0.5.0

In a lab process with the source-built bridge, set `DXMT_LAB_DISTRIBUTE=1` to split some small render targets into 16 × 16 Metal tiles on Apple GPU family 9 and newer. This changes how the GPU divides the existing pixels among cores. It leaves the image size, shader math, samples and effects intact.

The policy counts how many 32 × 32 tiles cover a target. It chooses smaller tiles for a two-dimensional grid with at most 32 tiles and at least two along each axis. A 188 × 106 filter then has 84 work units instead of 24. It requires a direct queue, one single-sample color target, known shader outputs, and no depth, stencil, array, resolve, query or indirect prepass. Larger passes use the Metal default. The policy defaults to off. Use `abba` in place of `1` to alternate the policy in 240-present blocks.

On an M5 Pro in Clearfell at 3016 × 1702, the instrumented build displayed 60.55 FPS with the default tile size and 62.87 with this policy. That saved 0.61 ms per displayed frame. The two arms alternated in the same launch for 16 blocks after 3,840 presents. All blocks had 180 consecutive display intervals after excluding the first 60. Both used concurrent dispatch, render-pass sharing and native color layouts. A separate compiler experiment was balanced across both arms and had no measurable effect. These figures describe this scene and cannot be added to figures from other sessions.

## Keep adjacent draws on the GPU tiles in 0.4.0

Set `DXMT_LAB_TILES=1` with the matching source-built bridge to let consecutive draws share a Metal render encoder. Across command lists in the same submission, the queue checks that the views, sizes, load and store actions, and attachment transitions agree. It replays both streams without rewriting either list. This can avoid writing the image out to memory and immediately fetching it again.

The shader compiler positively identifies vertex and pixel shaders that declare no writable resources. Unknown shader metadata, generated draws, occlusion queries, aliases and intervening operations block sharing. `LABTILES` reports the number of joins when timing is on. Frame summaries also report their total target area in pixels, counted once per join regardless of attachment count.

An independent `DXMT_LAB_COLOR=1` experiment allows Metal to use its native color layout for selected committed render targets. Formats that need arbitrary view reinterpretation and targets with unordered access keep their original usage flags. The [fully typed casting rules](https://microsoft.github.io/DirectX-Specs/d3d/RelaxedCasting.html) allow integer views of normalized R8 and RGBA8 textures, so those formats retain [Metal pixel format views](https://developer.apple.com/documentation/metal/mtltextureusage/pixelformatview). Packed `R11G11B10_FLOAT` also keeps those flags here. Removing pixel format views changed NaN payloads during a raw copy on the M5 Pro, even without a shader write. A [separate option](#compressed-hdr-targets) handles that case. Both experiments default to off.

## Concurrent dispatch in 0.3.0

Set `DXMT_LAB_COMPUTE=1` in an isolated test process to let the GPU schedule independent dispatches together on a direct queue. A resource barrier ends the group. Each such boundary orders both buffers and textures. The queue keeps its original inter-encoder fences. Generated and indirect commands keep the entire encoder serial. The default remains serial.

`DXMT_LAB_COMPUTE=abba` alternates serial and parallel policies in 240-present blocks on the same queue, in A B B A order. Both arms include the same explicit barriers. With `DXMT_LAB_FRAMES=1`, each `LABWINDOW` record gives the number of previous presents and the selected policy (0 serial, 1 parallel). This is a queue policy. It does not imply that every encoder can run concurrently.

In one stationary 3016 × 1702 Clearfell session, the instrumented development build displayed 59.17 FPS serial and 62.59 FPS parallel. The sample covered four complete cycles starting after 2,880 presents. We measured the last 180 display intervals per block using Metal presentation timestamps. All 16 blocks had complete display counts. The first 60 intervals of each block excluded the policy change and GPU counter sampling. These figures describe this scene only. They do not measure combat performance or a different renderer.

## Render pass changes in 0.2.0

When a full clear immediately precedes a draw to the same attachment, the driver can ask Metal to clear the tiles at the start of the draw. This avoids a separate encoder, store and reload. It checks views, depth and stencil aspects, size, barriers and prepasses when closing each command list. It preserves the original recorded objects for allocator cleanup and repeated execution.

The driver now captures render target and depth views at bind time. Reusing a descriptor slot can no longer redirect an earlier binding. Rebinding an identical set can continue a compatible pass. For an isolated driver comparison, set `DXMT_LAB_NO_FOLD=1` or `DXMT_LAB_NO_REBIND=1` in the test process before device creation. The standard runner uses both optimizations and checks the encoder counts.

## What the measurements mean

- The draw probe compares every pixel of a 3016 × 1702 target. The pass probe separates full clears, repeated bindings, disjoint strips and a single draw. The compute probes compare four channels per pixel across three threadgroup shapes.
- The switch probe checks a shader that has multiple edges from one block into a join. The compiler must retain one incoming value per edge. The runner rejects this case on the original v0.81 bridge.
- `DXMT_LAB_TIMING=1` records up to 4,096 command buffers per queue during short probes. The transcript includes encoder counts and GPU timestamps. The runner rejects missing or incomplete batches.
- `DXMT_LAB_FRAMES=1` reports totals per 60 presents on the presenting queue. `LABFRAME` fields are presents, buffers, render encoders, compute encoders, blit encoders, standalone clears, GPU interval union in ns, present buffer time in ns, first start, last end, invalid samples, merged clears, total clear pixels, merged clear pixels and repeated bindings. Version 0.5.0 appends the cumulative present count, concurrent policy, actual concurrent encoder count, small-tile policy and actual small-tile pass count. Version 0.6.0 appends the vertex scheduling policy and the counts of independent and buffer-only starts. With short buffer timing enabled, `LABLEAD` reports the same two counts per queue. `LABWINDOW` now runs on the same completion thread. Standalone clears also count as render encoders. Pixel counts describe attachment areas. They cannot predict physical memory traffic. Discard invalid GPU timing bins. Never sum times across overlapping queues.
- `DXMT_LAB_PRESENT=1` reports when Metal actually displays or drops a drawable. This is independent of command completion. The probe does not capture any images.

## Scope

The lab includes a reusable command allocator, queue ordering fixes, a subset of newer device and resource interfaces, and shader translation changes. Unsupported features such as tessellation and protected resource sessions remain unavailable. A passing synthetic result does not establish game compatibility or a gameplay frame rate.

In separate local runs at the Clearfell checkpoint with 3016 × 1702 output, the driver went from 218 render encoders to 136 per frame. It merged 82 of 88 clear passes and saw no repeated bindings. The display measured 47.45 then 50.04 FPS over 569 and 500 intervals with the map closed. With the map open it measured 41.62 then 51.74 FPS over 249 and 465 intervals. The second difference is especially sensitive to changes in system load. These observations do not isolate the speedup from the patch or establish a win over the Apple renderer. The Apple launcher is independent of these changes.

Keep game binaries, shader caches, login information and personal profiles out of this repository.
