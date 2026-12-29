# PoE 2 Wine for Mac

**A free, open-source project for running the standalone Windows version of Path of Exile 2 on Apple silicon.** We’re building around **[DXMT](labs/dxmt/)**, an open-source renderer that translates DirectX 12 to Metal. You can build this path without CrossOver, a Windows installation or Apple’s Game Porting Toolkit.

[Start with DXMT](#set-up-the-launcher) · [Use a coding agent](#set-up-with-a-coding-agent) · [See the measurements](docs/Performance.md) · [Smoother fights](#experimental-smoother-fights) · [Already using PoE 2 Wine.app?](docs/Setup.md)

> [!IMPORTANT]
> **DXMT is the direction of development. It’s still a source preview.** Our development builds have run in Clearfell. The first trial of the public Finder setup reached character selection and stalled entering the area. We haven’t verified a complete play session with that setup yet. Keep a working installation while you try it.

## Why DXMT?

Wine lets the Windows game run on macOS. DXMT turns the game’s graphics commands into work the Mac GPU understands. Having the source for both lets us change how draws share GPU work, how shaders compile and when new frames reach the display. The goal is **90 FPS with consistent motion and responsive controls** while keeping fine detail readable.

[CrossOver](https://www.codeweavers.com/crossover) is a paid, supported app for many Windows programs. This project focuses on one game. There’s no launcher fee or subscription. You build it locally and supply your own game and account.

## Set up the launcher

**One file does all of it.** You need an Apple silicon Mac with macOS 26 or newer, about 20 GB of free space besides the game and the **installed Windows version** of the game.

1. **Copy the installed game folder from a Windows PC to your home folder** and keep its name, `Path of Exile 2`. On the PC it’s usually in `C:\Program Files (x86)\Grinding Gear Games`. It holds `PathOfExile.exe` and `Content.ggpk`. The standalone version from [pathofexile2.com](https://pathofexile2.com/) works. The installer alone, Steam and the native Mac version don’t. If the game already runs on this Mac through this project’s Apple launcher or CrossOver, skip this step.
2. **Open Terminal, paste this line and press Return.** If macOS offers to install its Command Line Tools, accept, wait until they’re installed and paste the line again. If it says that the folder already exists, double-click the file in that folder instead.

   ```sh
   git clone https://github.com/kramsey458/poe2-wine-mac.git ~/poe2-wine-mac && open ~/poe2-wine-mac/"Play PoE 2.command"
   ```

3. **Wait until the game starts.** The first setup took about 11 minutes on an M5 Pro with a fast connection. Other Macs and slow downloads take longer. A window shows each step. **Stay for the first minute:** on a new Mac, Apple asks whether to install Rosetta. After that it only needs you if it can’t find your game or another screen is in the way. Sign in only inside the game.

**From then on, double-click `Play PoE 2.command` in the `poe2-wine-mac` folder.** It starts the game right away.

- **You can close the window at any time.** The next double-click continues where it stopped.
- **To update,** paste `git -C ~/poe2-wine-mac pull` into Terminal and double-click the file again. Your profile and sign-in stay. If the new renderer can’t be built, the one that worked before starts and the window says so. That needs one start of the old version with this file. If you’ve only used `DXMT.command` so far, keep your old folder until the update has worked.
- **Your own game folder is never changed.** The launcher plays its own copy, which shares disk space with the original until either is patched.
- **Best settings on their own:** a built-in 1512 × 982 point display without a second screen gets [grid 76](#picture-quality-and-frame-timing) and the [settings for smoother fights](#experimental-smoother-fights). All other screens get normal Retina without them. On a 14-inch MacBook Pro, unplug other screens for the setup and whenever you play. If you’d rather play on another screen, [set it up by hand](#set-up-by-hand) and press **Return** for Retina.
- **What to expect:** we’ve tested on one Mac. Heavy fights still run below 90 FPS.

Prefer a ZIP? Choose **Code → Download ZIP** on this page, unpack it in your home folder and double-click `Play PoE 2.command` inside. macOS may block it because it came from a browser. If it does, open **System Settings → Privacy & Security**, scroll down and choose **Open Anyway**. We haven’t tested this way. The line above avoids it.

## Set up by hand

Everything below is the same setup step by step, plus the menu for settings and repairs. You don’t need it if the file above worked. **DXMT.command** opens the menu and uses the same profile.

| What you have | Where to start |
| --- | --- |
| An installed standalone **Windows x64** game folder | Open [**Play PoE 2.command**](#set-up-the-launcher), or follow the DXMT steps below. |
| An existing DXMT profile | Open [**DXMT.command**](labs/dxmt/Desk.md). Choose **C** for a matching build or [**R** to update the renderer](labs/dxmt/Desk.md#refresh-without-importing-the-game-again) from a previous version. |
| The Windows installer only, or an existing **PoE 2 Wine.app** | The [Apple D3DMetal launcher](docs/Setup.md) supports the installer and has its own requirements. |
| No game, just an interest in graphics work | Run the [offline renderer checks](labs/dxmt/Iteration.md) without signing in. |

**Already on DXMT 0.17 through 0.21?** Close the game and choose **R** to update the renderer in your existing profile. Keep the matching checkout and proof for your old build. **B** starts a new profile.

### 1. Get the prerequisites

Use an Apple silicon Mac with macOS 26+, Rosetta, Xcode Command Line Tools with the macOS 26+ SDK, Python 3.9+, Git, CMake, Meson and Ninja. The DXMT import needs an installed [standalone Windows client](https://pathofexile2.com/) containing `PathOfExile.exe` and `Content.ggpk`. Steam, the native Mac client and the installer alone won’t work for this path.

### 2. Prepare the build

Open Terminal as a regular user. Use a fresh folder on the same local APFS volume as the installed client and your home directory.

```sh
git clone https://github.com/kramsey458/poe2-wine-mac.git
cd poe2-wine-mac
```

**Check your game folder first.** Open **DXMT.command** at the top of the checkout. Choose **G**, select the installed game folder and press **Return** for Retina. This checks the client type, archive and volume before any build or game import. If you opt into [grid 76](#picture-quality-and-frame-timing), it also checks the display. No account is needed.

Follow [**Prepare DXMT inputs**, steps 1 and 2](labs/dxmt/Inputs.md) to get the pinned compiler archives and DXMT source, then build Wine and LLVM. This is the longest part of first setup. The Finder menu checks these inputs and builds the renderer. It doesn’t fetch missing tools.

### 3. Build once and launch from Finder

1. Close the game and patcher. Open **DXMT.command** again. Choose **I** and select `~/DXMTInputs` to check your build.
2. Reopen the menu. Choose **B**, select **DXMTInputs**, then the installed Windows game folder. Press **Return** for normal Retina or see [grid 76](#picture-quality-and-frame-timing) before choosing. Confirm with **y**. Save the printed source digest. This creates an independent profile and game copy.
3. Open **DXMT.command** and choose **S**, or double-click **labs → dxmt → Start DXMT.command**. Keep Terminal open. Sign in only inside the game. Use either shortcut next time.

For a graphics update use **R**, then **C** to verify. **V** restores the preceding renderer. **B** creates another profile and can require another sign-in. See the [Finder and recovery guide](labs/dxmt/Desk.md) or [terminal instructions](labs/dxmt/Play.md).

**Switching from the Apple launcher?** Keep both installations separate. The top-level `Setup.command`, `Update.command` and `Rollback.command` manage only the [Apple launcher](docs/Setup.md). They won’t install or update DXMT. The Apple app’s profile and optional tools don’t transfer to DXMT.

## Picture quality and frame timing

Start with **Retina**. If you have a single unmirrored built-in 1512 × 982 point display at 2×, you can choose **76** during profile creation. [Grid 76](labs/dxmt/Grid.md) draws at 2432 × 1368 and reconstructs the picture at 3008 × 1692. This can soften text or shimmer in motion. Use Retina for a TV, an external display or mirroring.

On grid 76, [**T · Timing**](labs/dxmt/Desk.md#frame-timing-on-grid-76) offers **Responsive** to limit how far the CPU runs ahead or **Smooth** to reduce uneven motion at the cost of some extra delay. Choose **Standard** to return to the default.

If thin lines shimmer as you move on grid 76, try [**F · Picture filter**](labs/dxmt/Desk.md#picture-filter-on-grid-76) → **2 · Stable**. It uses the same resolution. **1 · Original** restores the default.

**New in 0.24.0** · DXMT does less CPU work when objects change between draws. This update also fixes missing geometry and a crash risk when several threads prepare buffer views. [Refresh your profile](labs/dxmt/Desk.md#refresh-without-importing-the-game-again) to get the fixes. If a fight still freezes, [record a short timing report](labs/dxmt/Play.md#investigating-pauses) to see where the wait happens.

Try [**H · Shader compilation**](labs/dxmt/Desk.md#shader-reuse) → **2 · Reuse** if new effects cause hitches. It shares compiled shaders and depth settings and skips unused work when preparing texture transfers. **4 · Parallel** is a separate experiment for new shaders and can slow some workloads. **1 · Off** is the default. Neither option changes your graphics settings.

## How fast is it?

On one M5 Pro, overlapping GPU work in DXMT increased displayed throughput from **70.11 to 72.52 FPS** at 3016 × 1702 in a stationary Clearfell scene. A different profile reached **100.5 FPS with the map closed and 97.1 with it open** using grid 76 and lower screen-space shadow detail. That profile shades 34.6% fewer pixels than the output contains.

In another development session the same settings delivered **99.8 FPS before an encounter and 64.0 FPS during the fight**. The GPU work per frame nearly doubled. Playable results depend on the scene. The public Finder launch path and controller response still need in-game testing. [Measurements, limits and earlier CrossOver comparison](docs/Performance.md).

## Experimental: smoother fights

The current source includes a set of experiments against uneven motion, short freezes and heavy effects in combat. **On grid 76 they’re on by default.** Build or [refresh your profile](labs/dxmt/Desk.md#refresh-without-importing-the-game-again) to get them. Normal Retina plays as before.

**To turn them off,** open **DXMT.command** and press **E** → **2 · Off**, or run `./DXMT.command fights off`. The game then starts with the same settings as before. [What is in the set](labs/dxmt/README.md#smoother-fights-by-default-on-grid-76).

| Goal | What it does | State |
| --- | --- | --- |
| Even motion | [`steady-headroom`](labs/dxmt/README.md#steady-brightness) stops macOS from changing the brightness range when a banner or the Dock appears over the game | No brightness changes in one session of real play |
| Cheaper fights | `fights3` makes effect shaders do less work for pixels and vertices that don’t change the picture | One part of it, cheaper effect trails, was measured during real fights and made heavy frames slightly faster. The set as a whole hasn’t been compared yet |
| Younger frames | [`fresh-pacing`](labs/dxmt/README.md#fresh-pacing) starts a frame later when the GPU still has work left | Works in a test window and was on during one evening of play. Its effect in fights is still open. **T · Timing** → Responsive or Smooth replaces it |
| Shorter loading hitches | `stage-store-lasting` keeps converted shaders on disk between launches and renderer updates, up to 4 GB | Kept shaders matched new ones in the game. The effect on loading hasn’t been measured |
| Fewer single late frames | They come with a jump in the GPU driver’s memory for geometry | A likely trigger is found. There’s no fix yet |

A first session with these options, including large fights, felt smooth to the person playing. **That’s one Mac, one player and one evening.** Heavy fights still run below 90 FPS, and the first launch can hitch more while shaders are converted again. If the picture looks wrong or a fight feels worse, turn the set off and compare. The names in the table are options of a [test session](labs/dxmt/Capture.md), which runs in a separate copy of an installed DXMT profile and turns on only what you name. [Pull request #20](https://github.com/kramsey458/poe2-wine-mac/pull/20) has the state of every experiment, including the ones that didn’t work.

Want to know what slows down your own fights? [Record a session](labs/dxmt/Capture.md). The recording holds numbers only and stays on your Mac.

## Set up with a coding agent

Copy this into a local coding agent on your Mac.

```text
Help me build the DXMT path from https://github.com/kramsey458/poe2-wine-mac.
Use a clean checkout. Read README.md, labs/dxmt/Inputs.md and labs/dxmt/Desk.md.
Check the Mac, tools, free space, APFS volume and installed Windows x64 client.
If I already have a DXMT profile, use the menu's C check before any changes.
Keep my existing game and profiles. Prefer R for a renderer refresh.
For a new build, run ./DXMT.command check-client --game with my installed
game folder as the argument. Check existing inputs before downloading.
Follow the pinned revisions and hashes. Run the readiness check from step 2 of Inputs.md. Let me choose the client folder and confirm the
build. Use Retina unless I request grid 76 and my display qualifies.
Finish with ./DXMT.command check and show me the start shortcut.
Leave sign-in to me. Don't run the root Setup.command, enter credentials,
use sudo, change Mac security settings or upload my files or logs.
```

## Project and license

[DXMT renderer changes](labs/dxmt/README.md) · [Wine window and input work](docs/FrameQueue.md) · [Shader cache work](docs/FileViews.md) · [Apple launcher and optional tools](docs/Setup.md)

The repository contains source and build instructions. It includes no game, account data, prebuilt app or Apple graphics runtime. Project source is [LGPL 2.1 or later](LICENSE). See [source credits and upstream terms](NOTICE.md). This independent project is unaffiliated with Grinding Gear Games, Apple or CodeWeavers.
