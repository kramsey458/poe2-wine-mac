# PoE 2 Wine for Mac

Play the Windows version of Path of Exile 2 on a Mac with an Apple chip. Free and open source. **The game download in this setup is new, and nobody has run it on a real Mac yet.**

## Set up and play

1. **Check that you have what it needs.** A Mac with an Apple chip (M1 or newer), macOS 26 or newer, 180 GB of free space and a free [Path of Exile account](https://www.pathofexile.com/).
2. **Paste one line.** Press **Command** and **Space**, type **Terminal** and press **Return**. Copy this line, paste it into the window and press **Return**.

   ```sh
   curl -fL https://github.com/kramsey458/poe2-wine-mac/archive/refs/heads/main.tar.gz | tar -xzC ~ && open ~/poe2-wine-mac-main/"Play PoE 2.command"
   ```

   macOS may [block a line that comes from a website](https://support.apple.com/127377). This one downloads this project from GitHub and starts its setup, so choose **Paste Anyway** if you trust it.

   A new window opens. It asks a few questions in the first minute and tells you when you can walk away.
3. **Play.** When the setup is done, the game opens. It should then download itself and ask you to sign in. From then on, press **Command** and **Space**, type **Play PoE 2** and press **Return**.

## Good to know

> [!IMPORTANT]
> **What we haven’t tried:** the game’s own program starting without a game, and its download of about 156 GB. The signature check and the unpacking work with the real installer. The questions of the first minute were only tested with stand-ins. If you try it, [this list](docs/FirstRun.md) shows what we still need to know.

- **You don’t need a Windows PC.** The setup gets the official installer from Grinding Gear Games, checks its signature and takes the game’s own program out of it. That program then has to download the game, about 156 GB.
- **Already have the Windows version on this Mac?** The setup finds it and uses it. It then needs only about 15 GB and skips the big download. Your own folder is never changed. It has to be complete. It’s found in your home folder as `Path of Exile 2`, in this project’s Apple launcher and in CrossOver. Steam and the native Mac version don’t work.
- **How long it takes.** The setup took about 11 minutes on an M5 Pro with a fast connection, and takes longer on other Macs. The game needs about 4 hours at 100 Mbit per second, or half an hour at 1000 Mbit if the servers keep up. Leave the charger plugged in and the lid open.
- **What the first minute asks.** You read the [terms of Grinding Gear Games](https://www.pathofexile.com/legal/terms-of-use-and-privacy-policy) and press one key if you agree. On a new Mac, Apple also asks to install Rosetta and its Command Line Tools.
- **You can stop the setup at any time.** Open **Play PoE 2** again and it goes on where it stopped. The game’s own download should do the same, but that is part of what nobody has tried.
- **To update,** paste the same line again. Your game and your sign-in stay. If the new version can’t be built, the one that worked before starts instead. That works once you’ve started the old version with **Play PoE 2** at least one time. If you use Git, a clean copy in `~/poe2-wine-mac` is updated and one with changes is left alone.
- **The line ends with “does not exist”?** The download from GitHub didn’t work. Check your internet connection and paste the line again.
- **Use the line, not the ZIP.** macOS blocks a file like this if it came through a browser. The line avoids that.
- **Sign in only inside the game.** Nothing here ever asks for your password to the game.
- **Your screen.** The built-in screen of a 14-inch MacBook Pro gets [settings made for its size](#picture-quality-and-frame-timing) and the [settings for smoother fights](#experimental-smoother-fights). Unplug other screens for the setup and whenever you play. All other screens get the normal picture. To play on another screen with that MacBook, [set it up by hand](docs/ByHand.md#play-on-another-screen).
- **What to expect.** We’ve tested on one Mac. Heavy fights still run below 90 FPS.

Everything it makes is in your home folder: `poe2-wine-mac` is the project, `DXMTInputs` holds the parts it builds from, `.poe2-dxmt-lab` holds your game and your sign-in, and the app **Play PoE 2** is in **Applications**. The app is a shortcut that your own Mac makes.

[Set up by hand](docs/ByHand.md) · [Change settings](labs/dxmt/Desk.md) · [See the measurements](docs/Performance.md) · [Already using PoE 2 Wine.app?](docs/Setup.md)

## Why DXMT?

This project is built around **[DXMT](labs/dxmt/)**, an open-source renderer that translates DirectX 12 to Metal. You can build it without CrossOver, a Windows installation or Apple’s Game Porting Toolkit.

Wine lets the Windows game run on macOS. DXMT turns the game’s graphics commands into work the Mac GPU understands. Having the source for both lets us change how draws share GPU work, how shaders compile and when new frames reach the display. The goal is **90 FPS with consistent motion and responsive controls** while keeping fine detail readable.

[CrossOver](https://www.codeweavers.com/crossover) is a paid, supported app for many Windows programs. This project focuses on one game. There’s no launcher fee or subscription. You build it on your own Mac and use your own account.

**DXMT is the direction of development. It’s still a source preview.** Our development builds have run in Clearfell. The first trial of the public Finder setup reached character selection and stalled entering the area. We haven’t verified a complete play session with that setup yet. Keep a working installation while you try it.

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

## Project and license

[DXMT renderer changes](labs/dxmt/README.md) · [Wine window and input work](docs/FrameQueue.md) · [Shader cache work](docs/FileViews.md) · [Apple launcher and optional tools](docs/Setup.md)

The repository contains source and build instructions. It includes no game, account data, prebuilt app or Apple graphics runtime. Project source is [LGPL 2.1 or later](LICENSE). See [source credits and upstream terms](NOTICE.md). This independent project is unaffiliated with Grinding Gear Games, Apple or CodeWeavers.
