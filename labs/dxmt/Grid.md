# Grid 76 and display reconstruction

This optional DXMT mode separates the resolution used for shading from the size of the final Metal image. For normal Retina rendering, press Return at the display prompt. To try grid 76 on the supported display, follow the [Finder guide](Desk.md#first-use) and choose **76** during profile creation. Both profiles use the DXMT grid build of Wine. The [Apple launcher](../../docs/Setup.md) uses a separate Wine build.

The [performance results](../../docs/Performance.md#dxmt-in-clearfell) include both full-resolution and reconstructed development runs. Frame timing and display mode are independent choices. **T** in the menu changes timing on an existing grid 76 profile. It cannot change that profile’s resolution.

## How it works

On the tested built-in display, a 1504 × 846 point client covers 3008 × 1692 backing pixels. Wine and **every process in the prefix** use `POE_WINE_PIXEL_GRID=76/47` and Retina mode for the entire session. The client then sees 2432 × 1368 pixels. Pointer warps, relative input, clipping, screen bounds and companion windows must use the same conversion. For example, the 1512 × 982 point desktop rounds to 2445 × 1588. Recheck the display before starting a new session. Do not opt into this layout on an external display, with mirroring, or after a resolution change.

Set `DXMT_LAB_EDGE=1` on the DX12 client to reconstruct the larger drawable. The eligible backbuffer has size 32n × 18n for an integer numerator n from 68 through 90 over 47, one sample, RGBA8 or BGRA8 UNORM and full-range SDR G22 P709. The presenter records `LABGRID` and `LABSIZE` in the diagnostic log. Other swapchains keep their own dimensions. Exit all clients and unset both variables to return to ordinary coordinates.

The existing presentation draw samples the four nearest texels and four bilinear neighbors. It normalizes the cubic weights independently along each axis and clips the result to the local color range. A failed reconstruction pipeline falls back to linear filtering. There is no previous-frame history, extra full-frame render target or generated frame.

At 76/47 there are 34.6% fewer source pixels than backing pixels. Thin lines, distant objects and game text can soften or shimmer in motion. A reconstruction filter cannot recover detail the game did not draw. The experiment also used lower screen-space shadow resolution. It retained high textures, 16× filtering, high sun shadows and disabled dynamic resolution.

## Stable filter

Choose [**F → 2**](Desk.md#picture-filter-on-grid-76) in the menu, or add `--filter stable` to a grid 76 game launch. This sets `DXMT_LAB_STABLE=1` only for that game process. Original remains the default. If creating the Stable pipeline fails, the driver tries Original before the existing linear fallback.

[Patch 41](patches/41-stable-grid.patch) changes the final Metal draw. The four center texels interpolate linearly. The same four outer taps shape fine detail. A weak signal around the center or a strong contrast within it reduces sharpening. Applying the same gain to red, green and blue prevents the channels from sharpening by different amounts at a colored edge. No frame history, extra pass or additional sample is needed.

### What changed on the test Mac

We measured error in how much the picture changes between frames, compared with reference motion. Smaller values mean a closer match. These are offscreen Metal scenes, measured in 8-bit color codes.

| Moving detail | Original | Stable |
| --- | ---: | ---: |
| Antialiased strokes and sparks, 304 pixels wide | 12.03 | 11.84 |
| Antialiased diagonals | 39.31 | 39.12 |
| Point-sampled diagonals | 79.99 | 76.56 |
| Antialiased grass | 6.29 | 6.19 |
| Point-sampled grass | 20.51 | 20.22 |

The change has limits. Static error on antialiased grass rose from 8.02 to 8.06. Both filters kept the 99th percentile color error on saturated two-color strokes to one code value. On the point-sampled strokes and sparks, simple linear filtering had less motion error than either filter.

In separate 2432 × 1368 to 3008 × 1692 draws, both filters took about 0.24 ms per draw on an M5 Pro. This is the cost of reconstruction alone. The [motion check](Iteration.md#check-moving-detail-offscreen) exercises the embedded shader. We haven't measured the new filter during play.

## Build and check

Use the tools, pinned DXMT checkout and x86_64 LLVM prefix in [the source build](README.md#reproduce-the-source-build). Run these commands from the repository root using fresh directories. Use `--win64-only` for a 64-bit client and 64-bit companions. Omit it for a dual-architecture Wine build. The companion option builds a matching D3D11 module for separate utilities. The game still uses DX12.

```sh
python3 -I engine/build.py grid-wine --lab-grid --win64-only
export PATH="$PWD/grid-wine/llvm/bin:$PATH"
export MACOSX_DEPLOYMENT_TARGET=26.0
python3 -I labs/dxmt/build.py --upstream dxmt-upstream --llvm llvm-local/prefix \
  --wine-build grid-wine/target --output grid-dxmt --companion
python3 -I labs/dxmt/tests/GridCheck.py grid-wine/wine
xcrun clang++ -O3 -Wall -Wextra -Werror -fobjc-arc -std=c++20 \
  -framework Metal -framework Foundation -Igrid-dxmt/experiment/src/dxmt \
  labs/dxmt/native/reconstruct.mm -o grid-dxmt/test-reconstruction
MTL_DEBUG_LAYER=1 grid-dxmt/test-reconstruction
```

Copy the 64 hexadecimal digits from the trusted local builder's `--bridge-sha256` line into `BRIDGE`. The probe runs in a disposable copy of the engine. It checks that the 64-bit companion can create a device, in addition to the [DX12 probes](RUN.md).

```sh
python3 -I labs/dxmt/run.py --lab-grid --engine grid-wine/engine --build grid-dxmt \
  --bridge-sha256 "${BRIDGE:?use the local source build digest}" \
  --dxc dxc_2026_11_26.zip --scratch grid-probes
```

The grid test compiles the driver's actual coordinate helpers at all 23 numerators. The native Metal test covers eight images including constant colors, hard edges, fine lines and a repeated pattern. Mode 3 is Original and mode 4 is Stable. Both checks run without a game or sign-in. The Wine probes exclude the screen grid so their pixel references remain comparable.

## Local observations

One development build on an M5 Pro recorded 2400 drawable callbacks in 23.68 seconds in a stationary Clearfell scene and 2310 in 23.42 seconds with the map open. That is about 101 and 99 presentations per second. About 0.7% of the measured display intervals in the sampled windows exceeded 25 ms. This is a throughput sample for the whole profile. It cannot establish the isolated gain of the filter, quality in motion or performance in a crowded encounter.

That build enabled `DXMT_LAB_COMPUTE`, `DXMT_LAB_TILES`, `DXMT_LAB_COLOR`, `DXMT_LAB_LEAD`, `DXMT_LAB_HEAP_LEAD`, `DXMT_LAB_TEXTURE_LEAD`, `DXMT_LAB_BUFFER_GROUPS`, `DXMT_LAB_PIXEL_LOOPS` and `DXMT_LAB_QUAD_EXIT` with value `1`, plus `DXMT_LAB_DISTRIBUTE=wide`. It ran with a two-drawable queue. The data predates a correction to the initial desktop bounds and fractional mouse motion. The experiment remains optional.
