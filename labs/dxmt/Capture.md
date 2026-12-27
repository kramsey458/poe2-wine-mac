# Record what a fight costs

Use this when the game runs well while you stand still and slows down in combat. One launch records which GPU passes grow, and by how much. The recording holds numbers only: sizes, formats, counts, shader hashes and times. It contains no images, input, names or account data. Nothing is uploaded.

[Patch 58](patches/58-pass-capture.patch) adds the recorder. It is off unless you use the commands below, and it applies to one launch at a time. It changes no resolution, effect, filter or frame limit.

## Before you start

- Close the game and its patcher.
- Follow the [Finder guide](Desk.md) once if you have never used this lab. You need its prepared `DXMTInputs` folder.
- Keep at least 4 GiB free. A recording stops adding passes at 1 GiB.
- Use your usual display settings, map and effects. Leave other heavy programs closed.

## Build and check

Run these from the top of this checkout. `refresh` rebuilds the driver inside your existing lab profile. It leaves the game files, settings and sign-in alone.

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

Make two recordings of the same area. Open your companion tools as usual both times, and keep the same display and timing settings.

**First recording**

```sh
./DXMT.command capture
```

Play for about three minutes. Note the time on the clock at each change.

1. Enter an area with monsters. Stand still in a cleared spot for **45 seconds**.
2. Fight as you normally would for **90 seconds**. Stay in the same area, near the same spot if you can. Bigger packs give a clearer answer.
3. Stand still again for **30 seconds**.
4. Close the game normally from its own menu. Keep the Terminal window open until it prints **Pass capture** and a path.

**Second recording**

```sh
./DXMT.command capture --early-handoff
```

Repeat the same steps in the same area. This option changes when macOS receives each finished frame. It is read at launch, so the game has to be started again. If Terminal reports `unrecognized arguments: --early-handoff`, this checkout does not include the option. The game has not started, and the first recording is still useful on its own.

If the game crashes or you have to force it closed, the file still holds everything up to the last second or so.

## Read the result

Run this once for each recording. Use its printed path and replace the times with your own.

```sh
python3 -IB labs/dxmt/passes.py "/path/to/Logs/Passes-….bin" \
  --log "/path/to/Logs/Game.log" \
  --quiet 21:04:10-21:04:50 --combat 21:05:00-21:06:25
```

Without the two time ranges, the reader compares the quietest and busiest 30% of the seconds it finds. Add `--json result.json` to save every number.

| Section | What it tells you |
| --- | --- |
| **Presents** and **Losses** | How much was recorded. Treat a result with many losses as incomplete. |
| **Intervals** | The time between displayed frames: median, p95, p99, gaps past 25, 50 and 100 ms, and time past 20 ms per minute. **Observed** is the share of the period those numbers cover. |
| **GPU end to display** | How long a finished frame waited before it appeared, for the quiet part and the fight. See below. |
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

### Did macOS hold finished frames back?

When another window or an overlay sits on top of the game, macOS combines them itself, and under Rosetta it can hold each finished frame first. Compare **GPU end to display** between the two recordings.

A [small test program](README.md#early-frame-handoff) showed about 5, 8 and 16 to 18 ms at p10, p50 and p90 when frames were held, and about 2, 2.6 and 3.5 to 4 ms with early handoff. The reader reports the share of frames past 4.5 ms, which lies between the two.

- If the first recording is high and the second is clearly lower, frames were being held and the option helps.
- If both are alike, this was not the cause. Waiting for the display's next refresh also raises these numbers, and so does **Smooth** timing. A high share in one recording proves nothing alone.

## Go back

`capture` never becomes your default. The next normal start has the recorder and early handoff off.

```sh
./DXMT.command start
```

To return to the driver you had before `refresh`, run `./DXMT.command restore`, then start the game from the checkout that matches that driver. Recordings stay in the profile's `Logs` folder until you delete them.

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

These checks use invented scenes and need no game. The first is CPU only. The others use the GPU, and the last two need a new folder for a private Wine prefix.

```sh
python3 -IB labs/dxmt/PassCheck.py
python3 -IB labs/dxmt/tests/check58.py /path/to/patched/src
python3 -IB labs/dxmt/tests/check58.py /path/to/patched/src --measure 6
python3 -IB labs/dxmt/tests/check58_wine.py setup /path/to/new-folder \
  --engine grid-wine/engine --build /path/to/driver-build
python3 -IB labs/dxmt/tests/check58_wine.py check /path/to/new-folder
```
