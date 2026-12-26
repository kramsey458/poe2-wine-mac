# PoE 2 performance on an M5 Pro

In this Clearfell comparison, the independent Wine setup displayed more frames per second than CrossOver. The lead varied from **1.7% to 11.5%**. The ordinary relaunch is the most useful result for someone deciding what to install.

## Same game settings, different launch paths

These are development runs from December 25, 2026. Each row combines two windows from one session. The last row repeats the fastest Wine configuration after reopening the app normally, with the optional Wine trace off.

| Setup | First window FPS | Second window FPS | Display intervals | Seconds | Combined FPS |
| --- | ---: | ---: | ---: | ---: | ---: |
| CrossOver, D3DMetal 3, borderless | 61.37 | 60.37 | 2,799 | 45.9832 | 60.87 |
| Wine, Metal 4, three drawables | 64.91 | 63.46 | 2,953 | 46.0081 | 64.18 |
| Wine, Metal 4, two drawables | 65.93 | 64.23 | 2,801 | 42.9998 | 65.14 |
| Wine, Metal 3, two drawables | 68.37 | 67.42 | 3,122 | 45.9832 | 67.89 |
| Wine, Metal 3, normal relaunch | 61.04 | 63.06 | 2,476 | 39.9998 | 61.90 |

**Conditions.** The Mac ran macOS 27 on AC power with Low Power Mode off and its built-in 120 Hz display. The same character stood still at the same Clearfell checkpoint with the same area layout, two companion overlays active and the map closed. The game used DX12 at 3016 × 1702, NIS, dynamic resolution off, high textures and shadows, 16× filtering and global illumination off.

**What changed.** The independent setup used Wine 12.0-rc3, Apple’s 4.0 beta 4 evaluation environment and a native macOS full-screen Space. The [launcher menu](Setup.md#display-and-timing) can request Metal 3 and a shorter queue of two drawable images. These options are separate from the default setup. The comparison covers the whole launch configuration. Run order, background load and temperatures varied, so the data cannot isolate one patch or predict performance on another Mac.

**How we counted.** We used Apple Metal reports for the foreground game process, dropped partial startup and ending reports, and kept complete intervals of the same size and pixel format. Combined FPS is the sum of displayed intervals divided by total seconds. The samples do not measure controller-to-screen delay or combat performance.

## The separate DXMT lab

The launcher above uses Apple’s graphics runtime. The lab experiments with a different DX12 renderer.

- At 3016 × 1702, [overlapping geometry with earlier GPU work](../labs/dxmt/README.md#texture-aware-vertex-scheduling-in-0130) raised displayed FPS from **70.11 to 72.52** across seven complete comparison cycles.
- In a separate [display reconstruction test](../labs/dxmt/Grid.md#local-observations), the renderer scaled 2432 × 1368 to 3008 × 1692 and used lower screen-space shadow detail. This profile delivered **about 101 FPS with the map closed and 99 with it open**. It drew 34.6% fewer source pixels than the output, so those numbers cannot be compared directly with the table above.

[Return to setup](../README.md#set-up-the-launcher)
