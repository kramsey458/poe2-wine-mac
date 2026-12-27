# Source credits and boundaries

The patches in this repository modify Wine and DXMT. They include source context from the following upstream projects and retain their license terms.

- [Wine](https://github.com/wine-mirror/wine) from the Wine project and contributors, LGPL 2.1 or later.
- [Mac driver sources](https://github.com/dappermint/winecx) from CodeWeavers, Wine and contributors. The integration is pinned in [assemble.py](engine/assemble.py).
- [WineCX GPTK](https://github.com/dappermint/winecx-gptk) provides four compatibility patches. The Wine loader, driver and server are built from source.
- The local build obtains [MoltenVK](https://github.com/KhronosGroup/MoltenVK), [Wine Mono](https://github.com/wine-mono/wine-mono) and [Wine Gecko](https://dl.winehq.org/wine/wine-gecko/) directly from their upstream releases.

The [DXMT development tree](labs/dxmt/README.md) contains downstream patches to [DXMT](https://github.com/3Shain/dxmt/tree/f9bff574266e135291e00099de2268738b1f72ce), copyright 2023–2026 Feifan He for CodeWeavers, LGPL 2.1 or later. Local builds also use [MinGW DirectX headers](https://github.com/misyltoad/mingw-directx-headers/tree/9df86f2341616ef1888ae59919feaa6d4fad693d), [LLVM](https://github.com/llvm/llvm-project/tree/llvmorg-15.0.7) and [DirectX Shader Compiler](https://github.com/microsoft/DirectXShaderCompiler). The Finder build requires the pinned Windows DXC archive for its shader probe. Their source trees and binaries are separate inputs. Keep the upstream notices with those inputs. This experiment is for downstream evaluation only.

The separate [Apple D3DMetal launcher](docs/Setup.md) uses an evaluation environment supplied by the user. No Apple evaluation environment is bundled with this project or required to build the DXMT path.

The file-view work was informed by Wine's `test_file_map_large_size` and the [Wine-devel discussion of reserved file views](https://list.winehq.org/hyperkitty/list/wine-devel%40list.winehq.org/message/2V2KDA6OMQ7TKRLU646DGM333OJ6FF7C/). The [implementation notes](docs/FileViews.md) cover the scope and limits of the local design.

[The archive manifest](engine/sources.lock) lists build tools and runtime dependencies by source and SHA-256. Their respective upstream licenses apply. This project distributes source only. A binary distributor would need to review the components separately, retain notices and meet corresponding source obligations.

The names Path of Exile 2, Apple, Metal, CrossOver and AutoHotkey identify their respective products. No endorsement is implied.
