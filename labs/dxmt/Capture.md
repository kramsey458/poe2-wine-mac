# Record what a fight costs

Use this when the game runs well while you stand still and slows down in combat. One launch records which GPU passes grow, and by how much. The recording holds numbers only: sizes, formats, counts, shader hashes and times. It contains no images, input, names or account data. Nothing is uploaded.

[Patch 58](patches/58-pass-capture.patch) adds the recorder. It is off unless you use the commands below, and it applies to one launch at a time. It changes no resolution, effect, filter or frame limit.

## Before you start

- Close the game and its patcher.
- Follow the [Finder guide](Desk.md) once if you have never used this lab. You need its prepared `DXMTInputs` folder.
- Keep at least 4 GiB free. A recording stops adding passes at 1 GiB.
- Use your usual display settings, map and effects.

## Build and check

Run these from the top of this checkout. `refresh` rebuilds the driver inside your existing lab profile. It leaves the game files, settings and sign-in alone. Use the `DXMTInputs` folder your profile was built with. If the Wine build in it has changed since, the refresh stops and your current driver stays in place.

```sh
./DXMT.command refresh --inputs "$HOME/DXMTInputs"
./DXMT.command check
```

If you have no lab profile from version 0.17 or later, build a new one instead. It copies the game into a separate profile, and the game may ask you to sign in. Add `--grid-76` if you normally play on the 76/47 display option.

```sh
./DXMT.command bundle --inputs "$HOME/DXMTInputs" --game "/path/to/your/installed/client"
./DXMT.command check
```

## Record

Play as you normally do.

```sh
./DXMT.command capture
```

Play for about three minutes. Fight as usual for most of it, and stand still in a cleared spot for at least 45 seconds. Close the game from its own menu. Keep the Terminal window open until it prints **Pass capture** with a path and **Recorded with** and the options.

If the game crashes or you have to force it closed, the file still holds everything up to the last second or so.

## Read the result

**See which passes make one fight expensive**

```sh
python3 -IB labs/dxmt/passes.py "/path/to/Logs/Passes-….bin"
```

Use the path printed after the recording. If you noted the time on the clock, give the two parts yourself with `--quiet 21:04:10-21:04:50 --combat 21:05:00-21:06:25`. Add `--json result.json` to save every number.

**Compare the last two recordings**

```sh
./DXMT.command compare
```

This prints the options of each recording, then its quiet part and its fight side by side: GPU time, draws, passes, displayed intervals and long gaps. Below that it lists the passes whose cost changed most between the two fights. The reader picks the quietest and busiest 30% of the seconds it finds. Add `--last 3` for three recordings. The first one is always the reference.

The sections of a single result:

| Section | What it tells you |
| --- | --- |
| **Options** | The driver and every switch that was on, from the launch that made this file. |
| **Presents** and **Losses** | How much was recorded. Treat a result with many losses as incomplete. |
| **Intervals** | The time between displayed frames: median, p95, p99, gaps past 25, 50 and 100 ms, and time past 20 ms per minute. **Observed** is the share of the period those numbers cover. |
| **GPU end to display** | How long a finished frame waited before it appeared, for the quiet part and the fight. |
| **Copy**, **targets** and **fence waits** | Copies that involve a render target, which targets live in a heap, and waits for a value that nobody had promised yet. |
| **Growth** | The passes that got more expensive, largest first. |
| **Shaders** | Which shaders are drawn more often. These are counts, not costs. |
| **Heaviest frames** | The 60 frames with the most GPU time, and which passes were above the quiet average. |

Each growth row splits its change into four parts that add up exactly.

- **passes**: the game ran this kind of pass more often.
- **pixels**: each pass covered a larger image.
- **draws**: each pass contained more draws.
- **per draw**: the same number of draws and pixels took longer. Expensive shaders, overlapping effects or a lower GPU clock can all cause this. If passes that should not change rise by the same proportion, suspect the clock.

Passes are matched by format, size, load and store actions and shaders, never by their position in the frame. A new effect at the start of a frame does not shift everything after it.

Two fights are never the same, so a difference in total GPU time between recordings is not the effect of an option.

## Go back

`capture` never becomes your default. The next normal start has the recorder and every option on this page off.

```sh
./DXMT.command start
```

To return to the driver you had before `refresh`, run `./DXMT.command restore`, then start the game from the checkout that matches that driver. Recordings stay in the profile's `Logs` folder until you delete them.

## Name the cause of a freeze

The same recording names what every gap over 25 ms waited for. [Patch 61](patches/61-stall-causes.patch) writes a second small file next to the first, printed as **Stall record**.

```sh
python3 -IB labs/dxmt/freezes.py "/path/to/Logs/Stalls-….bin" --fight 60-150 --scene 10-20,200-215
```

The ranges are seconds from the first frame. Without them the reader guesses fights from GPU load and scene changes from loading, and says so. The pass report above also shows the cause next to each long gap.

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

Outside the launcher, set `DXMT_LAB_STALLS` to the absolute path of a new file and `DXMT_LAB_HITCHES=all`.

## Optional: early frame handoff

`./DXMT.command capture --early-handoff` changes when macOS receives each finished frame. When another window sits on top of the game under Rosetta, macOS can hold finished frames first, and this avoids the wait. Compare **GPU end to display** with a recording made without it. A [small test program](README.md#early-frame-handoff) showed about 5, 8 and 16 to 18 ms at p10, p50 and p90 when frames were held, and about 2, 2.6 and 3.5 to 4 ms with early handoff. Waiting for the display's next refresh and **Smooth** timing raise these numbers too, so a high value in one recording proves nothing alone.

## What it records

Every displayed frame gets a short record with its ticket, GPU time, encode time, display time and totals. Encode time is the time command buffers were open on the CPU, including any wait for a free drawable. Pass details are kept for one frame in seven and for every frame that takes 20 ms or more of GPU time, or that follows the previous one by 20 ms or more. The choice happens after the frame is finished, so it never holds one back. Averages use only the one-in-seven sample. Slow frames would bias them.

Each pass stores its size, every color and depth format, sample count, load and store actions, whether each target is placed in a heap, draws, instances, vertices, blended and depth-writing draws, pipelines, and the start and end of its vertex, fragment or compute stage.

Storage is fixed and allocated at launch. A background worker writes finished frames. If it falls behind, frames are skipped and counted, and the game keeps running.

Set `DXMT_LAB_PASSES` to the absolute path of a new file and `DXMT_LAB_HITCHES=all` to use the recorder outside the launcher. `DXMT_LAB_PASSES_RULE="7,20000,1024,0"` sets the sample rate, the slow frame limit in microseconds, the size limit in MiB, and an optional block length. A block length pauses the recorder in alternating groups of frames so that the reader can compare it against itself in the same scene.

## Cost and limits

Measured on an M5 Pro with an invented scene of 125 passes and 1,744 draws, through the real Metal bridge. The recorder alternated between off and on inside one process. The table shows the median change across cycles, then the lowest and highest cycle.

| Per frame | Off | Change, unpaced (6 cycles, 996 frames each) | Change, paced to the display (5 cycles, 830 frames each) |
| --- | --- | --- | --- |
| GPU time | 7.9 ms | −0.03 ms (−0.15 to +0.03) | +0.04 ms (−0.05 to +0.12) |
| Encoding | 1.2 to 1.3 ms | +0.08 ms (+0.06 to +0.10) | +0.07 ms (+0.05 to +0.12) |
| CPU time of the whole process | 4.3 ms | +0.27 ms (+0.19 to +0.38) | +0.15 ms (+0.10 to +0.50) |
| Display interval, median, p95 and p99 | equal | equal | 8.33 ms in both |

The GPU change is smaller than the scatter between cycles. Encoding costs about 5% more in this scene.

A second scene ran through DX12 and Wine with 125 passes and 1,797 draws, limited by the GPU at about 16.9 ms a frame. Four launches with recording took 0.02 ms longer per frame than four launches without. Submission took 0.10 to 0.16 ms longer.

These are fixture results. The cost inside the game has not been measured, and the block option above can check it in place.

A frame with details takes about 21 KB. Ten minutes at 60 FPS fits in the limit even if every frame is slow.

- Metal reports times only at the edges of a stage on this GPU. A single draw cannot be timed, so **per draw** is an average over a pass.
- When two stages run at the same moment, the reader gives each half of that moment. Row totals therefore match the GPU time. How a shared moment is divided is an assumption.
- Counts for indirect draws exclude the vertices and instances, which exist only in GPU memory.
- The numbers describe the presenting queue. Work on other queues has its own total.
- Discards and aliasing barriers never reach Metal. The Windows side counts them, and the reader takes them from `Game.log`.

## Check the recorder

These checks use invented scenes and need no game. The first is CPU only. The recorder checks use the GPU, and the `_wine` ones need a new folder for a private Wine prefix.

```sh
python3 -IB labs/dxmt/PassCheck.py
python3 -IB labs/dxmt/tests/check58.py /path/to/patched/src
python3 -IB labs/dxmt/tests/check58.py /path/to/patched/src --measure 6
python3 -IB labs/dxmt/tests/check58_wine.py setup /path/to/new-folder \
  --engine grid-wine/engine --build /path/to/driver-build
python3 -IB labs/dxmt/tests/check58_wine.py check /path/to/new-folder
python3 -IB labs/dxmt/StallCheck.py
python3 -IB labs/dxmt/tests/check61.py /path/to/patched/src
python3 -IB labs/dxmt/tests/check61_wine.py setup /path/to/another-new-folder \
  --engine grid-wine/engine --build /path/to/driver-build
python3 -IB labs/dxmt/tests/check61_wine.py check /path/to/another-new-folder
```
