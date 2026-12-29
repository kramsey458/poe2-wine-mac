# Record freezes and what a fight costs

Three minutes of play show when the game stopped, for how long, and which GPU passes grow in a fight. The recording holds numbers only: sizes, formats, counts, shader hashes and times. It contains no images, input, names or account data. The option `pauses` adds the names of files that the game reads, without their folders. Nothing is uploaded.

You play in a throwaway copy of your installed **DXMT Preview**. Your profile, game and app are only read.

## Before you start

- Close the game, its patcher and the Kestrel launcher. Quit anything else that uses Wine.
- Use the built-in display alone, at its usual 1512 by 982 setting.
- Keep at least 25 GiB free. The game files are APFS clones and take no extra space, but a game update inside the copy would.

Run the commands from the top of this checkout. `prepare`, `switch`, `record` and `remove` accept `--dry-run`, which checks everything and shows every path without changing anything.

## Record

**1. Make the copy.** Use the folder of a finished driver build.

```sh
python3 -IB labs/dxmt/session.py prepare --build /path/to/driver-build
```

**2. Warm up.** Sign in once inside the copy. If `prepare` said that `use_wasd_to_move` was not carried over, choose your movement keys in **Options**. Then play the route you are going to record. Close the game from its own menu.

```sh
python3 -IB labs/dxmt/session.py record warm-up --option stalls
```

Do not judge this launch. macOS keeps finished shaders in a cache. Your normal install has filled one, and the copy starts with an empty one. **The first visit to each area and effect freezes in places where your normal game does not.**

**3. Record.** Play the same areas again for about three minutes.

```sh
python3 -IB labs/dxmt/session.py record fight --option stalls
```

1. Enter an area and stand still for 45 seconds.
2. Start a fight and keep going for about 90 seconds.
3. Change to one more area and stand still for a moment.
4. Close the game from its own menu. Leave Terminal open until it prints **Recorded**.

Keep the game in front while it starts. If it is not in front about a second after its first picture, it stays in a window for that launch. `record` and `report` print which one happened.

Note the clock time when you see a freeze. Do not let the Mac sleep during a recording. The recorder's clock stops then, and later clock times in the report are too early.

If the game dies while it starts, leave Terminal open. `record` ends the leftover Wine session of the copy after 30 seconds without a game.

**4. Read it.**

```sh
python3 -IB labs/dxmt/session.py report
```

This reads the newest recording. Add a name such as `warm-up` to read another one. If you noted the time, add `--quiet 21:04:10-21:04:50 --combat 21:05:00-21:06:25`.

**A smooth recording does not prove that your normal game is smooth.** You normally play under the Kestrel HUD and guide. The copy runs neither, and under Rosetta frames can arrive late only while another window covers part of the game. [Test results](README.md#early-frame-handoff). A freeze that does show up here is real.

Record the same route once more with `--option overlay`, then compare **All intervals** and the long gaps of the two reports.

```sh
python3 -IB labs/dxmt/session.py record covered --option stalls --option overlay
```

## Compare structured buffer reads

Three options change how pixel shaders read structured buffers, or report it. All are off unless you name them.

- `--option record-reads` turns on [patch 53](README.md#check-a-long-record-once).
- `--option near-zero-reads` turns on [patch 57](README.md#read-zeros-by-index-instead-of-by-pointer). It takes the place of `record-reads`.
- `--option read-log` writes one line to `Game.log` for each converted shader with such reads: `LABRECORD` for patch 53 and `LABNEAR` for patch 57. With `early-discard`, each changed shader writes `LABEARLY`, the number of new tests and the number of moved instructions. It also counts converted shaders, and `report` shows the last count. For example, `LABCONVERT shaders ps 6.0=310 6.5=12 vs 6.0=95 raw loads=48` means 310 pixel shaders of model 6.0, 12 of 6.5 and 95 vertex shaders. Neither patch speeds up shaders of model 6.2 or later. The 48 raw loads are their reads, in all stages, and patch 57 leaves them unchecked.

Each choice converts to different shaders, so macOS has to compile them again. Record the route once to warm up **for each choice**, then compare the next recordings. Use `read-log` in the warm-up only. The counts are taken in the translator, after each successful conversion. A shader that comes from the stage store is not converted, so it writes no line and is not counted. To count every shader of a route, record it with `--option stage-store-verify`, which converts them all. A shader that the game creates twice counts twice.

## Name the cause of a freeze

With `--option stalls`, `report` also lists the longest gaps and what each one waited for. [Patch 61](patches/61-stall-causes.patch) records this in a second file.

A gap is compared with the usual frames around it, and only what **grew** counts. A cause is named only if it covers at least half of the extra time. Otherwise the gap says **unexplained**, or **several** when the parts are known and none leads.

The first words say where the time went: **inside DXMT**, **outside DXMT**, **GPU**, **after the frame**, **undecided** or **unknown**. Undecided time can still be the renderer's fault, because the game's own locks and events are not recorded. The word before the cause says how strong the evidence is. For example, **via_pool** means that the presenting thread slept with its job pool, so the reader followed the thread that prepared the frame.

- Read lines that start with **NOT RECORDED** before the table.
- **hint, not a cause** means that a wait fits the number of pages read from disk.
- **Waits of 1 ms or more for the memory lock** is a list of its own. It also covers frames without a long gap.

[What each word means](RUN.md#how-a-cause-is-named).

It stutters, but there are no long gaps? [Tell slow frames, uneven starts, a waiting game and bad Wi-Fi apart](Motion.md).

## See who used the time of a freeze

Many long gaps say **outside DXMT**. `--option pauses` divides that time. It includes `stalls`, so use it instead.

```sh
python3 -IB labs/dxmt/session.py record owner --option pauses
python3 -IB labs/dxmt/pauses.py ~/PoE2Session/Logs/Stalls-owner-….bin
```

[Patch 65](patches/65-pause-owner.patch) waits until a frame is late. Until the next one it asks macOS once a millisecond what each thread is doing. It stops no thread and reads none of the game's code or memory. The parts of a freeze add up to its length.

| Line | Who that is | What can be done in the renderer |
| --- | --- | --- |
| running code | The game | Nothing |
| ~ Rosetta translating code | Rosetta, for code that ran for the first time in this launch | Nothing |
| ~ first use of memory: the game's | macOS hands out new pages, one fault for every 4 KiB under Rosetta | Nothing, unless DXMT allocated them |
| ~ first use of memory that DXMT got from Metal | DXMT's upload buffers and other shared memory | Touch it earlier on another thread, or keep and reuse it |
| ~ memory that macOS had compressed | macOS, short of memory | Use less memory |
| asleep in the kernel without a disk read | Most likely macOS, looking for a free page | Use less memory |
| ~ pages of mapped files | The game's files and the disk. The last line names the files. | Nothing |
| asleep in the kernel while the process read from disk | The game's file reads | Nothing |
| other kernel work | System calls. A read that macOS serves from its cache is one. | Depends on the call |
| asleep until another thread woke it | See the threads listed below the line | Depends on that thread |
| could run, but had no processor | Too many busy threads | Fewer or less urgent DXMT threads |

Below a wait, the report names the threads that were busy meanwhile and says whether each one stopped when the wait ended. Only then can it be what the frame waited for.

The line **this thread** says how long it ran on the fastest cores and on the others, how fast those were, and what priority macOS gives it. The last line also says whether Game Mode was on, and which mapped files gained pages or got new views.

Lines with **~** are estimates. [How they are made](RUN.md#how-the-time-of-a-freeze-is-divided).

**Do not compare the length of freezes between a launch with `pauses` and one without.** Watching costs some time itself.

## See whether the Mac was short of memory

Every `record` also writes `Memory-….txt` next to the recording, one line a second. It holds the clock time and the free, compressed and swapped memory of the whole Mac. It also counts the pages read from files, moved from and to swap, compressed and decompressed since the line before. It names no programs. `report` shows these numbers beside each pause over 50 ms.

**SHORT** means that in one of those seconds macOS moved memory to disk, reported memory pressure or compressed at least 16 MB to make room. **read back** means that memory moved to disk earlier was needed again. Many page-ins or decompressions alone are normal, so compare them with the row **usual second**.

- The recorder stores its start time in whole seconds, so a pause belongs to one of two or three lines. The table shows the worst of them.
- The numbers cover every program. A shortage in the same second is a hint, not a cause.
- If you stop `record` with Ctrl-C, the log ends and the game keeps recording. Later pauses then say **not logged**.

## Try another driver build

```sh
python3 -IB labs/dxmt/session.py switch --build /path/to/other-build
```

This replaces the five renderer modules in the copy's own Wine and nothing else. Your sign-in, settings, game files and recordings stay, and `switch` does not look at them. The build must pass the same checks as for `prepare`, and no Wine program may be running.

If `switch` is interrupted, the copy either still has the old build or `record` refuses it. Run `switch` again, with either build. `remove` also works.

The next launch may convert and compile many shaders again, so record a warm-up first. Each launch notes its build in `Game.log`. `report` prints it as **Renderer build**, and says if the copy has another one now. `switch` prints the same number for the old and the new build.

The copy's `system32` folder keeps the first build's DLLs. Wine loads the ones from its own folder instead. We read that in Wine's source and did not check it with a running game.

## Delete the copy

```sh
python3 -IB labs/dxmt/session.py remove
```

Recordings, memory and network logs, screenshots and `Game.log` move to `PoE2Recordings` in your home folder. `Game.log` can name folders on your Mac, so read it before you share it. Everything else goes, including the sign-in you saved in the copy. Your normal launcher works as before. If `prepare` or `remove` was interrupted, run `remove` again.

## What is made

| Path | Contents | After `remove` |
| --- | --- | --- |
| `~/PoE2Session` | Cloned engine with the new driver, a new Wine prefix, the cloned game and its own shader caches, recordings | Deleted |
| `poe2-session-<id>` in your macOS cache folder | Metal's shader cache for the copy | Deleted. macOS may keep an empty temporary folder of the same name. |
| `~/PoE2Recordings/<id>` | Recordings, memory and network logs, screenshots and `Game.log` | Made by `remove` and kept |
| `org.poe2-wine-mac.game.plist` and `org.winehq.wine.plist` in `~/Library/Preferences` | macOS keeps preferences by app name, so the copy cannot have its own. It may create or change these small files, as your normal launcher's Wine can. | Left alone, and named by `prepare` and `remove` |

The copy leaves out your sign-in, account and shop data, the old Windows registry and item filters. From `poe2_production_Config.ini` it takes only display settings, both sets of key bindings, sound volumes and the WASD switch. Each line must match a known section, name and plain value. `prepare` prints how many lines were carried over and left out. **Other interface settings start at the game's defaults.** Kestrel's HUD, the guide and other helpers do not run.

`session.py` refuses to continue if the game or Wine is running, a file is linked or unknown, the Preview is not release 20.22.0, or a clone fails. It never falls back to a normal copy. While it runs, the normal launcher cannot start.

## Extra settings for one launch

Add `--option NAME` to `record`. A build that does not know a setting is refused, so a recording never claims something that was off.

| Name | Effect |
| --- | --- |
| `fights2` | Everything for heavy fights at once: `near-zero-reads`, `packed-color`, `zero-alpha`, `early-discard` and `vertex-waits`. An option beside it replaces the same setting, so `--option fights2 --option vertex-waits-abba` compares one part while the others stay on. It cannot be combined with `record-reads` or the effect tiles. The first launch converts every shader again, so record a warm-up with the same options first. |
| `fights3` | `fights2` with `even-starts`, `narrow-outputs`, `quad-reuse` and `depth-first`. The same rules apply. Its shaders differ from those of `fights2`, so it needs a warm-up of its own. |
| `early-handoff` | macOS receives each frame before its GPU work ends. This avoids a wait when another window covers part of the game under Rosetta. Without `overlay` nothing covers the game in the copy, so it may change nothing there. [Test results](README.md#early-frame-handoff) |
| `overlay` | Shows a small clock above the game, like a HUD would be. Clicks go through it, it cannot take focus, and it reads no input and records nothing. It ends with the session. `record` and `report` print for how many seconds it was above the game. In four launches of the real game, it was above the full-screen game in 100 to 102 of 101 to 102 seconds and never had the focus. The game still entered full screen. |
| `network` | Asks your router for an answer about five times a second and counts packets, in a file next to the recording. The file holds no addresses. `--internet HOST` also asks a computer of your choice, and is off otherwise. [Bad Wi-Fi or slow frames](Motion.md) |
| `stage-store-verify` | Keeps converted shaders in the copy and compares them on later launches. `record` and `report` print the counts of each program that ran and what they prove. After the second launch, `hits` should be close to `lookups`, `checked` close to `hits`, and `mismatches` 0. It makes nothing faster. |
| `stage-store-reuse` | Uses the shaders that `stage-store-verify` kept and skips their conversion. Nothing is compared, so use it only after a verify launch ended with **Good.** The result shows how many were found. Missing ones are converted as usual and kept. After an update of macOS or the renderer, that is all of them. Both options let the store grow to 1024 MiB, enough for several sets of shaders. Every renderer build and every choice of shader options needs its own set. Beyond the limit, the store drops those that were not used for longest. It cannot be combined with `stage-store-verify`. |
| `stage-store-lasting` | Experiment, patch 90. Use it beside one of the two options above. Kept shaders then survive a new renderer build, as long as its shader converter is the same. They form a set of their own, so the first launch with it starts empty. Run `stage-store-verify` once after each new renderer build. [How it decides](README.md#entries-that-outlive-a-renderer-build). |
| `stalls` | Logs what each long gap waited for, in a second file next to the recording. |
| `pauses` | Does what `stalls` does, and divides each late frame into computing, kernel work, disk, waiting and no processor. [See who used the time](#see-who-used-the-time-of-a-freeze) |
| `record-reads` | Experiment, patch 53. Checks a long structured record once instead of once per 32 bytes. |
| `near-zero-reads` | Experiment, patch 57. Reads zeros by index instead of by pointer. It replaces `record-reads`, so the two cannot be combined. |
| `depth-count` | Counts what becomes of the pixels of eight effect shaders, in one frame of 101: hidden, faded or on screen. It includes `pixels`. Patch 83. [Read the numbers](#what-becomes-of-effect-pixels). |
| `early-discard` | Experiment, patch 77. Stops shading an effect pixel as soon as one factor of its alpha is certain to discard it. [What it does](README.md#discard-faded-pixels-early). Its shaders are new to macOS, so warm up first. |
| `read-log` | Writes a line to the log for each converted shader whose reads changed. Use it in a warm-up only. [How to read it](#compare-structured-buffer-reads) |
| `packed-color` | Experiment, patch 56. Lets Metal compress packed HDR targets. The layout is fixed when the game creates a target, so it cannot change within a launch. Compare separate launches. It takes slightly more memory, and much more for a target that receives raw data from a buffer. If the game makes [several partial copies](README.md#several-partial-copies) into one such target before it reads it, a few blocks can still be wrong. |
| `color-log` | Counts how often each kind of color target is attached, and the raw copies of packed ones. With `packed-color`, `record` and `report` print those copies. It writes a line to the log every 60 frames, so use it in both launches of a comparison or in neither. |
| `lead-abba` | Turns early vertex work off, on, on, off in blocks of 240 frames. It is on all the time otherwise. [Read the blocks](#compare-on-and-off-within-one-launch). |
| `fresh-pacing` | Experiment, patch 80. Starts each frame later, so that it does not wait behind the GPU. [What it does](README.md#fresh-pacing) In recordings of stalls and pauses, its wait counts as the present call itself, like the wait for a drawable. |
| `fresh-pacing-abba` | The same, turned off, on, on, off in blocks of 240 frames. It cannot be combined with `lead-abba`, which takes the same turns, or with the other options that take turns. [Read the blocks](#compare-on-and-off-within-one-launch). |
| `even-starts` | Experiment, patch 81. Keeps vertices from running far ahead at the end of a frame, so that frames do not start late in a beat. [What it does](README.md#even-starts). |
| `even-starts-abba` | The same, turned off, on, on, off in blocks of 240 frames. It cannot be combined with the other options that take turns. [Read the blocks](#compare-on-and-off-within-one-launch). |
| `even-starts-full`, `even-starts-tail` | Two other forms of the rule, [for comparison](README.md#even-starts). Use one of the four at a time. |
| `drawn-clears` | Experiment, patch 92. Lets the vertices of effects start in front of a clear that nothing draws into. [What it does](README.md#clears-that-nothing-draws-into). It needs `even-starts` and `vertex-waits` beside it, for example from `fights3`. |
| `drawn-clears-abba` | The same, turned off, on, on, off in blocks of 11 frames, so that [one fight compares both](#compare-a-shader-patch-within-one-launch). It cannot be combined with the other options that take turns. |
| `narrow-outputs` | Experiment, patch 79. Vertex shaders hand over only the numbers that the pixel shader reads. [What it does](README.md#only-the-numbers-a-pixel-shader-reads). Every shader is converted and compiled again on the first launch with it, so record a warm-up first. `record` and `report` print how many pipelines used it. |
| `shader-abba=zero-alpha`, `shader-abba=early-discard`, `shader-abba=narrow-outputs`, `shader-abba=depth-first` | Experiment, patch 82. Switches that one shader patch off, on, on, off in blocks of 11 frames, so that [one fight compares both](#compare-a-shader-patch-within-one-launch). Other options stay as they are, also `fights2`. Except for `depth-first`, you can add pixel shaders behind a colon to compare only those: `shader-abba=narrow-outputs:0123abcd,4567cdef`. It cannot be combined with the other options that take turns. Pipelines take longer to create, so record a warm-up with the same options first. Always name shaders for `narrow-outputs`. It changes most pipelines, and thousands of second versions take several hundred MB and make loading slower. |
| `depth-first` | Experiment, patch 78. One costly effect shader that writes its own depth stops where a wall is clearly in front. [What it does](README.md#the-depth-before-the-effect). It adds a second pipeline for each of its pipelines, so record a warm-up first. `record` and `report` print how many passes used it. |
| `quad-reuse` | Experiment, patch 84. Shaders for quads without indices run four times for each quad instead of six, where the corners provably repeat. [What it does](README.md#quads-without-indices). Vertex shaders are converted again on the first launch with it, so record a warm-up first. `record` and `report` print how many draws took part. |
| `quad-reuse-abba` | The same, turned off, on, on, off in blocks of 11 frames. It cannot be combined with the other options that take turns. |
| `steady-headroom` | Experiment, patch 85. Asks macOS for a steady brightness reserve, so that banners and the Dock disturb the pictures for less time. [What it does](README.md#steady-brightness). |
| `commit-hold` | Experiment, patch 91. Holds a frame back for up to 0.7 ms if it would reach the GPU while that runs only the last small job in front of it. [What it does](README.md#a-moment-to-avoid). It is not shown yet that pauses in play go away. `record` and `report` print how often and for how long. |
| `commit-aim` | **A test, not for playing.** It makes frames later on purpose. It hands some frames over just before the frame in front is done, in short blocks without the rule of `commit-hold` and in long ones with it. If the driver takes more memory for geometry only in the first kind, [the rule works](README.md#a-moment-to-avoid). It needs about five minutes of standing in one place, with [this program](tests/geometry_memory.c) beside the game. The program reads how much memory the driver holds. It cannot be combined with `commit-hold`. |
| `pixels` | Also counts the pixels that every shader put on screen, for [the slowest fight frames](#find-what-makes-the-worst-fight-frames-slow). Patch 68. |
| `zero-alpha` | Experiment, patch 75. Skips the light of effect pixels that have faded out completely. [What it does](README.md#effects-that-have-faded-out). With `pixels`, such pixels also disappear from the counts, so compare the pixels per instance of a shader with a launch without the option to see its share. |
| `effect-tiles` | Experiment, patches 68 and 73. Smaller GPU tiles for passes made of blended effects that only test depth. [What it does](README.md#effects-in-many-layers). It changes nothing on targets that `packed-color` compresses, so [the two cannot be combined](README.md#wrong-blocks-in-compressed-targets). |
| `effect-tiles-abba` | The same, switched on and off in halves of 12 frames, so that [one fight compares both](#compare-two-tile-sizes-in-one-fight). |
| `vertex-waits` | Experiment, patch 76. Lets vertices start in front of a clear, and wait only for the pass that wrote their textures. [What it does](README.md#vertices-behind-a-clear). |
| `vertex-waits-abba` | The same, switched on and off in halves of 12 frames, so that [one recording compares both](#compare-early-vertices-in-one-recording). It cannot be combined with `effect-tiles-abba`. |
| `wait-log` | With either of the two, explains the vertex waits of one frame in 240. [How to read it](#compare-early-vertices-in-one-recording) |
| `effect-tiles-dry` | Does everything that `effect-tiles-abba` does, except changing a tile. Any difference it shows is an error of the comparison. Use one of these three at a time. |

If a check ever finds a wrong shader, that renderer build converts everything as usual from then on. `record` and `report` warn about it.

## Read the result

- **All intervals** and **past 25 ms** show the time between displayed frames, then every long gap with its time and length, longest first.
- **Losses** counts frames the recorder skipped. Treat a result with many losses as incomplete.
- **GPU busy time** compares added GPU time with the clock. The reader warns when frames overlap, because their times then count twice.
- **Growth** lists the passes that got more expensive in the fight, split into **passes**, **pixels**, **draws** and **per draw**. The split is arithmetic. It does not name a cause.

### Find what makes the worst fight frames slow

`report` compares averages. This reads the same recording and compares a median quiet frame with fight frames near the median, the 95th and the 99th percentile of GPU time. It takes a few seconds.

```sh
python3 -IB labs/dxmt/fight.py ~/PoE2Session/Logs/Passes-….bin --timeline
python3 -IB labs/dxmt/fight.py ~/PoE2Session/Logs/Passes-….bin --quiet 20:55 --fight 70:150
```

The first command lists the launch in steps of five seconds, so that you can pick the two ranges. Without ranges, the reader picks them itself. `--other FILE` takes the quiet part from another recording.

Add `--option pixels` when you record. **Without it, nobody can tell whether effects cost more because they cover more, lie in more layers, or use a dearer shader.**

| Part | How to read it |
| --- | --- |
| Longest display intervals | In how many of them the GPU hardly rested since the frame before. macOS shows pictures in steps, so 18 ms of work can appear after 25 ms and still be the reason. If the GPU rested in most of them, or the finished picture waited longer for the display, the GPU is not the reason. Read the long gaps instead. |
| Growth table | One line per pass. The five columns **passes**, **pixels**, **draws**, **rest** and **clock** add up to its growth at p95. |
| **rest** | More layers, more covered pixels or a dearer shader. Only the next table can separate these. |
| Covered pixels | Only with `--option pixels`. A frame can miss its counts if it changes shaders very often. Up to one in five such frames is left out, and the output says how many. **layers** is how often one frame drew over the area of the pass. Several passes on the same targets add up. **ns** is the GPU time for each covered pixel. The growth at p95 is split into **more** covered pixels, **dearer** ones and the clock. Below it, the shaders whose covered pixels rose most. |
| **clock** | How much longer passes with unchanged work took. Heat, power and other programs cause this. |
| Counts explain … % | Whether a pass follows its draws, instances and vertices from frame to frame. A low value points to layers and covered pixels. |
| Most likely targets | Up to five, by growth at p95, each with an experiment and how to judge it. |

### What becomes of effect pixels

After a launch with `--option depth-count`, this shows how many pixels of the counted shaders were hidden, had faded out or arrived on screen:

```sh
python3 -IB labs/dxmt/passes.py ~/PoE2Session/Logs/Passes-….bin --fates
python3 -IB labs/dxmt/passes.py ~/PoE2Session/Logs/Passes-….bin --fates --combat 70:150
```

Each line is one shader in passes of one size. **entered** is thousands of pixels in one counted frame, and the other columns are shares of it. [What each number means](README.md#what-becomes-of-effect-pixels). A star marks a shader whose depth test runs first, so its hidden pixels are not in the table at all.

- **scene %** and **depth %** together are the most that an earlier depth test could save. The shader has already done part of its work when its own comparison drops a pixel, so the time saved is smaller.
- **alpha %** is what patches 75 and 77 work on.
- One frame in 101 is counted, so a fight of a minute at 60 FPS gives about 35 frames. Read shares from a part of at least 30 seconds.

- **INCOMPLETE** names a shader with draws that the counter cannot see, and how many pixels they put on screen. The table lacks these pixels. They come from draws that the GPU prepared, or from a pipeline that writes depth or stencil itself.

A counted frame takes longer on the GPU. The other tables leave it out. A reader from before patch 83 refuses such a recording.

### Compare early vertices in one recording

After a launch with `--option vertex-waits-abba`, this compares its two halves:

```sh
python3 -IB labs/dxmt/fight.py ~/PoE2Session/Logs/Passes-….bin --abba --waits --fight 70:150
```

It works like [the comparison of tile sizes](#compare-two-tile-sizes-in-one-fight) and finds the halves by the vertices that start in front of a clear. It names no passes, because early vertices move work from one pass to another.

If a recording shows no gain, `--option wait-log` says why. One frame in 240 then writes a `LABWAIT` line to the log for each pass with vertices that read textures:

| Field | Meaning |
| --- | --- |
| `full` | Why the vertices waited for everything. `none`: they did not. `order`: a copy, compute work or the start of a submission came before. `edge`: a special barrier. `query`: an occlusion query. `shader`: a shader that writes memory, or an unclassified one. `inputs`: more textures than the driver tracks. `unknown`: a descriptor that was never written. |
| `behind` | How many passes in front of this one the vertices ran beside. 0 means that the pass right before it wrote one of their textures. -1 means that they waited for no single pass. With `full=none` they then waited only for the last copy or compute work. |
| `textures`, `written` | Textures that the vertex shaders can read, and how many of them a pass wrote since the last copy or compute work. |
| `neighbors`, `empty`, `unknown` | Textures on the same heap as a written one, empty descriptors and unwritten ones. The first two waited for everything before patch 76. |

With `full=order` the overlap starts again at this pass, so no other wait hides behind it. `written` and `neighbors` then still describe the passes before the copy. Ignore them.

### Compare two tile sizes in one fight

Two fights are never the same, so a difference between two recordings is not the effect of an option. An option that alternates within one launch avoids this. After a launch with `--option effect-tiles-abba`, one command says what it shows:

```sh
python3 -IB labs/dxmt/verdict.py ~/PoE2Session/Logs/Passes-….bin
```

It finds the fight, lists the freezes in it, in calmer moments between its parts and up to five seconds around it, says what they waited for, says whether small tiles helped, and names what made the slow frames slow. With `--option pixels` it also says whether a pass grew because it covers more or because its pixels got dearer. If it picks the wrong part, give the seconds with `--fight 70-150`. `--plain FILE` adds a comparison of [compressed color targets](README.md#compressed-hdr-targets) with a recording that did not use them. This prints all numbers for the tiles:

```sh
python3 -IB labs/dxmt/fight.py ~/PoE2Session/Logs/Passes-….bin --abba --fight 70:150
```

- A fight changes within a second, so the driver switches every 12 frames. Each comparison uses one half with small tiles and the half next to it without.
- Which half comes first looks random. Nothing in the game can keep step with it.
- The first two frames and the last frame of each half do not count. GPU work of a frame can overlap the frame before it, so these can run beside the other half.
- **detects** is the smallest change that such a recording shows in four of five cases. If no difference is seen, a smaller one can still be there.
- Intervals can miss the truth. In 240 simulated fights without any difference, 35 showed one in some line, and in 18 of these the average did not. The command then says that the line may be chance. Record again before you believe it.
- All other passes should not change. If they do, the two halves saw different scenes or another GPU clock, and the command says so.
- A GPU with idle time lowers its clock when it has less to do. That can hide a saving between two launches. The halves are 0.2 seconds or less, so they share a clock.
- It also checks whether the frames right after a switch take longer. Half of the borders between two pairs switch nothing, and they show what is normal.

Three minutes of fighting are a good amount. The slowest frames are rare, so p99 needs a much larger change than the median. `--dry` reads a launch with `--option effect-tiles-dry`. The checks are in `python3 -IB labs/dxmt/FightCheck.py` and `python3 -IB labs/dxmt/VerdictCheck.py`.

### Compare a shader patch within one launch

Record a warm-up with the same options first, then a launch with `--option shader-abba=NAME` and one or two minutes of fighting. Then give the seconds of the fights. Several recordings of the same patch count together:

```sh
python3 -IB labs/dxmt/shader_abba.py ~/PoE2Session/Logs/Passes-NAME.bin --range 70:150 --range 200:260
```

- A frame counts from the last pixel of the frame before to its own last pixel, without waits for the CPU. Vertices that start beside the frame before would count twice otherwise, and that comes and goes without any change of the work.
- It compares all frames once, and heavy moments of 13 ms or more once more. `--heavy` sets another limit. Both versions together decide which moments are heavy, because either one alone would choose its own.
- Each comparison uses two neighbouring blocks of 11 frames. The first two frames and the last frame of a block do not count, because GPU work of the other version can run beside them. The 90 % range comes from drawing whole pairs of blocks again.
- One recording shows nothing below 0.04 ms for all frames and 0.2 ms for heavy ones. In recordings without any difference the ranges still miss zero by up to that much, because the game's own work has a rhythm. A smaller number is called **not shown**, even if its range excludes zero. If most of the chosen frames are heavy, 0.2 ms counts for all of them. Four recordings of the same patch halve both limits.
- **detects** is the smallest change that such a recording shows in four of five cases. If no difference is seen, a smaller one can still be there.
- **false labels** compares neighbouring blocks that used the same version. It must find nothing. One recording in ten shows a difference there by chance, and then the command warns.
- `--pretend` reads a recording without two versions as if it had them. That must find nothing either.
- With `zero-alpha`, `--option pixels` also counts fewer pixels in the frames with the patch.

`record` and `report` print how many pipelines got two versions and how long that took. The pass table of `report` is not divided by version. A recording holds the version of each frame, and `passes.version` reads it. The checks are in `python3 -IB labs/dxmt/ShaderAbbaCheck.py`.

## Compare on and off within one launch

Record with `--option lead-abba` and stand still in one place for at least a minute. Then give the seconds in which you stood still:

```sh
python3 -IB labs/dxmt/abba.py ~/PoE2Session/Logs/Passes-NAME.bin --range 42:98
```

It prints the GPU time and the time between displayed frames for both settings, and the change with a 95 % interval. It leaves out the first 60 frames after each switch. Each comparison uses two neighbouring blocks, and the interval comes from how much those pairs differ. The reader finds the blocks by the frame count and checks them against the recorded passes. It refuses a file in which early vertex work never changed.

We tried it on six launches without the option, all in one quiet scene, by comparing blocks that did not differ. 96 to 100 % of the intervals contained zero. Other scenes can vary more. The checks are in `python3 -IB labs/dxmt/AbbaCheck.py`.

For a launch with `--option fresh-pacing-abba`, add `--pacing`. It then compares the time from the first command of a frame to the screen, how much one frame's start and display differ from the one before, and the frame interval. This works in a fight too, if it lasts for ten blocks or about 40 seconds.

For a launch with `--option even-starts-abba`, add `--even`. It compares how much one frame's start and display differ from the one before, the time from the first command to the screen, and the GPU time. It finds the blocks by the vertices that the option held, and says in how many frames of each side they were. The option does nothing in frames without the pass that starts its rule, so choose a range that has it: 90 % or more of the frames in on blocks.

[The recorder's rules, measured cost and limits](RUN.md#pass-recorder) are in the lab notes. With a lab profile from the [Finder menu](Desk.md), `./DXMT.command capture` records one launch of that profile instead.
