# Launch DXMT from Terminal

For the simplest source setup, follow [Prepare DXMT inputs](Inputs.md) and [DXMT in Finder](Desk.md). The commands below give direct control over the build and profile directories. They build DXMT locally and stage an isolated 64-bit Wine profile. The [Apple launcher](../../docs/Setup.md), its evaluation runtime and its companions are independent. A D3D11 device check runs only in the disposable probe profile. The game uses DX12.

The initial MacBook trial verified the build and reached character selection. The client then stalled at area entry. Patcher handoff, play and performance remain unverified. Use the [Finder menu](Desk.md) to reuse one prepared profile without retyping build options. Wine programs can access Mac files. Keep local builds, profiles, receipts and logs private.

## Inputs

Use your own legitimate **installed standalone Windows x64 client**, with the game and patcher closed. Supply its folder explicitly. The experiment cannot run the initial 32-bit installer or use a Steam or native Mac installation. Use a separate profile directory outside the repository on the same local APFS volume as the client and Wine. Allow room for a Wine clone, the independent game copy and future patches.

Use the [lab toolchain and pinned inputs](README.md#reproduce-the-source-build), including the pinned DXC ZIP for the DXIL test. The Mac needs Apple silicon, Rosetta, macOS and SDK 26 or newer, Xcode command line tools, Python 3.9+, Git, Meson, CMake and Ninja. Run as a normal user from a reviewed checkout. Keep build paths simple and use new directories. The normal Wine build can fetch its pinned dependencies. The DXMT step uses a clean local DXMT checkout with DirectX headers and the x86_64 LLVM 15.0.7 prefix.

## Build and prove the local combination

Run from the repository root after following the DXMT README through the LLVM build. Skip the ordinary Wine build if this is your only experiment. If your clean grid Wine build, its target and LLVM-MinGW already exist, omit the first command.

```sh
python3 -IB engine/build.py grid-wine --lab-grid --win64-only
python3 -IB labs/dxmt/play.py build \
  --engine grid-wine/engine --upstream dxmt-upstream \
  --llvm llvm-local/prefix --dxc dxc_2026_11_26.zip --output grid-launch
```

The wrapper runs the source builder with its built-in patch set. Keep the builder, header and patches from one checkout together. It checks draw, companion device and DXIL compute transcripts using the public runner. Retain the final **--source-sha256** value separately from the output. This digest binds the Wine receipt, patch recipe, probe requirements, four PE modules and Unix bridge. The earlier bridge-only digest and any standalone results.json file are insufficient. Check the profile you already have before preparing another one. Each new game profile starts with its own settings and sign-in.

Use only builds made locally from reviewed sources and trusted tools. These checks detect mismatches against a retained digest. They cannot authenticate a third party, attest every Wine file or establish the provenance of an untrusted compiler or engine. The command rejects the reference v0.81 bridge.

## Prepare once, then check and launch

Set SOURCE_SHA to the 64 hexadecimal characters printed by **your own** build and GAME_DIRECTORY to your standalone installation directory. The profile location below is an example.

```sh
PROFILE="$HOME/poe-dxmt-trial"
python3 -IB labs/dxmt/play.py prepare \
  --engine grid-wine/engine --build grid-launch \
  --source-sha256 "${SOURCE_SHA:?retain the trusted build digest}" \
  --profile "$PROFILE" --game "${GAME_DIRECTORY:?choose a standalone x64 client}"
python3 -IB labs/dxmt/play.py check --profile "$PROFILE" --source-sha256 "$SOURCE_SHA"
python3 -IB labs/dxmt/play.py play  --profile "$PROFILE" --source-sha256 "$SOURCE_SHA"
```

Preparation uses the public allowlist and APFS clone importer, makes a new private home and Windows drive, and initializes Wine and Retina mode before importing the client. It never imports account settings, logs, credentials, tools or an old prefix. The initial window is 2560 × 1440 with DirectX 12 selected. The game prefix receives the source-built DXGI, D3D12 and winemetal modules. The D3D11 probe module stays out of this prefix. Initialization uses the probe settings to skip optional Mono and HTML components. The game and patcher additionally disable D3D11, D3D10Core, NVAPI64 and NVNGX. Quote any game or profile path with spaces. No private script or helper starts. Sign in only inside the official client.

For the optional [76/47 display experiment](Grid.md), add `--grid-76` to **prepare** in a separate new folder. It seeds a 2432 × 1368 window and checks for a single built-in, unmirrored 1512 × 982 point display with 2× backing each launch. Keep that display mode throughout the session. Fractional scaling can soften fine detail. This option does not reproduce all other settings from prior performance measurements.

Check verifies the stamped key Wine files, DXMT modules, prefix DLLs, mappings and client layout without launching Wine. Play repeats those checks, waits for this profile to be idle and keeps the lock through the Wine server wait. Keep the terminal open. If a handoff fails, close this client's processes normally before retrying. A failed preparation leaves its private directory for inspection. Use a new directory for another attempt. The launcher does not force-stop processes, change the original client or provide an automatic update or rollback path. Back up any valuable changes in the trial profile before removing it.

For a grid 76 profile, add `--timing responsive` or `--timing smooth` to a single `play.py check` or `play.py play` command. The flag applies to that invocation only, and replaces [fresh pacing](README.md#fresh-pacing). See [frame timing](Desk.md#frame-timing-on-grid-76) for the persistent Finder preference.

## Smoother fights on grid 76

`check` and `play` use [a set of experiments for heavy fights](README.md#smoother-fights-by-default-on-grid-76) on a grid 76 profile. Add `--fights off` to leave them out of one invocation. The game then gets the same settings as before the set existed. The [Finder preference](Desk.md#smoother-fights-on-grid-76) remembers the choice. `check` prints what a launch would use. Retina profiles, `build` and `prepare` never use the set.

## Optional picture filter

On a grid 76 profile, add `--filter stable` to `check` or `play` to try the [Stable filter](Grid.md#stable-filter). It works with either timing choice and with shader reuse. Omit the flag or use `--filter original` for the existing filter. The flag lasts for one invocation. Use the [Finder menu](Desk.md#picture-filter-on-grid-76) to save a preference.

## Optional shader reuse

Add `--shaders reuse` to `check` or `play` for one invocation. Both display modes support it. Choose `--shaders verify` to compare hits against fresh translations without using a cached result. Omitting the option leaves the cache off. The [Finder preference](Desk.md#shader-reuse) only applies to launches through that menu and its shortcuts.

```sh
python3 -IB labs/dxmt/play.py check --profile "$PROFILE" --source-sha256 "$SOURCE_SHA" --shaders reuse
python3 -IB labs/dxmt/play.py play  --profile "$PROFILE" --source-sha256 "$SOURCE_SHA" --shaders reuse
```

To try translating new stages concurrently, pass `--shaders parallel`. To reuse exact matches and try pairing eligible misses, choose `--shaders reuse-parallel`. These options can make an already parallel workload slower. The default is `--shaders off`. Only the selected game receives the requested flags. Preparation and the three required build probes keep their existing defaults. [Run the optional tests](RUN.md#graphics-pipeline-reuse).

## Early frame handoff

If companion tools or other windows sit above the game, try `--early-handoff` with **check** and **play**. It works on both display modes and with any timing choice. Pair it with `--timing responsive` on grid 76 to limit how far the CPU gets ahead. Omit the flag to return to normal. [Why this matters under Rosetta](README.md#early-frame-handoff).

## Stages kept between launches

On grid 76, `play` keeps converted shaders and reuses them by default, up to 4096 MiB, without comparing them again. Each file still has a checksum. Use `--stage-store off` to leave the store out, or `--stage-store verify` to compare it.

On Retina and with `--fights off`, the store stays off until you add the option, and then has a limit of 512 MiB. If the folder already holds more than that, the oldest entries are deleted. To check the store before you rely on it, add `--stage-store verify` to `play` for two sessions, then switch to `--stage-store reuse`. The first session starts empty and only fills the store. The second converts every shader as usual and compares it with the stored copy, so neither is faster. The files stay in this profile under `Home/Shaders/stages`. Delete that folder to remove everything it stored.

After the second session exits normally, find the last `LABSTORE verify` line in the local log. Use `reuse` only if `hits` is close to `lookups`, `checked` is close to `hits`, and `mismatches` is 0. A few checks alone prove little, because shaders repeat within one session. Repeat both sessions after a macOS update, because it starts a new set of entries. So does a renderer update, unless the settings for fights are on and the shader converter stayed the same.

A mismatch removes the wrong entry and turns the store off for that renderer build, or for every build with that converter if the settings for fights were on. `play`, `check` and the log then say so, in both modes. Delete the folder to start again.

Do not combine `--shaders verify` with `--stage-store reuse`. The fresh translation would come from the store, so the comparison would prove nothing. With `--shaders verify` alone, the launcher leaves the store off by itself.

| Count | Meaning |
| --- | --- |
| `lookups`, `hits` | Stages requested, and those found in the store |
| `stored`, `unwritten` | New entries, and entries that could not be saved |
| `checked`, `mismatches` | Stored stages that matched a fresh conversion, and those that did not |
| `bad` | Damaged entries that were removed and converted again |

Outside this launcher, set `DXMT_LAB_STAGE_STORE` to `verify` or `reuse` on the DX12 process. `DXMT_LAB_STAGE_STORE_PATH` selects an absolute folder that only your account can write to. `DXMT_LAB_STAGE_STORE_MB` sets the size limit from 16 to 4096. With patch 90, `DXMT_LAB_STAGE_STORE_KEY=converter` [keeps the entries across renderer builds](README.md#entries-that-outlive-a-renderer-build) with the same shader converter.

## Optional file read experiment

With a fresh grid Wine build, append `--read-tickets` to **check** and **play** to skip unnecessary completion checks on eligible regular files. Use `--ready-batches` to pick up several already queued results in one server call. The switches work independently. Omit both to restore the normal path. [See the measurements and limitations](../../docs/ReadCompletions.md).

## Investigating pauses

Append `--hitches` to one `play` command to log sparse timing counters. Omit the option on the next launch to turn it off. The extra callbacks can add overhead. Close the game, then read the largest recorded intervals locally.

```sh
python3 -IB labs/dxmt/hitches.py --explain --lag-change --limit 5 "$PROFILE/Logs/Game.log"
```

Omit `--explain` for JSON. The log can include previous launches and other private information. Keep it local. The reader prints only matching numeric timing fields. Each row relates two displayed frames. It samples occasional normal frames and includes request or display gaps of at least 20 ms, drops and lost observations. A hidden or sleeping display can produce no usable rows. Use these sparse rows to investigate a pause. They cannot give an overall FPS or percentile.

- `gap` measures the time between two Metal presentation timestamps in microseconds. `calls` measures the interval between presentation requests. A positive `request_minus_previous_show` means the second request followed the previous display.
- `queue.busy` adds the observed command buffer intervals on the presenting queue without counting overlaps twice. `queue.lag` measures time from the end of that GPU work to presentation. Queue coverage omits other GPU clients.
- `presenting_thread` reports time in shader translation, library creation, graphics and compute pipelines, drawable acquisition and an unclassified remainder. `all_threads` counts completed operations across threads, so these durations can overlap. They do not establish which operation blocked the game.
- Prefer rows with zero `flags`, `drop` and `lost`. The reader omits incomplete GPU or CPU groups and stops attributing rows if the renderer detects multiple presentation sources. Missing callbacks may leave the last interval unreported. These counters cannot measure controller-to-screen latency.

### Interpreting texture counts

After normal exit, a source build with [on-demand views](RUN.md#texture-views) can write `LABVIEWS` rows to the local log when `--hitches` is enabled. Each row groups released textures by their number of registered keys, including the implicit base view. Bins 0 through 3 cover 1–8, 9–64, 65–512 and 513 or more. Empty groups are omitted.

`textures` counts resources, `keys` counts registered views, and `made` counts the wrappers created. `unused` sums the difference on textures that used at least one view. It can include a base view that only refers to the original texture. These counts help tell whether a sparse workload occurs in the game. They cannot measure avoided Metal calls or attribute a particular pause. A missing row after closing the game abruptly is inconclusive.

### Reading a pause

First look at the longest gap. The reader splits the time between two visible frames into time before the new request, time from the request through the observed GPU completion, and the remaining wait for display. If GPU evidence is incomplete, the reader leaves that portion unsplit. Other queues, presentation pacing and other software can all affect these numbers.

- A long **before request** interval means the next request arrived late. When available, `LABBUILD` reports the union of recorded shader and pipeline build scopes between requests. It counts overlapping calls once. A scope still open at the second request gives an upper bound because the worker recording completion can be delayed. Overlap alone does not prove a build blocked the game.
- A long **request to GPU end** interval can include queued work and synchronization. `LABQWAIT` reports individual DX12 queue submissions that waited for the submit lock or a busy slot, spent time encoding, or met a sampling threshold. It also samples some ordinary presents. The queue keeps the latest 64 qualifying samples and up to eight earlier peaks. It prints them on normal queue destruction. `LABQWAITC` counts retained and omitted records. A forced exit can lose the whole queue report.
- A long **after GPU end** interval means delivery followed completion of the observed work. `LABWAKE` records sampled event notifications, synchronous waits, command buffer waits and delays in observing completion. `LABWAKEC` reports missed samples. A zero frame number means a batch was drained independently of display callbacks.

The independent `LABQWAIT` and `LABWAKE` reports use different clocks. Compare durations within each sample. Do not add them to one another or assign them to a particular displayed frame. A hidden display can still produce queue and callback samples.

### When did Metal receive the work?

Since 0.24.0 the optional `LABFEED` line and its immediately following display record share a clock. The report splits **the interval between GPU completions** on the presenting queue. This interval can start earlier than the visible pause. It includes the union of measured GPU work and three kinds of time outside those measurements.

| Where time accumulated | What to investigate |
| --- | --- |
| Before the next commit call | A gap in the commands reaching Metal. Check when the game requested the frame and whether build scopes were open. |
| Inside a commit call | A slow return or descheduling around submission. Time that overlaps GPU work is counted only in GPU coverage. |
| After a commit returned | Submitted work had yet to start. Other queues, scheduling and synchronization can affect this interval. |

The split covers only the observed queue. It cannot establish that the GPU was idle. The recorder uses 64 fixed slots and drops the split on overflow or out-of-order reads. Missing, discarded or incomplete frames can still have a basic interval without this split. JSON reports the total inside calls as `inside` plus `tail` because an earlier call may have returned after its GPU work ended.

With `--lag-change`, a positive change means the picture waited longer after GPU completion than the previous visible frame did. Both endpoints come from the same interval, even when the log skips ordinary frames. The reader omits this comparison when it cannot trust the sequence. Physical input delay requires a separate measurement.

## Which passes grow in combat

Add `--passes` to one `play` command to record every frame interval and a sample of GPU pass costs in the profile's `Logs` folder. It lasts for that launch only. [Record freezes and what a fight costs](Capture.md) explains the report.

## Offline checks

```sh
python3 -IB labs/dxmt/PlayCheck.py
```

These tests use synthetic files and mock all external commands, display calls, client imports and signature checks. They exercise receipt matching, release isolation, changed modules, interrupted staging, an invalid display, both grid choices and a clean simulated game environment. They do not run Wine or any Windows client.

## Repeated texture sizes and mip levels

For a source build that includes patch 46, add `--textures verify` to `check` or `play` to keep the original allocation path and compare repeated layout answers. Only `play` exercises the renderer. After a normal exit, check the local log for all three `LABLAYOUT site` rows and a `LABMIPS` row. Skip reuse if any site is missing, if there are no hits, or if any `mismatch` is nonzero. Hits describe repeated requests, not a frame rate improvement.

Use `--textures reuse` to try a 128-entry size and alignment table on the current device and compact tracking for eligible read-only shader inputs. A miss still asks Metal. Placed resources still check the heap bounds, and uploads and copies keep their barriers. The table contains no textures or game data. It disappears with the device. Omit the option to return to the original path. Neither setting changes image resolution, mip selection or filtering.
