# PoE 2 Wine for Mac

An independent Wine engine for testing the standalone Windows edition of Path of Exile 2 on Apple silicon. The game uses DirectX 12. The owner supplies the client and Apple's evaluation environment separately. This is a community project with no affiliation to Grinding Gear Games, Apple or CodeWeavers.

## How it fits together

- Build the x86-64 Wine engine from pinned sources. No installed CrossOver bottle is required.
- Add the owner’s Apple graphics files locally for evaluation on an Apple silicon Mac. The engine by itself contains no D3DMetal files.
- Use an isolated Wine prefix, a dedicated game directory and separate preferences. The standalone client handles login, account prompts and game updates.
- A companion is an optional, user-selected Windows program. The game must be able to start without a companion.

This preview is in development. The source engine and optional script manager are available at this checkpoint. No installer or game files are included.

## Optional tools

The [companion manager](launcher/CompanionPanel.swift) supports both Unicode x64 AutoHotkey 1.1 and AutoHotkey v2. Choose a local entry script and an interpreter. Simple AutoHotkey `#Requires` declarations select the matching version automatically. The approval dialog shows the selected interpreter. Reviewing a changed script preserves its enabled or disabled state. The manager asks for approval before installing a missing interpreter from [official AutoHotkey releases](https://github.com/AutoHotkey/AutoHotkey/releases). It verifies both the zip and the executable. Downloads and choices remain on the local Mac. A disabled entry never launches. Removing an entry leaves its files alone.

An AutoHotkey tool runs as the user and may access Mac files. Review the whole tool and [the game's third-party app rules](https://www.pathofexile.com/developer/docs). An edited entry script needs renewed approval. Checking that file does not verify included files or other dependencies. Windows APIs, dependencies, game client versions and the script itself all affect compatibility. No script is preselected.

## Rebuild the engine

Use an Apple silicon Mac with macOS 26 or newer, Rosetta for x86-64 processes and the Xcode command line tools. Set aside space for a new build directory and choose a path without spaces. The build runs as your normal user.

```sh
/usr/bin/python3 -EsB engine/build.py "$HOME/poe-wine-build"
```

The build includes 32-bit PE support for the Windows installer alongside the 64-bit game. Use `--win64-only` to build just the x64 engine for an existing game installation. The output is in `~/poe-wine-build/engine`. Keep it separate from downloaded game files and Apple’s toolkit. Logs are in the build folder. The build pins Wine 12.0-rc3 and applies the Mac driver changes and the [game patch](engine/poe2.patch). It checks both the upstream revisions and the assembled Git tree, and checks archive hashes before extraction. Optional `--cache` and `--mirror` paths support offline rebuilds from local inputs.

To verify just the source assembly without compiling Wine, run

```sh
/usr/bin/python3 -IB engine/assemble.py "$HOME/poe-source" "$HOME/Library/Caches/PoE Wine/Sources"
```

## What the patch changes

Wine can avoid repeating work for a stable window. A layout becomes reusable only after Wine acknowledges it. Changes of position, visibility, parent, display, backing scale or surface invalidate the cache. The renderer still requests a fresh drawable. The wait implementation fixes cleanup when a thread exits and protects the handoff between waiters. [WaitProbe.c](tests/WaitProbe.c) exercises handoffs and abandoned mutexes independently of the game.

| Per-process setting | Effect when set to 1 |
| --- | --- |
| `POE_WINE_SURFACE` | Reuse confirmed layout for the game window for at most 125 ms |
| `POE_WINE_WAITS` | Use the direct wait path |
| `POE_WINE_TRACE` | Count Metal display intervals and report drawable timings |
| `POE_WINE_TWO` | Request two drawables on the game layer when tracing or layout reuse is enabled |

The trace measures the interval from requesting and acquiring a drawable to presentation. It cannot measure physical input latency. Compare runs only with a matching area, display, render settings and power state.

## Inputs and license

This repo contains no game, account data or Apple runtime. The user obtains the [official game](https://pathofexile2.com/) and [Apple evaluation environment](https://developer.apple.com/games/game-porting-toolkit/) under their respective terms. Review the license bundled with your exact download. This is a local evaluation project. No permission for general gameplay or redistribution of outside components is implied.

Project source is distributed under the [GNU Lesser General Public License, version 2.1 or later](LICENSE). See [source credits](NOTICE.md) for upstream projects and build inputs.
