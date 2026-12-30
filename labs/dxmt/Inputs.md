# Prepare DXMT inputs

**[Play PoE 2.command](../../README.md#set-up-and-play) does all of this by itself.** Use this page only if you want to do it by hand.

Follow this guide for a **first build** of [PoE 2 Wine for Mac](../../README.md) with DXMT. You won’t need Apple’s evaluation kit or CrossOver. If you already built a DXMT profile, [refresh the renderer](Desk.md#refresh-without-importing-the-game-again) instead of importing the game again.

Before you start, check that you have an **installed standalone Windows x64 client** from [Grinding Gear Games](https://pathofexile2.com/). The folder must include `PathOfExile.exe` and `Content.ggpk`. Steam and native Mac versions are unsupported. If you only have the installer, use **Play PoE 2.command**, which takes the client out of it. Before building, open **DXMT.command** at the root of the checkout, choose **G** and select the game folder. [This optional check](Desk.md#first-use) also verifies the display if you enter **76**. It makes no copy and starts no game.

Keep enough free space for Wine, the compiler tools, the imported game and future patches. You can complete steps 1 and 2 without a game.

Use one reviewed checkout that includes **DXMT.command** and **Start DXMT.command** in `labs/dxmt`. If you cloned the project with the [steps by hand](../../docs/ByHand.md#2-prepare-the-build), stay in that directory. Leave the top-level `Setup.command` for the [Apple launcher](../../docs/Setup.md).

Run commands from the repository root in a native Apple silicon Terminal as a regular user. You need macOS 26+, Rosetta, Xcode Command Line Tools with Swift and the macOS 26+ SDK, Python 3.9+, Git, CMake, Meson and Ninja. If you use Homebrew, the three additional formula names are `cmake`, `meson` and `ninja`. Finder searches the standard system paths, `/opt/homebrew/bin` and `/usr/local/bin`.

## 1. Get the original inputs

Create a fresh **DXMTInputs** folder directly in your home folder. Keep this folder and the installed game on the same local APFS volume as your home folder. Keep build paths simple, without spaces. Save both release assets there, still compressed. Use the exact named files under **Assets** and skip GitHub’s automatic source archives. If a browser expands downloads, save the original archive again without automatic extraction.

| Required file | Publisher release | SHA-256 checked locally |
| --- | --- | --- |
| `llvm-project-15.0.7.src.tar.xz` | [LLVM 15.0.7](https://github.com/llvm/llvm-project/releases/tag/llvmorg-15.0.7) | `8b5fcb24b4128cf04df1b0b9410ce8b1a729cb3c544e6da885d234280dedeac6` |
| `dxc_2026_11_26.zip` | [Microsoft DXC 1.10.2611](https://github.com/microsoft/DirectXShaderCompiler/releases/tag/v1.10.2611) | `c3a3a2ae487b80907671eb2b141749a875fe316f50de228d1bf20eb96374f113` |

The Finder flow requires the Windows DXC ZIP for the DXIL probe. A native Mac `dxc` binary or a game DLL cannot substitute. These Git commands fetch DXMT and its DirectX headers. The last command checks your local files and tools.

```sh
LAB="$HOME/DXMTInputs"
git clone --no-checkout https://github.com/3Shain/dxmt.git "$LAB/dxmt-upstream" &&
git -C "$LAB/dxmt-upstream" checkout --detach f9bff574266e135291e00099de2268738b1f72ce &&
git -C "$LAB/dxmt-upstream" submodule update --init -- include/native/directx &&
/usr/bin/python3 -IB labs/dxmt/check_inputs.py "$LAB"
```

Keep the checkout clean. The DirectX revision is `9df86f2341616ef1888ae59919feaa6d4fad693d`. Leave build outputs outside both Git trees.

## 2. Build Wine and the translator libraries once

The first command after `LAB` fetches pinned Wine sources and dependencies from [the Wine assembler](../../engine/assemble.py) and [the dependency lock](../../engine/sources.lock). It also supplies LLVM-MinGW for compiling Windows DLLs. The second builder uses the local LLVM archive to make separate **x86_64** libraries for the Wine process. Even ordinary Retina mode needs this experiment’s x64 grid Wine build.

```sh
LAB="$HOME/DXMTInputs"
/usr/bin/python3 -IB engine/build.py "$LAB/grid-wine" --lab-grid --win64-only --cache "$LAB/cache" &&
/usr/bin/python3 -IB labs/dxmt/llvm.py --arch x86_64 --archive "$LAB/llvm-project-15.0.7.src.tar.xz" --output "$LAB/llvm-local" &&
/usr/bin/python3 -IB labs/dxmt/check_inputs.py "$LAB" --ready
```

An LLVM prefix from an older `llvm.py` still works, and the local check accepts it. It contains LLVM's internal assertions, so shaders [convert more slowly](README.md#convert-shaders-without-llvms-assertions).

Both builders need new output directories. After an interruption, keep successful outputs and move just the failed output aside before retrying that command. Preserve the entire `grid-wine` folder, including `target` and `llvm/bin`. The local check inspects the Wine receipt, build tools, LLVM version and library presence, and the architecture of LLVMCore. The builders perform the full source and linking checks.

New Wine builds include the [faster query for unused space in growing files](../../docs/FileViews.md#querying-the-unused-address-range). If you already have a working profile, you can keep it. Refreshing the renderer keeps the original Wine files. To try the new Wine code, build a fresh grid engine and use a separate profile. Keep the original folder and its verification hash together.

## 3. Build and start in Finder

Open **DXMT.command** from the root of the checkout in Finder. For a check without a game, choose **I** and select the prepared **DXMTInputs** folder. The menu closes after a successful check. Reopen **DXMT.command** for the build. After the host and folder checks, each missing or invalid input group has a **[FIX]** entry and a suggested repair. If you selected the wrong folder, type **R** to try another. Keep any successful builds.

Close the client and patcher. To keep a profile you already use, choose [**R · Refresh renderer**](Desk.md#refresh-without-importing-the-game-again) and select **DXMTInputs**. The check includes the five Wine libraries that the Windows and Metal link steps use.

For a **new profile**, choose **B** and select two folders in order.

1. The **DXMTInputs** parent containing `grid-wine`, `llvm-local`, `dxmt-upstream` and `dxc_2026_11_26.zip`. The menu checks these together before asking for the game.
2. Your installed [official standalone Windows x64 client](https://pathofexile2.com/) folder containing `PathOfExile.exe` and `Content.ggpk`. The installer, Steam and native Mac versions are unsupported.

Choose **M** if you keep the four build inputs in separate locations. It requests the Wine engine, DXMT checkout, LLVM prefix, DXC ZIP and game individually.

Use **Shift–Command–G** in a picker to enter a path. Press Return for ordinary Retina or enter **76** for [display reconstruction](Grid.md) on a single unmirrored 1512 × 982 point built-in 2× display. Only grid 76 supports the extra [timing choices](Desk.md#frame-timing-on-grid-76). A renderer refresh preserves that selection of display mode. Confirm with **y**. Build compiles DXMT, runs the probes, and imports an independent client copy. Retain the printed `--source-sha256` separately. After verification, choose **S** in **DXMT.command** or open **labs → dxmt → Start DXMT.command** and keep Terminal open. See [the Finder menu](Desk.md) for existing profiles, upgrades and Terminal alternatives.
