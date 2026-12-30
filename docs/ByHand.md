# Set up by hand

**[Play PoE 2](../README.md#set-up-and-play) does all of this by itself.** This page is the same setup step by step, plus the menu for settings and repairs. **DXMT.command** opens the menu and uses the same profile.

| What you have | Where to start |
| --- | --- |
| No game yet, or an installed standalone **Windows x64** game folder | Open [**Play PoE 2.command**](../README.md#set-up-and-play). With an installed game you can also follow the steps below. |
| An existing DXMT profile | Open [**DXMT.command**](../labs/dxmt/Desk.md). Choose **C** for a matching build or [**R** to update the renderer](../labs/dxmt/Desk.md#refresh-without-importing-the-game-again) from a previous version. |
| An existing **PoE 2 Wine.app** | It stays separate. See the [Apple D3DMetal launcher](Setup.md). |
| No game, just an interest in graphics work | Run the [offline renderer checks](../labs/dxmt/Iteration.md) without signing in. |

**Already on DXMT 0.17 through 0.21?** Close the game and choose **R** to update the renderer in your existing profile. Keep the matching checkout and proof for your old build. **B** starts a new profile.

## 1. Get the prerequisites

Use an Apple silicon Mac with macOS 26+, Rosetta, Xcode Command Line Tools with the macOS 26+ SDK, Python 3.9+, Git, CMake, Meson and Ninja. The DXMT import needs an installed [standalone Windows client](https://pathofexile2.com/) containing `PathOfExile.exe` and `Content.ggpk`. Steam and the native Mac client won’t work for this path. If you only have the installer, use [Play PoE 2](../README.md#set-up-and-play), which takes the client out of it.

## 2. Prepare the build

Open Terminal as a regular user. Use a fresh folder on the same local APFS volume as the installed client and your home directory.

```sh
git clone https://github.com/kramsey458/poe2-wine-mac.git
cd poe2-wine-mac
```

**Check your game folder first.** Open **DXMT.command** at the top of the checkout. Choose **G**, select the installed game folder and press **Return** for Retina. This checks the client type, archive and volume before any build or game import. If you opt into [grid 76](../README.md#picture-quality-and-frame-timing), it also checks the display. No account is needed.

Follow [**Prepare DXMT inputs**, steps 1 and 2](../labs/dxmt/Inputs.md) to get the pinned compiler archives and DXMT source, then build Wine and LLVM. This is the longest part of first setup. The Finder menu checks these inputs and builds the renderer. It doesn’t fetch missing tools.

## 3. Build once and launch from Finder

1. Close the game and patcher. Open **DXMT.command** again. Choose **I** and select `~/DXMTInputs` to check your build.
2. Reopen the menu. Choose **B**, select **DXMTInputs**, then the installed Windows game folder. Press **Return** for normal Retina or see [grid 76](../README.md#picture-quality-and-frame-timing) before choosing. Confirm with **y**. Save the printed source digest. This creates an independent profile and game copy.
3. Open **DXMT.command** and choose **S**, or double-click **labs → dxmt → Start DXMT.command**. Keep Terminal open. Sign in only inside the game. Use either shortcut next time.

For a graphics update use **R**, then **C** to verify. **V** restores the preceding renderer. **B** creates another profile and can require another sign-in. See the [Finder and recovery guide](../labs/dxmt/Desk.md) or [terminal instructions](../labs/dxmt/Play.md).

**Switching from the Apple launcher?** Keep both installations separate. The top-level `Setup.command`, `Update.command` and `Rollback.command` manage only the [Apple launcher](Setup.md). They won’t install or update DXMT. The Apple app’s profile and optional tools don’t transfer to DXMT.

## Play on another screen

This is only needed on a 14-inch MacBook Pro. The setup waits there until the built-in screen is alone, because its best settings work on no other screen. To use an external screen or a TV with the normal picture instead:

1. Unplug the other screen for the first minute of [the setup](../README.md#set-up-and-play). Plug it in again when the window says that you can walk away.
2. The setup builds everything, gets the game and then waits at **Choosing the best picture for your screen**. Close that window.
3. Open **DXMT.command** in the `poe2-wine-mac` folder. Choose **B**, then **DXMTInputs**, then your installed game folder. Without one, choose the folder **new-game** inside **DXMTInputs**.
4. Press **Return** for Retina and confirm with **y**. From then on, **Play PoE 2** starts this profile. We haven’t tried this way with a new game yet.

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
