# DXMT in Finder

To set everything up and play, open [**Play PoE 2.command**](../../README.md#set-up-the-launcher). Use this menu to change settings, or to start, check and update one independent DXMT profile by hand. For a first build, [prepare DXMTInputs](Inputs.md) before opening **DXMT.command**. For an existing profile, go straight to [returning to the game](#returning-to-the-game). The Finder workflow is a source preview. [See what has been verified](../../docs/Performance.md#dxmt-in-clearfell).

Open **DXMT.command** at the top of the checkout or under **labs → dxmt**. Both open the same menu. Keep the shortcuts in the checkout alongside their scripts. The menu checks local inputs and never asks for account details. Only the game handles sign-in. It doesn’t need the Apple evaluation kit, CrossOver or any companion app. The [Apple launcher](../../docs/Setup.md) remains separate.

## Returning to the game

Use **Start DXMT.command** to open the selected profile. For a graphics update, use [**R · Refresh renderer**](#refresh-without-importing-the-game-again). **B** makes a separate game profile, which can prompt for a fresh sign-in. If you already have a profile, use **C** to check it or **U** to reselect it. If the game reports that saved credentials are out of date, opening more profiles will not repair that. Sign in inside the game only.

## First use

Double-click **DXMT.command** in Finder. It opens a Terminal menu. Press a letter and Return.

- **G** checks an installed standalone Windows x64 client before you spend time on the toolchain. Choose its folder, then press Return for Retina or type **76** to check the display too. The check reads the executable header, checks for the game archive and compares the game and home volumes. It does not verify the archive contents, launch Wine or create a profile. Build repeats the check before compiling the driver and verifies the inputs again before import.
- **U** selects an existing isolated profile. Choose its folder, then paste the original 64-character source digest retained from your trusted build. The lab checks it before saving. Do not use a hash obtained from an untrusted profile or probe report.
- **I** checks the prepared [DXMTInputs folder](Inputs.md) without opening a profile or requesting a game. Each **[FIX]** group explains what to repair. Type **R** after a failed check to choose a different folder.
- **M** lets you choose the Wine engine, DXMT checkout, LLVM prefix, DXC ZIP and game separately if your build inputs live in different locations.
- **B** builds a new local trial. Close the client and patcher. Choose the **DXMTInputs** parent folder. Once its checks pass, choose the installed standalone game folder. The display prompt defaults to normal Retina. Type 76 only for the supported single 1512 × 982 point built-in 2× display. Confirm to build, run the public probes, prepare a new profile and check it. The active choice changes only when all steps succeed. Allow disk space for the driver build, test prefix, Wine clone, game copy and future patches. Place Wine and the client on the same local APFS volume as your home folder.
- **C** checks the active profile without starting Wine.
- **S** starts the verified profile. For later launches, double-click **Start DXMT.command** directly. Keep Terminal open during play and patching.
- **P** rechecks the preceding profile for this source recipe before switching back. Repeat to reverse the switch.

Build and Use never start the game. A check validates the local runtime and client layout. It cannot establish game compatibility. The profile contains its own installation and settings. This lab covers x64 imports and DX12. Keep personal scripts, helpers and credentials out of build inputs.

## Picture filter on grid 76

Close the game, open **DXMT.command**, then choose **F**. Press **2 · Stable** for steadier edges in motion, or **1 · Original** for the existing filter. Choose **C** to check the selection. Start the same profile as usual. Changing this preference does not install another copy of the game.

Stable adjusts fine lines and colored edges in the last draw. Some low-contrast details may look softer. [See the measurements and limits](Grid.md#stable-filter). Retina keeps the original presentation path. The choice is saved for one profile and renderer version and resets to Original on a new build.

The command-line equivalent is `python3 -IB labs/dxmt/desk.py filter stable` or `python3 -IB labs/dxmt/desk.py filter original`.

## Smoother fights on grid 76

A verified grid 76 profile uses a set of experiments for heavy fights by default. They make effects cheaper, start frames later when the GPU has work left, and keep converted shaders on disk, up to 4 GB for each profile. [What is in the set, and what we know about it](README.md#smoother-fights-by-default-on-grid-76).

To turn it off, close the game, open **DXMT.command**, press **E**, then **2 · Off**. **1 · On** turns it on again. The choice is saved for one profile and renderer version, and a new build starts with **On**. Press **C** to check what will run. Ordinary Retina profiles never use the set, whatever you pick.

The command-line equivalent is `python3 -IB labs/dxmt/desk.py fights off` or `python3 -IB labs/dxmt/desk.py fights on`. Turning it off keeps the shaders on disk. To free that space, delete `Home/Shaders/stages` in the profile while the game is closed.

## Frame timing on grid 76

With a verified grid 76 profile, open **DXMT.command**, press **T** and pick a number. This checks the selection without opening the game. **Start DXMT.command** remembers it for that profile and exact renderer build. Press **C** to check what will run.

| Pick | When to use it | What changes |
| --- | --- | --- |
| 1 · Standard | Start here. Also works on ordinary Retina profiles. | On grid 76, [fresh pacing](README.md#fresh-pacing) starts a frame later when the GPU has work left. With [**E · Off**](#smoother-fights-on-grid-76) and on Retina, the original frame timing stays. |
| 2 · Responsive | Try this first if controls feel delayed. | Lets the CPU start a little later when the GPU consistently has work queued. |
| 3 · Smooth | Try this if motion hitches while the frame counter looks healthy. | Asks Metal to present on a display tick. Frames can arrive more evenly while carrying slightly older input. |

**2** and **3** replace fresh pacing. The rest of the settings for fights stays on. Select **1** to undo the change. A fresh build starts in Standard. Restoring a previously selected renderer also restores its timing preference for this profile. Changing timing keeps the same profile, render resolution, shaders and game files. The Apple launcher keeps its own timing preferences.

The command-line equivalent of choosing **2** is `python3 -IB labs/dxmt/desk.py timing responsive`. Other choices are `smooth` and `standard`. The optional modes need a verified grid 76 profile. The checker refuses to apply them to ordinary Retina profiles.

## Shader reuse

Select a profile first, close the client and open **DXMT.command**. **H · Shader compilation** offers two ways to reduce work when the game creates a new graphics pipeline. Start with **2** to try reuse on its own.

| Key | Choice | What happens on the next launch |
| --- | --- | --- |
| **1** | **Off** | Default. Translate every stage normally. Use this to undo the experiment. |
| **2** | **Reuse** | Keep recently compiled vertex and pixel functions in memory. Use a match only when the shader and its compilation settings agree. |
| **3** | **Verify** | Compile everything normally and compare matching entries. This diagnostic can make loading slower. |
| **4** | **Parallel** | Try translating both new stages together. This can cost time if several threads are already creating pipelines. |
| **5** | **Reuse + parallel** | Reuse exact matches and try pairing eligible misses. |

The menu checks the local build before saving. **C** shows the selected mode. **Start DXMT.command** remembers it separately for each profile and renderer. A new build starts with reuse off. This works on Retina and grid 76, independently of **T**. It does not copy the cache to another launch or change graphics quality settings. The [shaders kept on disk](README.md#converted-shaders-across-launches) belong to **E** and are separate. While **3 · Verify** is selected, they stay unused.

**2** and **5** also reduce [command allocator setup](patches/44-allocator-reuse.patch) and share [common depth-test states](patches/45-depth-reuse.patch) on builds with those changes. Use **1** to restore the defaults. **3** and **4** keep ordinary allocation and depth setup.

[What the offscreen result means](../../docs/Performance.md#repeated-shader-compilation) · [Run the pipeline checks](RUN.md#graphics-pipeline-reuse)

## Refresh without importing the game again

**R · Refresh renderer** is for an existing profile. Close the game and patcher. Choose the prepared **DXMTInputs** folder. The menu builds and tests a driver separately and then replaces only the DX12 modules in the same Wine installation. Your game files, registry, display selection and documents stay in place. A refresh does not open the game. Use **Start DXMT.command** when you want to play.

- **V · Restore previous renderer** swaps the last two drivers for this profile.
- **O · Restore original renderer** returns to the first registered driver even after multiple refreshes.
- **X · Recover** completes an interrupted switch. Until recovery finishes, the menu blocks new launches. Keep the files in place, free space if needed and repeat **X**. If the problem was a moved directory, return it to its original path.
- **P · Previous profile** changes which installation you use. Choose **V** to undo a graphics update in your current installation.

**Updating to 0.24.0 from 0.17 through 0.23?** Use **R** to rebuild the Windows libraries and their matching Mac bridge together. The menu checks the current selection first. When there is no selection or current build, it searches for a compatible prior profile starting with the most recent recognized recipe. Check the path it prints before rebuilding.

The first refresh of a menu-built trial expects the matching `driver-build` folder next to `session`. The driver must match your saved build digest and the same x64 grid Wine engine. A different Wine build needs its own trial. A renderer update keeps the profile but cannot renew an expired sign-in. Enter account details only in the game.

Keep the matching source checkout for each driver you may restore. Each source recipe has its own two profile selections. A restored older renderer may require opening the older checkout’s shortcut. The menu will tell you when the selected version differs. No saved setting selects a script to execute.

### Storage and interruption

In Finder use **Go → Go to Folder** and enter `~/.poe2-dxmt-lab`. The private folder stores your profiles, build digests, the selected profile and the progress of an interrupted update. The `renderer-packages` directory retains a checked copy of each driver and its receipt, independent of temporary build folders. A driver contains five files. The companion test DLL stays in this directory. The updater installs the three DX12 DLLs in two places and one Metal bridge.

Keep these records private. They establish continuity with your approved local build. They cannot authenticate a third-party binary. Never delete or edit a journal to get past a failed check. An incomplete update blocks launch by replacing the profile receipt while the driver is mixed. Recovery uses the last committed driver. Keep enough space for the temporary build and rollback. Retained packages are not removed automatically.

### External profiles

For a profile originally selected with **U**, register its original package once before the first refresh. Use the digest printed by the builder and kept separately. The command below assumes you already selected this exact profile and digest with **U**.

```sh
python3 -IB labs/dxmt/controller.py register --profile "$PROFILE" \
  --build "$ORIGINAL_BUILD" --source-sha256 "$SOURCE_SHA"
```

For a profile created with **B**, skip registration. The following commands refresh the active renderer and check it without launching the game.

```sh
python3 -IB labs/dxmt/desk.py refresh --inputs "$HOME/DXMTInputs"
python3 -IB labs/dxmt/desk.py check
```

Use `desk.py restore`, `desk.py original` or `desk.py recover` for the corresponding menu actions.

## Record a slow fight

`./DXMT.command capture` starts the selected profile once with a numeric GPU recorder. The next start has it off again. `./DXMT.command compare` shows the last two recordings side by side. [Record freezes and what a fight costs](Capture.md) explains the result and shows how to record from a copy of the installed DXMT Preview.

## Terminal use

From the repository root, set `GAME_DIRECTORY` to the path of your installed client. Check it before preparing any toolchain inputs. Add `--grid-76` to include the display check.

```sh
./DXMT.command check-client --game "${GAME_DIRECTORY:?Set GAME_DIRECTORY to the installed Windows client folder}"
```

To register an existing profile from a trusted build, set `PROFILE` and `SOURCE_SHA` once, then use check or start.

```sh
python3 -IB labs/dxmt/desk.py use --profile "$PROFILE" --source-sha256 "$SOURCE_SHA"
python3 -IB labs/dxmt/desk.py check
python3 -IB labs/dxmt/desk.py start
```

For a new trial with the prepared folder layout, run the following command after closing the game and patcher.

```sh
python3 -IB labs/dxmt/desk.py bundle --inputs "$HOME/DXMTInputs" --game "$GAME_DIRECTORY"
```

For separate input paths, use the existing build command.

```sh
python3 -IB labs/dxmt/desk.py build --engine grid-wine/engine \
  --upstream dxmt-upstream --llvm llvm-local/prefix \
  --dxc dxc_2026_11_26.zip --game "$GAME_DIRECTORY"
```

Optionally add `--grid-76`. Use this terminal path if Finder blocks a downloaded command or if your build tools are on a custom PATH. Finder uses the macOS system tools and standard Homebrew locations. Run `python3 -IB labs/dxmt/InputsCheck.py` and `python3 -IB labs/dxmt/DeskCheck.py` for the synthetic input and menu tests. They mock external programs and do not test real Finder dialogs, Wine startup or game behavior.
