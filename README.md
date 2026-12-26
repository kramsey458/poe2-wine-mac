# PoE 2 Wine for Mac

**0.6.2 · Source preview for Apple silicon.** Build an independent Wine 12 launcher for evaluating the standalone Windows version of Path of Exile 2 with DirectX 12. The launcher creates a separate Windows drive and a local Finder app. No CrossOver installation is required.

This project is unaffiliated with Grinding Gear Games, Apple or CodeWeavers. The source does not include a Windows client, an Apple graphics runtime or a prebuilt app.

## Getting started

1. Use an Apple silicon Mac with macOS 26 or later, Rosetta, Xcode command line tools with Swift 6, and space for a game install and future patches. Use a normal user account. The first build needs network access and takes several minutes.
2. Get the standalone Windows installer from [Grinding Gear Games](https://pathofexile2.com/) or locate an existing standalone game directory on the same APFS volume as your home folder. Steam installs and the native Mac client are outside this preview.
3. Obtain the [Evaluation environment for Windows games](https://developer.apple.com/download/all/?q=Evaluation%20environment%20for%20Windows%20games) **4.0 beta 4** directly from Apple. Open the disk image and read the enclosed license. Only continue if your use is permitted.
4. Quit the game. Open **Setup.command** in the source folder. Select the mounted Apple volume and then the installer or the game folder containing `Content.ggpk`. Setup builds the engine and reveals **PoE 2 Wine.app** in your Applications folder.
5. Open **PoE 2 Wine**. If you selected the installer, follow the publisher's prompts and keep its default game destination. The launcher follows the installer into the game or opens the installed client when setup finishes. The game manages updates and sign-in.

After setup a regular click starts the game. Hold **Option** at launch to open the gamepad menu for [full screen, Metal timing](docs/Setup.md#display-and-timing) and optional scripts. Hold **Shift** to use Metal 3 and standard Wine wait and layout behavior for this launch. The game can start without any scripts.

On a Mac where Finder does not run scripts downloaded from the internet, review the source and follow the [command-line instructions](docs/Setup.md). The local app gets an ad hoc signature from your Mac. It is not a notarized binary download.

Already running an earlier preview? Quit the game and open **Update.command** from this checkout. Open **Rollback.command** to return to the last engine. [How updates and rollback work](docs/Setup.md#updating-and-rolling-back).

## Scope of this preview

Version 0.6.2 makes full-screen startup more reliable. If Wine draws a frame before the game has keyboard focus, the driver gives the window a little longer to become active. You can still choose windowed play.

The standalone client imported into a clean Wine profile reached its login screen at 2560 × 1440 on an Apple silicon Mac with macOS 27. The official installer separately reached its license page. The end-to-end installer download, sign-in on a fresh account and other hardware have not been verified. This is a source preview, with no performance guarantee.

Version 0.6.1 keeps input queued while macOS and Wine exchange window requests. When a game replaces a Metal layer or moves a child window, Wine rechecks which surface owns the next frame. The [driver measurements](docs/FrameQueue.md) cover these transitions and the queue improvements from 0.6.0. Game FPS still depends on the scene and the cost of rendering it.

Version 0.5.0 lets a game enter its full-screen Space as soon as Metal displays a frame. A timer handles slow starts. This build also fixes a race when several threads read a growing cache file at once. The [concurrent file test](docs/FileViews.md#independent-check) reproduces the original failure without a game account.

Version 0.4.0 lets you save a Metal backend for DX12. On macOS 27, use **Use Metal 3 for DX12** in the gamepad menu to try the other backend in the same local graphics installation. You can independently request a shorter queue and a full-screen Space. [Compare settings for one launch](docs/Setup.md#display-and-timing) without editing the game profile.

The launcher now verifies which process took over after a patch and waits for a fresh scene before starting optional tools. The timing summary uses up to 30 seconds of consecutive reports from one display configuration. Failed updates preserve the previous rollback target.

Version 0.3.0 moves a blocking network lookup out of Wine startup. On one Mac, the first client log arrived in 4 seconds on two warm starts, compared with 37 and 39 seconds before the change. This measures startup on that network. It says nothing about frame rate.

The display and timing switches start off. A regular launch keeps your existing window and display settings.

Version 0.2.0 introduced [file-backed memory reservations](docs/FileViews.md) for the game’s shader and pipeline databases. On a previous engine both could fail to open with “Access denied” even in a writable folder. The launcher records the sizes the game reports in `Logs/Session.log`. Hold **Shift** to disable this change for one launch. A working cache can save work on repeat visits. It does not guarantee higher sustained FPS.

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

The [DXMT graphics lab](labs/dxmt/README.md) builds a separate DX12 translation stack and exercises it offscreen. Setup, Update and the installed launcher continue to use their existing renderer.

## Inputs and license

This repo contains no game, account data or Apple runtime. The user obtains the [official game](https://pathofexile2.com/) and [Apple evaluation environment](https://developer.apple.com/games/game-porting-toolkit/) under their respective terms. Review the license bundled with your exact download. This is a local evaluation project. No permission for general gameplay or redistribution of outside components is implied.

Project source is distributed under the [GNU Lesser General Public License, version 2.1 or later](LICENSE). See [source credits](NOTICE.md) for upstream projects and build inputs.
