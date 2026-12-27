# PoE 2 Wine for Mac

**A free, open-source Mac launcher for the standalone Windows version of Path of Exile 2.** Build it once on Apple silicon, then open the game from Finder.

[Set up the launcher](#set-up-the-launcher) · [Use a coding agent](#set-up-with-a-coding-agent) · [See the performance results](docs/Performance.md)

## Why choose this over CrossOver?

Both use [Wine](https://www.codeweavers.com/wine) to run Windows software on your Mac without installing Windows. [CrossOver](https://www.codeweavers.com/crossover) packages Wine into a [paid app with support](https://www.codeweavers.com/store) for many different programs. This launcher builds Wine directly from its open-source code and sets it up for one game.

**The launcher is free.** There’s no subscription or CrossOver license to buy. For the standard launcher, supply the game and Apple’s evaluation environment under their own terms. There’s also an [experimental source build using DXMT](#experimental-dx12-renderer) that runs without the evaluation kit.

Choose this project if you want a dedicated PoE 2 app and can build it once from source. It sets up DirectX 12, keeps your game settings separate and fixes a Wine issue that could stop PoE 2 from saving shaders for the next run. You can also [shorten the frame queue](docs/Setup.md#display-and-timing) to reduce how long frames wait to appear. Choose CrossOver if you prefer a ready-made app with vendor support.

## How fast is it?

On one M5 Pro at the same Clearfell checkpoint and 3016 × 1702 settings, **CrossOver averaged 60.9 FPS**. Our Wine setup averaged **67.9 FPS in the fastest test (+11.5%)** and **61.9 FPS after a normal relaunch (+1.7%)**. [See every run and what changed](docs/Performance.md).

The separate [DXMT renderer experiment](labs/dxmt/Grid.md#local-observations) reached **101 FPS, or 99 with the map open**, using a smaller image and less shadow detail. The standard launcher uses Apple’s renderer. We haven’t measured either setup in a busy fight.

## Set up the launcher

This source preview builds the app locally. You supply the game and Apple’s graphics runtime.

### 1. Get the prerequisites

- **Mac** — Apple silicon, macOS 26 or later, Rosetta, and Xcode Command Line Tools with Swift 6, the macOS 26 SDK or newer and Python 3.9+. Use a regular account in a native Apple silicon Terminal. Allow space for Wine, the game and future patches.
- **Game** — Get the standalone Windows installer from [Grinding Gear Games](https://pathofexile2.com/) or use a standalone Windows game folder containing `Content.ggpk` on the same APFS volume as your home folder. Steam and native Mac installations are unsupported.
- **Graphics** — Download [Evaluation environment for Windows games **4.0 beta 4**](https://developer.apple.com/download/all/?q=Evaluation%20environment%20for%20Windows%20games) from Apple. Open the disk image, review the enclosed license and leave the volume mounted. Proceed only if your use is permitted.

### 2. Build the app

Quit the game and its patcher. In Terminal, get the source and open the project folder.

```sh
git clone https://github.com/kramsey458/poe2-wine-mac.git
cd poe2-wine-mac
```

Review the [setup steps](docs/Setup.md), then run the following from that folder.

```sh
./Setup.command
```

Click **Choose files…** and select the mounted Apple volume first. Then choose `PathOfExile2Installer.exe` or your existing game folder. Setup downloads dependencies, builds Wine and reveals **PoE 2 Wine.app** in Finder. The first build takes several minutes. No `sudo` is needed.

### 3. Open the game

Open **PoE 2 Wine** in your home folder’s **Applications** directory. If you chose the installer, keep its default game destination. The game handles patching and sign-in. For later launches, open the same app.

| If you want to… | Do this |
| --- | --- |
| Verify the install without starting the game | Run `./Setup.command --check` in the project folder |
| Try compatibility settings for one launch | Hold **Shift** while opening the app |
| Choose full screen, Metal timing or optional scripts | Hold **Option** while opening the app |
| Update or go back one version | Close the game and use [Update.command or Rollback.command](docs/Setup.md#updating-and-rolling-back) |

## Set up with a coding agent

Copy this prompt into a local coding agent on your Mac. You handle the downloads, license decisions and game sign-in.

```text
Help me set up https://github.com/kramsey458/poe2-wine-mac on this Mac.
Use an existing clean checkout or clone it into a new folder. Read README.md
and docs/Setup.md. Check the Mac, Rosetta, compiler, SDK, Python and free space.
If ~/Applications/PoE 2 Wine.app or ~/Library/Application Support/PoE Wine
already exists, run ./Setup.command --check and report the result before
changing anything. Otherwise, wait for me to mount Apple's 4.0 beta 4 image,
review the terms and choose my standalone Windows game or installer.
Once I confirm, run ./Setup.command and let me use the two file pickers.
Finish with ./Setup.command --check and tell me where to open the app.
Do not use sudo, change security settings, install optional scripts, accept
agreements, enter credentials or start the game for me. If something fails,
report the failing step and a redacted error without sharing my logs.
```

## What has been verified

The standalone client imported into a clean Wine profile reached its login screen at 2560 × 1440 on an Apple silicon Mac with macOS 27. The official Windows installer reached its license page. The end-to-end installer download, sign-in on a fresh account and other hardware have not been verified. This is a source preview, with no performance guarantee.

<details>
<summary>Launcher changes through 0.6.3</summary>

Version 0.6.3 starts more efficiently, resumes interrupted source downloads and uses less memory to verify the engine and rollback archives. Wine can now [query unused space in a large file mapping](docs/FileViews.md) without scanning every page. These changes apply to the standard build. The experimental DXMT display grid keeps its separate Wine source snapshot.

Version 0.6.2 makes full-screen startup more reliable. If Wine draws a frame before the game has keyboard focus, the driver gives the window a little longer to become active. You can still choose windowed play.

Version 0.6.1 keeps input queued while macOS and Wine exchange window requests. When a game replaces a Metal layer or moves a child window, Wine rechecks which surface owns the next frame. The [driver measurements](docs/FrameQueue.md) cover these transitions and the queue improvements from 0.6.0. Game FPS still depends on the scene and the cost of rendering it.

Version 0.5.0 lets a game enter its full-screen Space as soon as Metal displays a frame. A timer handles slow starts. This build also fixes a race when several threads read a growing cache file at once. The [concurrent file test](docs/FileViews.md#independent-check) reproduces the original failure without a game account.

Version 0.4.0 lets you save a Metal backend for DX12. On macOS 27, use **Use Metal 3 for DX12** in the gamepad menu to try the other backend in the same local graphics installation. You can independently request a shorter queue and a full-screen Space. [Compare settings for one launch](docs/Setup.md#display-and-timing) without editing the game profile.

The launcher now verifies which process took over after a patch and waits for a fresh scene before starting optional tools. The timing summary uses up to 30 seconds of consecutive reports from one display configuration. Failed updates preserve the previous rollback target.

Version 0.3.0 moves a blocking network lookup out of Wine startup. On one Mac, the first client log arrived in 4 seconds on two warm starts, compared with 37 and 39 seconds before the change. This measures startup on that network. It says nothing about frame rate.

The display and timing switches start off. A regular launch keeps your existing window and display settings.

Version 0.2.0 introduced [file-backed memory reservations](docs/FileViews.md) for the game’s shader and pipeline databases. On a previous engine both could fail to open with “Access denied” even in a writable folder. The launcher records the sizes the game reports in `Logs/Session.log`. Hold **Shift** to disable this change for one launch. A working cache can save work on repeat visits. It does not guarantee higher sustained FPS.

</details>

## How it fits together

- Build the Wine engine from pinned sources. The standard build runs the 32-bit Windows installer and the 64-bit client.
- Add the owner’s Apple graphics files locally for evaluation on an Apple silicon Mac. The engine by itself contains no D3DMetal files.
- Use an isolated Wine prefix, a dedicated game directory and separate preferences. The standalone client handles login, account prompts and game updates.
- A companion is an optional, user-selected Windows program. The game must be able to start without a companion.

An existing client is imported using an independent APFS clone of its large archive. Only known client files are copied. The importer excludes saved credentials, user settings, logs and custom tools. Read [setup, verification and recovery](docs/Setup.md) for paths and diagnostic options.

## Optional tools

The [companion manager](launcher/CompanionPanel.swift) supports both Unicode x64 AutoHotkey 1.1 and AutoHotkey v2. Choose a local entry script and an interpreter. Simple AutoHotkey `#Requires` declarations select the matching version automatically. The approval dialog shows the selected interpreter. Reviewing a changed script preserves its enabled or disabled state. The manager asks for approval before installing a missing interpreter from [official AutoHotkey releases](https://github.com/AutoHotkey/AutoHotkey/releases). It verifies both the zip and the executable. Downloads and choices remain on the local Mac. A disabled entry never launches. Removing an entry leaves its files alone.

An AutoHotkey tool runs as the user and may access Mac files. Review the whole tool and [the game's third-party app rules](https://www.pathofexile.com/developer/docs). An edited entry script needs renewed approval. Checking that file does not verify included files or other dependencies. Windows APIs, dependencies, game client versions and the script itself all affect compatibility. No script is preselected. Enabled tools start when the first named game area appears. The opening movie and sign-in screen do not trigger them.

## Rebuild the engine

Use an Apple silicon Mac with macOS 26 or newer, Rosetta for x86-64 processes and the Xcode command line tools. Set aside space for a new build directory and choose a path without spaces. The build runs as your normal user.

```sh
/usr/bin/python3 -IB engine/build.py "$HOME/poe-wine-build"
```

The build includes 32-bit PE support for the Windows installer alongside the 64-bit game. Use `--win64-only` to build just the x64 engine for an existing game installation. The output is in `~/poe-wine-build/engine`. Keep it separate from downloaded game files and Apple’s toolkit. Logs are in the build folder. The build pins Wine 12.0-rc3 and applies the Mac driver changes and the [game patch](engine/poe2.patch). It checks both the upstream revisions and the assembled Git tree, and checks archive hashes before extraction. For an offline rebuild, pass `--offline --mirror "$HOME/poe-wine-build/wine"` with a new build directory and the same source cache. `--cache` selects a different archive cache. Only `--offline` prevents fetching missing sources.

To verify just the source assembly without compiling Wine, run

```sh
/usr/bin/python3 -IB engine/assemble.py "$HOME/poe-source" "$HOME/Library/Caches/PoE Wine/Sources"
```

## What the patch changes

Wine can avoid repeating work for a stable window. A layout becomes reusable only after Wine acknowledges it. Changes of position, visibility, parent, display, backing scale or surface invalidate the cache. The renderer still requests a fresh drawable. Repeated requests for the same pending layout keep their place in a slow queue. A resize invalidates the request. Run `/usr/bin/python3 -IB tests/QueueCheck.py "$HOME/poe-source"` on the assembled sources to check both cases. The wait implementation fixes cleanup when a thread exits and protects the handoff between waiters. [WaitProbe.c](tests/WaitProbe.c) exercises handoffs and abandoned mutexes independently of the game.

| Per-process setting | Effect when set to 1 |
| --- | --- |
| `POE_WINE_SURFACE` | Reuse a confirmed layout for 125 ms, rising to two seconds in stable foreground full screen |
| `POE_WINE_WAITS` | Use the direct wait path |
| `POE_WINE_FILE_RESERVE` | Support reserved file views that commit pages as the game cache grows |
| `POE_WINE_TRACE` | Count Metal display intervals and report drawable timings |
| `POE_WINE_TWO` | Request two drawables on the game layer when tracing or layout reuse is enabled |

The trace measures the interval from requesting and acquiring a drawable to presentation. It cannot measure physical input latency. Compare runs only with a matching area, display, render settings and power state.

## Experimental DX12 renderer

The [DXMT graphics lab](labs/dxmt/README.md) translates DirectX 12 to Metal using a stack you can build and edit locally. You can run the [offline checks](labs/dxmt/Iteration.md) without a game or account.

**For developers trying the client**, [prepare the inputs](labs/dxmt/Inputs.md) and open **labs → dxmt → DXMT.command**. Choose **I** to check the folder, then **B** to build from it and import your own installed standalone x64 client. After setup, double-click **Start DXMT.command**. Choose **R** in the menu to [refresh the renderer](labs/dxmt/Desk.md#refresh-without-importing-the-game-again) without importing the game again. The [Finder guide](labs/dxmt/Desk.md) explains the menu and [display options](labs/dxmt/Grid.md).

For uneven motion or delayed controls on grid 76, use [T · Timing](labs/dxmt/Desk.md#frame-timing-on-grid-76). Try Responsive for fresher input or Smooth for more regular frame delivery. Both are optional.

This is a separate Wine profile. The first client trial reached character selection, then stalled while loading the area. We have no gameplay FPS result for this standalone launcher. The earlier DXMT measurements above came from a different experimental setup. The standard app remains available.

## Inputs and license

This is an independent project, unaffiliated with Grinding Gear Games, Apple or CodeWeavers. The app is built and signed locally on your Mac. There is no prebuilt installer in this repository.

This repo contains no game, account data or Apple runtime. The user obtains the [official game](https://pathofexile2.com/) and [Apple evaluation environment](https://developer.apple.com/games/game-porting-toolkit/) under their respective terms. Review the license bundled with your exact download. This is a local evaluation project. No permission for general gameplay or redistribution of outside components is implied.

Project source is distributed under the [GNU Lesser General Public License, version 2.1 or later](LICENSE). See [source credits](NOTICE.md) for upstream projects and build inputs.
