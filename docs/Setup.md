# Local setup and recovery

The source includes a Mac launcher and a build recipe. It runs on Apple silicon with Rosetta and the Xcode command line tools. The target is the standalone Windows client and a local evaluation with Apple’s 4.0 beta 4 environment. Check the license in the image you downloaded. Use a build and scripts you trust. Wine can reach Mac files outside the Windows drive.

## Build from a checkout

Start with the [prerequisites](../README.md#1-get-the-prerequisites). From the top of a reviewed checkout, run the following to open the two file pickers.

```sh
./Setup.command
```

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
