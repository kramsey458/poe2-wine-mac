# Record freezes and what a fight costs

Three minutes of play show when the game stopped, for how long, and which GPU passes grow in a fight. The recording holds numbers only: sizes, formats, counts, shader hashes and times. It contains no images, input, names or account data. Nothing is uploaded.

You play in a throwaway copy of your installed **DXMT Preview**. Your profile, game and app are only read.

## Before you start

- Close the game, its patcher and the Kestrel launcher. Quit anything else that uses Wine.
- Use the built-in display alone, at its usual 1512 by 982 setting.
- Keep at least 25 GiB free. The game files are APFS clones and take no extra space, but a game update inside the copy would.

Run the commands from the top of this checkout. `prepare`, `record` and `remove` accept `--dry-run`, which checks everything and shows every path without changing anything.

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

- `--option records` turns on [patch 53](README.md#check-a-long-record-once).
- `--option near-zero` turns on [patch 57](README.md#read-zeros-by-index-instead-of-by-pointer). It takes the place of `records`.
- `--option read-log` writes one line to `Game.log` for each converted shader with such reads: `LABRECORD` for patch 53 and `LABNEAR` for patch 57. It also counts converted shaders, and `report` shows the last count. For example, `LABCONVERT shaders ps 6.0=310 6.5=12 vs 6.0=95 raw loads=48` means 310 pixel shaders of model 6.0, 12 of 6.5 and 95 vertex shaders. Neither patch speeds up shaders of model 6.2 or later. The 48 raw loads are their reads, in all stages, and patch 57 leaves them unchecked.

Each choice converts to different shaders, so macOS has to compile them again. Record the route once to warm up **for each choice**, then compare the next recordings. Use `read-log` in the warm-up only. The counts are taken in the translator, after each successful conversion. A shader that comes from the stage store is not converted, so it writes no line and is not counted. To count every shader of a route, record it with `--option stage-store-verify`, which converts them all. A shader that the game creates twice counts twice.

## See what the expensive shaders consist of

The recording names the shaders of every pass, but not what they do. `--option shader-counts` adds `Shaders-….txt`, one line for each converted shader ([patch 69](patches/69-shader-counts.patch)). The reader joins the two files.

```sh
python3 -IB labs/dxmt/session.py record shaders --option shader-counts
python3 -IB labs/dxmt/shaders.py ~/PoE2Session/Logs/Passes-shaders-….bin --range 20:60
```

It lists the most expensive passes and, for each, its shaders by their share of the pass. The share uses covered pixels if the recording has them, and draws otherwise. The shaders themselves do not change, so macOS compiles nothing again, and a shader from the stage store is counted too.

| Column | What it counts |
| --- | --- |
| math, half | Arithmetic with 32 and 16 bits, once for each component |
| div, spec | Divisions, and functions such as square roots, logarithms and sines |
| mad, strict | Multiply-adds that DXMT leaves unfused, mostly from an explicit `mad()`, and all arithmetic without permission to fuse |
| int, cmp | Integer arithmetic, comparisons and selections. Bounds checks appear here. |
| const, buf, handle | Loads from constant buffers, from other buffers, and of the addresses of resources |
| branch, loops | Branches that depend on data, and loops |
| in.math, in.tex | Arithmetic and texture access inside loops |
| inputs | Interpolated inputs that the shader reads |
| 2d:auto 9 | Nine accesses to 2D textures with automatic level choice. Others are **level**, **bias**, **gradient**, **compare**, **gather**, **read** and **size**. |

**A count is not a cost.** It is taken before Apple's compiler runs. A loop counts once however often it runs, and both sides of a branch count.

If **mad** is large in an expensive pass, `--option fused-mad` may help. It turns on [patch 70](README.md#fuse-explicit-multiply-adds), which rounds differently. [Read what that can change](README.md#fuse-explicit-multiply-adds) first. Its shaders are new to macOS, so record a warm-up first. If **mad** is 0, the option does nothing.

## Name the cause of a freeze

With `--option stalls`, `report` also lists the longest gaps and what each one waited for. [Patch 61](patches/61-stall-causes.patch) records this in a second file.

A gap is compared with the usual frames around it, and only what **grew** counts. A cause is named only if it covers at least half of the extra time. Otherwise the gap says **unexplained**, or **several** when the parts are known and none leads.

The first words say where the time went: **inside DXMT**, **outside DXMT**, **GPU**, **after the frame**, **undecided** or **unknown**. Undecided time can still be the renderer's fault, because the game's own locks and events are not recorded. Read lines that start with **NOT RECORDED** before the table. [What each word means](RUN.md#how-a-cause-is-named).

## Delete the copy

```sh
python3 -IB labs/dxmt/session.py remove
```

Recordings, screenshots and `Game.log` move to `PoE2Recordings` in your home folder. `Game.log` can name folders on your Mac, so read it before you share it. Everything else goes, including the sign-in you saved in the copy. Your normal launcher works as before. If `prepare` or `remove` was interrupted, run `remove` again.

## What is made

| Path | Contents | After `remove` |
| --- | --- | --- |
| `~/PoE2Session` | Cloned engine with the new driver, a new Wine prefix, the cloned game and its own shader caches, recordings | Deleted |
| `poe2-session-<id>` in your macOS cache folder | Metal's shader cache for the copy | Deleted. macOS may keep an empty temporary folder of the same name. |
| `~/PoE2Recordings/<id>` | Recordings, screenshots and `Game.log` | Made by `remove` and kept |
| `org.poe2-wine-mac.game.plist` and `org.winehq.wine.plist` in `~/Library/Preferences` | macOS keeps preferences by app name, so the copy cannot have its own. It may create or change these small files, as your normal launcher's Wine can. | Left alone, and named by `prepare` and `remove` |

The copy leaves out your sign-in, account and shop data, the old Windows registry and item filters. From `poe2_production_Config.ini` it takes only display settings, both sets of key bindings, sound volumes and the WASD switch. Each line must match a known section, name and plain value. `prepare` prints how many lines were carried over and left out. **Other interface settings start at the game's defaults.** Kestrel's HUD, the guide and other helpers do not run.

`session.py` refuses to continue if the game or Wine is running, a file is linked or unknown, the Preview is not release 20.22.0, or a clone fails. It never falls back to a normal copy. While it runs, the normal launcher cannot start.

## Extra settings for one launch

Add `--option NAME` to `record`. A build that does not know a setting is refused, so a recording never claims something that was off.

| Name | Effect |
| --- | --- |
| `early-handoff` | macOS receives each frame before its GPU work ends. This avoids a wait when another window covers part of the game under Rosetta. Without `overlay` nothing covers the game in the copy, so it may change nothing there. [Test results](README.md#early-frame-handoff) |
| `overlay` | Shows a small clock above the game, like a HUD would be. Clicks go through it, it cannot take focus, and it reads no input and records nothing. It ends with the session. `record` and `report` print for how many seconds it was above the game. In four launches of the real game, it was above the full-screen game in 100 to 102 of 101 to 102 seconds and never had the focus. The game still entered full screen. |
| `stage-store-verify` | Keeps converted shaders in the copy and compares them on later launches. `record` and `report` print the counts of each program that ran and what they prove. After the second launch, `hits` should be close to `lookups`, `checked` close to `hits`, and `mismatches` 0. It makes nothing faster. |
| `stage-store-reuse` | Uses the shaders that `stage-store-verify` kept and skips their conversion. Nothing is compared, so use it only after a verify launch ended with **Good.** The result shows how many were found. Missing ones are converted as usual and kept. After an update of macOS or the renderer, that is all of them. It cannot be combined with `stage-store-verify`. |
| `stalls` | Logs what each long gap waited for, in a second file next to the recording. |

If a check ever finds a wrong shader, that renderer build converts everything as usual from then on. `record` and `report` warn about it.

## Read the result

- **All intervals** and **past 25 ms** show the time between displayed frames, then every long gap with its time and length, longest first.
- **Losses** counts frames the recorder skipped. Treat a result with many losses as incomplete.
- **GPU busy time** compares added GPU time with the clock. The reader warns when frames overlap, because their times then count twice.
- **Growth** lists the passes that got more expensive in the fight, split into **passes**, **pixels**, **draws** and **per draw**. The split is arithmetic. It does not name a cause.

Two fights are never the same, so a difference between two recordings is not the effect of an option.

[The recorder's rules, measured cost and limits](RUN.md#pass-recorder) are in the lab notes. With a lab profile from the [Finder menu](Desk.md), `./DXMT.command capture` records one launch of that profile instead.
