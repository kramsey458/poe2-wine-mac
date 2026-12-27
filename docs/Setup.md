# Apple D3DMetal launcher

This guide covers **PoE 2 Wine.app** and the three commands in the repository root. They still use Apple’s evaluation environment. The primary development path is [DXMT](../README.md#set-up-the-launcher), which uses its own Wine build, game copy and start command. You can keep this app installed while trying DXMT.

[Build the app](#build-from-a-checkout) · [Check an installation](#verify-or-diagnose) · [Update or roll back](#updating-and-rolling-back) · [Optional tools](#optional-tools)

## Prerequisites

- **Mac** — Apple silicon, macOS 26 or later, Rosetta, and Xcode Command Line Tools with Swift 6, the macOS 26 SDK or newer and Python 3.9+. Use a regular account in a native Apple silicon Terminal. Allow space for Wine, the game and future patches.
- **Game** — Get the standalone Windows installer from [Grinding Gear Games](https://pathofexile2.com/) or use a standalone Windows game folder containing `Content.ggpk` on the same APFS volume as your home folder. Steam and native Mac installations are unsupported.
- **Graphics** — Download [Evaluation environment for Windows games **4.0 beta 4**](https://developer.apple.com/download/all/?q=Evaluation%20environment%20for%20Windows%20games) from Apple. Open the disk image, review the enclosed license and leave the volume mounted. Proceed only if your use is permitted.

Use a checkout you trust. Wine programs can access Mac files outside the Windows drive. This project supplies no Apple graphics files.

## Build from a checkout

Quit the game and its patcher. If you need a local copy, run the following in Terminal.

```sh
git clone https://github.com/kramsey458/poe2-wine-mac.git
cd poe2-wine-mac
```

Start setup from the root of the checkout.

```sh
./Setup.command
```

Click **Choose files…** and select the mounted Apple volume first. Then select `PathOfExile2Installer.exe` or your existing game folder. Setup downloads dependencies, builds Wine and reveals **PoE 2 Wine.app** in Finder. Open the app in your home folder’s **Applications** directory. If you chose the installer, keep the default game destination. The game handles patching and sign-in.

| Action | How to do it |
| --- | --- |
| Check the installation | Run `./Setup.command --check` |
| Try compatibility settings once | Hold **Shift** while opening the app |
| Choose full screen, Metal timing or optional scripts | Hold **Option** while opening the app |
| Update or roll back Wine | Close the client and use [Update.command or Rollback.command](#updating-and-rolling-back) |

**Verification so far.** A standalone import reached the login screen at 2560 × 1440 on Apple silicon with macOS 27. The Windows installer reached its license page. The full installer download and fresh-account sign-in remain unverified.

Builds use a new folder named `~/poe-wine-build` and cache the verified source archives in `~/Library/Caches/PoE Wine/Sources`. The tool will reuse a finished local build in that folder. The receipt binds key files to their build version, and does not establish who built them. Avoid using someone else's build. The setup process never needs sudo.

To skip the file pickers, set `VOLUME` to the mounted Apple volume and `GAME_DIRECTORY` to your standalone game folder or the full path of the Windows installer. Use both arguments together. This example builds Wine if needed. To supply your own unmodified build, add `--wine "$HOME/poe-wine-build/engine"` to the command.

```sh
./Setup.command \
  --apple-lib "${VOLUME:?Set VOLUME to the mounted Apple volume}/redist/lib" \
  --game "${GAME_DIRECTORY:?Set GAME_DIRECTORY to the game folder or installer}" \
  --size 2560x1440
```

The initial window size is written once. Subsequent graphics changes belong to the user. The importer uses a copy-on-write clone for the game archive. Both installations may grow as they patch. Use the official installer when the source is on another volume. Setup stops if it cannot make an independent clone.

## What is installed

- `~/Applications/PoE 2 Wine.app` contains the Mac launcher, a local manifest and documentation.
- `~/Library/Application Support/PoE Wine/Engine` holds the first Wine build, local Apple components and their notices. Updates use separate `Engine-…` directories next to it. Keep the previous engine to allow rollback.
- `Prefix/drive_c` contains the Windows drive. `Home/Documents` stores game settings for this profile. Wine maps its own Documents folder there.
- `Logs/Session.log` captures the launch stages of the most recent session. `Logs/Game.log` contains Wine output. Avoid posting raw logs, screenshots of sign-in or game configuration files. They may expose personal data.
- `Companions.json` only exists after you save tool choices. No optional tool is installed automatically.

## Verify or diagnose

```sh
./Setup.command --check
```

This verifies the local app, Wine, the Apple graphics components and the profile without starting the game. A staged installer is reported separately. It does not authenticate the game or verify performance.

## Display and timing

Hold **Option** when opening the app. In the gamepad menu, look under **Next game launch**. Each switch starts off and is saved locally. To try an option once, use the corresponding flag below.

- **Request Full Screen & Game Mode** (`--game-space`) opens the game with its own signed Wine app in a native macOS Space. Wine keeps the requested client resolution. A smaller window can have borders. macOS controls Game Mode. The game log confirms the Space transition with `space=entered`. A request alone does not confirm Game Mode. Use `--windowed` to skip the Space once.
- **Shorter Metal Queue** (`--queue-2`) requests two drawables. Frames may spend less time waiting to appear, but throughput can fall. Use `--standard-queue` to try the normal queue once. With timing enabled, look for `slots=2` in the display reports. This is a queue limit, not a measurement of how many frames are waiting.
- **Use Metal 3 for DX12** (`--metal3`) requests Metal 3 from the same installed toolkit. On macOS 27 and later, turn it off or use `--metal4` once to request Metal 4. Earlier supported systems use Metal 3. Both options keep the game on DirectX 12 and leave render scale, texture quality and resolution unchanged.
- **Record Frame Timings** (`--trace`) adds presentation reports to `Game.log`. Reopen the gamepad menu for the latest summary or read `Session.log` after exit. Keep the game running beyond the first complete four-second reporting window. These timings include menus and loading. Compare the same scene and resolution, and treat drawable age as a presentation metric. It does not measure input latency.

The full-screen request in 0.5.0 can start when Metal reports the first displayed frame. The app keeps the one-second fallback for a dropped frame or a window still becoming active. If the view is hidden or too small at that point, Wine allows up to seven more seconds for it to become eligible. Look in `Game.log` for `space=requested trigger=display` or `trigger=timeout`, then `space=entered`. A window that loses focus can stay windowed. Quit and launch with `--windowed` to skip that transition entirely.

In 0.6.0, Wine checks the layout of a stationary game window every 125 ms. In active full screen, each timely confirmation doubles this interval up to two seconds. Wine still checks for a changed layout on every drawable. Moving, hiding or resizing the window, changing displays or leaving full screen invalidates the old layout. If the window queue is busy, a retry uses the same request number so a late reply stays valid. Metal still draws and presents game frames. See [Wine driver changes](FrameQueue.md).

The summary combines consecutive complete reports with the same layer, size, queue and sync setting. It covers up to 30 seconds, or just the newest report if a stall lasted longer. FPS uses total intervals divided by elapsed time. Drawable age is weighted by sample count. The p95 bucket applies to the most recent report only. Partial timestamps can hide missed frames. Trace recording starts off.

Hold **Shift** at launch or use `--compatibility` to skip the Space and shorter queue once and request Metal 3 with conservative Wine settings. The preferences remain saved. The game, installer and scripts share a profile, but only the game requests a Space.

To record presentation timing for one run, use

```sh
"$HOME/Applications/PoE 2 Wine.app/Contents/MacOS/PoEWine" --trace
```

Close the game before opening another profile. If a patch takes over from the client, wait for the patcher's work to finish. A companion starts only after a fresh DirectX 12 swap chain and the first named area. The opening movie and sign-in screen do not count. Companions added mid-session wait for the next launch. The launcher follows a replacement client under the same Wine engine. Reopening the app while it is busy shows its current activity. If a tool declines a normal shutdown, close it before relaunching. The launcher stops waiting and leaves unsaved work alone.

If the first launch fails, try holding Shift during startup. If initialization was interrupted after setup created the profile, reopen Setup.command with no arguments. Existing game data and settings are preserved. If a build stopped before an engine was produced, look at the last build log in the build directory. Move the incomplete folder aside before starting over.

## Optional tools

This app’s [companion manager](../launcher/CompanionPanel.swift) supports both Unicode x64 AutoHotkey 1.1 and AutoHotkey v2. Choose a local entry script and an interpreter. Simple AutoHotkey `#Requires` declarations select the matching version automatically. The approval dialog shows the selected interpreter. Reviewing a changed script preserves its enabled or disabled state. The manager asks for approval before installing a missing interpreter from [official AutoHotkey releases](https://github.com/AutoHotkey/AutoHotkey/releases). It verifies both the zip and the executable. Downloads and choices remain on the local Mac. A disabled entry never launches. Removing an entry leaves its files alone.

An AutoHotkey tool runs as the user and may access Mac files. Review the whole tool and [the game's third-party app rules](https://www.pathofexile.com/developer/docs). An edited entry script needs renewed approval. Checking that file does not verify included files or other dependencies. Windows APIs, dependencies, game client versions and the script itself all affect compatibility. No script is preselected. Enabled tools start when the first named game area appears. The opening movie and sign-in screen do not trigger them.

## Updating and rolling back

With the game, companion tools and launcher closed, open **Update.command** in the new source checkout. Setup verifies the existing installation, builds the required Wine revision with the same architecture, and reuses your already verified Apple 4.0 beta 4 components. It checks the replacement launcher before switching it into place. Running Update again with the same release and Wine revision leaves the previous engine available.

Open **Rollback.command** to return to the preceding app and Wine engine. Running it a second time returns to the engine you just left. Both directions verify the saved app, its signature and its matching engine. An update that changes only the app saves an archive and keeps the last engine rollback. If the app swap or activation check fails during an engine upgrade, the installer attempts to restore the previous app and its rollback record together. The single Windows drive, installed game, preferences, caches and tools are shared across these updates. Rollback does not undo a game patch, reset settings or restore registry data. Back up valuable local files before an upgrade.

Use these commands for a source build or diagnostics. Each runs separately.

```sh
./Update.command --wine "$BUILD/engine"  # optional, use a completed local build
./Setup.command --check
./Rollback.command
```

For changes to the launcher alone, use `./Setup.command --refresh-launcher`. This requires the corresponding Wine revision. The installer keeps verified launcher archives and rollback records in `Releases` inside the support folder. There is no game or Apple runtime in those archives. If an app bundle is missing, Setup can rebuild it from a single matching engine. If verification fails, keep the old engine and archives in place and check the reported error before changing them.

### Shader and pipeline caches

After the first DX12 swap chain, look in `Logs/Session.log` for the cache sizes reported by the client. A new database can start at just 4 KB. Check subsequent launches for reuse. An unavailable size means that the startup log did not provide both numbers at that point. See [the Wine change and its limits](FileViews.md). Extra disk permissions are unnecessary for this fix.

## Remove

Quit the game and any tools. Back up any data you want to keep, including local settings and scripts. Remove the app and its separate PoE Wine support folder using Finder. Removing that support folder also removes its game installation. The build directory and source cache can be recovered separately. The original game directory used for import is unaffected.

## Rebuild the engine

Use an Apple silicon Mac with macOS 26 or newer, Rosetta for x86-64 processes and the Xcode command line tools. Set aside space for a new build directory and choose a path without spaces. The build runs as your normal user.

```sh
/usr/bin/python3 -IB engine/build.py "$HOME/poe-wine-build"
```

The build includes 32-bit PE support for the Windows installer alongside the 64-bit game. Use `--win64-only` to build just the x64 engine for an existing game installation. The output is in `~/poe-wine-build/engine`. Keep it separate from downloaded game files and Apple’s toolkit. Logs are in the build folder. The build pins Wine 12.0-rc3 and applies the Mac driver changes and the [game patch](../engine/poe2.patch). It checks both the upstream revisions and the assembled Git tree, and checks archive hashes before extraction. For an offline rebuild, pass `--offline --mirror "$HOME/poe-wine-build/wine"` with a new build directory and the same source cache. `--cache` selects a different archive cache. Only `--offline` prevents fetching missing sources.

To verify just the source assembly without compiling Wine, run

```sh
/usr/bin/python3 -IB engine/assemble.py "$HOME/poe-source" "$HOME/Library/Caches/PoE Wine/Sources"
```

## What the patch changes

Wine can avoid repeating work for a stable window. A layout becomes reusable only after Wine acknowledges it. Changes of position, visibility, parent, display, backing scale or surface invalidate the cache. The renderer still requests a fresh drawable. Repeated requests for the same pending layout keep their place in a slow queue. A resize invalidates the request. Run `/usr/bin/python3 -IB tests/QueueCheck.py "$HOME/poe-source"` on the assembled sources to check both cases. The wait implementation fixes cleanup when a thread exits and protects the handoff between waiters. [WaitProbe.c](../tests/WaitProbe.c) exercises handoffs and abandoned mutexes independently of the game.

| Per-process setting | Effect when set to 1 |
| --- | --- |
| `POE_WINE_SURFACE` | Reuse a confirmed layout for 125 ms, rising to two seconds in stable foreground full screen |
| `POE_WINE_WAITS` | Use the direct wait path |
| `POE_WINE_FILE_RESERVE` | Support reserved file views that commit pages as the game cache grows |
| `POE_WINE_TRACE` | Count Metal display intervals and report drawable timings |
| `POE_WINE_TWO` | Request two drawables on the game layer when tracing or layout reuse is enabled |

The trace measures the interval from requesting and acquiring a drawable to presentation. It cannot measure physical input latency. Compare runs only with a matching area, display, render settings and power state.

## Release notes

<details>
<summary>Launcher changes through 0.6.3</summary>

Version 0.6.3 starts more efficiently, resumes interrupted source downloads and uses less memory to verify the engine and rollback archives. Wine can now [query unused space in a large file mapping](FileViews.md) without scanning every page. These changes apply to the Apple build. The DXMT display grid keeps its separate Wine source snapshot.

Version 0.6.2 makes full-screen startup more reliable. If Wine draws a frame before the game has keyboard focus, the driver gives the window a little longer to become active. You can still choose windowed play.

Version 0.6.1 keeps input queued while macOS and Wine exchange window requests. When a game replaces a Metal layer or moves a child window, Wine rechecks which surface owns the next frame. The [driver measurements](FrameQueue.md) cover these transitions and the queue improvements from 0.6.0. Game FPS still depends on the scene and the cost of rendering it.

Version 0.5.0 lets a game enter its full-screen Space as soon as Metal displays a frame. A timer handles slow starts. This build also fixes a race when several threads read a growing cache file at once. The [concurrent file test](FileViews.md#independent-check) reproduces the original failure without a game account.

Version 0.4.0 lets you save a Metal backend for DX12. On macOS 27, use **Use Metal 3 for DX12** in the gamepad menu to try the other backend in the same local graphics installation. You can independently request a shorter queue and a full-screen Space. [Compare settings for one launch](Setup.md#display-and-timing) without editing the game profile.

The launcher now verifies which process took over after a patch and waits for a fresh scene before starting optional tools. The timing summary uses up to 30 seconds of consecutive reports from one display configuration. Failed updates preserve the previous rollback target.

Version 0.3.0 moves a blocking network lookup out of Wine startup. On one Mac, the first client log arrived in 4 seconds on two warm starts, compared with 37 and 39 seconds before the change. This measures startup on that network. It says nothing about frame rate.

The display and timing switches start off. A regular launch keeps your existing window and display settings.

Version 0.2.0 introduced [file-backed memory reservations](FileViews.md) for the game’s shader and pipeline databases. On a previous engine both could fail to open with “Access denied” even in a writable folder. The launcher records the sizes the game reports in `Logs/Session.log`. Hold **Shift** to disable this change for one launch. A working cache can save work on repeat visits. It does not guarantee higher sustained FPS.

</details>
