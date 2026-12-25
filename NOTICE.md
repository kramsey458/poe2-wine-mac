# Source credits and boundaries

The patch in this repository modifies Wine. It includes source context from the following upstream projects and retains their license terms.

- [Wine](https://github.com/wine-mirror/wine) from the Wine project and contributors, LGPL 2.1 or later.
- [Mac driver sources](https://github.com/dappermint/winecx) from CodeWeavers, Wine and contributors. The integration is pinned in [assemble.py](engine/assemble.py).
- [WineCX GPTK](https://github.com/dappermint/winecx-gptk) provides four compatibility patches. The Wine loader, driver and server are built from source.
- The local build obtains [MoltenVK](https://github.com/KhronosGroup/MoltenVK), [Wine Mono](https://github.com/wine-mono/wine-mono) and [Wine Gecko](https://dl.winehq.org/wine/wine-gecko/) directly from their upstream releases.

[The archive manifest](engine/sources.lock) lists build tools and runtime dependencies by source and SHA-256. Their respective upstream licenses apply. This project distributes source only. A binary distributor would need to review the components separately, retain notices and meet corresponding source obligations.

The names Path of Exile 2, Apple, Metal, CrossOver and AutoHotkey identify their respective products. No endorsement is implied.
