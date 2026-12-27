# Finder shortcuts for the independent DXMT lab

These optional scripts belong beside [play.py](play.py) in `labs/dxmt`. They do not install anything in the standard launcher. The helper never asks for account details. Only the official game handles sign-in. This build requires neither the Apple evaluation kit nor a companion app. Use only a reviewed local checkout with the [independent launch prerequisites](Play.md). Local builds require a previously provisioned grid Wine engine and target, pinned DXMT checkout, x86_64 LLVM prefix, pinned DXC ZIP, build tools and your own installed standalone x64 Windows client. The menu does not download missing dependencies.

## Returning to the game

Use **Start DXMT.command** for daily launches. **B** makes a separate game profile, which can prompt for a fresh sign-in. If you already have a profile, use **C** to check it or **U** to reselect it. If the game reports that saved credentials are out of date, opening more profiles will not repair that. Sign in inside the game only.

## First use

Double-click **DXMT.command** in Finder. It opens a Terminal menu. Press a letter and Return.

- **U** selects an existing isolated profile. Choose its folder, then paste the original 64-character source digest retained from your trusted build. The lab checks it before saving. Do not use a hash obtained from an untrusted profile or probe report.
- **I** checks the prepared [DXMTInputs folder](Inputs.md) without opening a profile or requesting a game. Each **[FIX]** group explains what to repair. Type **R** after a failed check to choose a different folder.
- **M** lets you choose the Wine engine, DXMT checkout, LLVM prefix, DXC ZIP and game separately if your build inputs live in different locations.
- **B** builds a new local trial. Close the client and patcher. Choose the **DXMTInputs** parent folder. Once its checks pass, choose the installed standalone game folder. The display prompt defaults to normal Retina. Type 76 only for the supported single 1512 × 982 point built-in 2× display. Confirm to build, run the public probes, prepare a new profile and check it. The active choice changes only when all steps succeed. Allow disk space for the driver build, test prefix, Wine clone, game copy and future patches. Place Wine and the client on the same local APFS volume as your home folder.
- **C** checks the active profile without starting Wine.
- **S** starts the verified profile. For later launches, double-click **Start DXMT.command** directly. Keep Terminal open during play and patching.
- **P** rechecks the preceding profile for this source recipe before switching back. Repeat to reverse the switch.

Build and Use never start the game. A check validates the local runtime and client layout. It cannot establish game compatibility. The profile contains its own installation and settings. This lab covers x64 imports and DX12. Keep personal scripts, helpers and credentials out of build inputs.

## Upgrades and recovery

Keep the previous reviewed checkout while trying a new release. Each launcher recipe gets its own pair of remembered profiles. A recipe change requires a matching build. To return to the older recipe, open the older checkout’s shortcut. Reusing the same directory for a new checkout requires restoring the corresponding source version to run its older profile. The menu never executes a path to a script stored in its settings.

An upgrade creates a new trial and leaves previous files untouched. Close running clients first. A failed or interrupted build may leave a partial trial directory. It will not be selected. No profiles, builds or imported files are removed automatically.

Use **Go → Go to Folder** in Finder and enter `~/.poe2-dxmt-lab` to inspect the private folder. Its settings store just the profile paths and retained digests. Each generated trial has a `driver-build` and a `session` directory. Keep them and any logs private. Back up valuable game changes before deleting a trial. Keep the original digest separately for recovery. If settings are damaged, move the affected settings file aside and use **U** with the independently retained digest. No value in these files is a publisher signature. A program with access to your account can modify private files.

## Terminal use

From the repository root, register a known profile once, then use check or start.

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
