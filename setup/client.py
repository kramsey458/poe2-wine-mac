"""Prepare a local standalone client without importing any user profile."""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
import shutil
import struct

GAME = Path("Games/Path of Exile 2")
INSTALLER = Path("Setup/PathOfExile2Installer.exe")
CONFIG = Path("Documents/My Games/Path of Exile 2/poe2_production_Config.ini")
# Never copy a prefix, logs, account files, local mods, filter files or generic
# DLLs from the source directory. Let the official patcher supply new files.
FILES = (
    "Client.exe", "Content.ggpk", "PathOfExile.exe", "PathOfExile_x64.exe",
    "PackCheck.exe", "HashCache.dat", "signature.bin", "GFSDK_Aftermath_Lib.x64.dll",
    "bink2w64.dll", "d3dcomp_47_x64.dll", "d3dcompiler_47_ggg.dll", "dxcompiler.dll",
    "dxil.dll", "fmod.dll", "fmodstudio.dll", "libxell.dll", "libxess.dll",
)
FOLDERS = {
    "D3D12": ("D3D12Core.dll", "d3d12SDKLayers.dll"),
    "Streamline": (
        "NvLowLatencyVk.dll", "amd_fidelityfx_loader_dx12.dll", "amd_fidelityfx_loader_vk.dll",
        "amd_fidelityfx_upscaler_dx12.dll", "amd_fidelityfx_upscaler_vk.dll", "nvngx_dlss.dll",
        "sl.common.dll", "sl.dlss.dll", "sl.interposer.dll", "sl.nis.dll", "sl.pcl.dll", "sl.reflex.dll",
    ),
    "Redist": (
        "Kanit_OFL.txt", "M_Plus_OFL.txt", "Noto_Sans_JP_OFL.txt", "Noto_Sans_SC_OFL.txt",
        "Thasadith_OFL.txt", "apacheLicense.txt", "brotliLicense.txt", "cURLLicense.txt", "ggdh",
    ),
}


def regular(path):
    if not path.is_file() or path.resolve() != path or path.stat().st_size == 0:
        raise ValueError("Missing or linked file: " + path.name)


def machine(path):
    regular(path)
    with path.open("rb") as f:
        header = f.read(64)
        if len(header) == 64 and header[:2] == b"MZ":
            offset, = struct.unpack_from("<I", header, 60)
            f.seek(offset)
            pe = f.read(6)
            if len(pe) == 6 and pe[:4] == b"PE\0\0":
                return int.from_bytes(pe[4:], "little")
    raise ValueError("Expected a standalone Windows program.")


def identify(path):
    if path.is_dir():
        regular(path / "Content.ggpk")
        if machine(path / "PathOfExile.exe") != 0x8664 or (path / "steam_api64.dll").exists():
            raise ValueError("Choose the standalone x64 game directory.")
        return "import"
    if path.name.lower() == INSTALLER.name.lower() and machine(path) in (0x14c, 0x8664):
        return "installer"
    raise ValueError("Select the official standalone Windows installer or its installed game folder.")


def import_client(source, drive):
    if identify(source) == "installer":
        dest = drive / INSTALLER
        dest.parent.mkdir()
        shutil.copyfile(source, dest)
        return
    game = drive / GAME
    game.mkdir(parents=True)
    (game / "logs").mkdir()
    # A failed clone must not silently trigger a second full-size game copy.
    archive = source / "Content.ggpk"
    cloned = game / archive.name
    clonefile = ctypes.CDLL(None, use_errno=True).clonefile
    clonefile.argtypes = ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32
    clonefile.restype = ctypes.c_int
    if clonefile(os.fsencode(archive), os.fsencode(cloned), 1) != 0:
        reason = os.strerror(ctypes.get_errno())
        raise ValueError(f"Cannot clone Content.ggpk ({reason}). Use a game on the same APFS volume or the installer.")
    regular(cloned)
    if cloned.samefile(archive) or cloned.stat().st_size != archive.stat().st_size:
        raise ValueError("Cannot verify an independent copy of Content.ggpk.")
    cloned.chmod(0o600)
    for folder, names in [("", FILES), *FOLDERS.items()]:
        for name in names:
            original = source / folder / name
            if name == archive.name or not original.exists():
                continue
            regular(original)
            target = game / folder / name
            target.parent.mkdir(exist_ok=True)
            shutil.copyfile(original, target)


def profile(root, username, width, height, *, reconstructed=False):
    if not username or username in {".", ".."} or Path(username).name != username:
        raise ValueError("Expected a local Mac user name.")
    home = root / "Home"
    user = root / "Prefix/drive_c/users" / username
    for item in ("Desktop", "Downloads", "Pictures", "Videos", "Music"):
        (user / item).mkdir(parents=True)
    for item in ("Library", "Temp", "Documents", "Desktop", "Downloads", "Pictures", "Videos", "Music"):
        (home / item).mkdir(parents=True)
    # The staging folder is renamed into place only after the app is ready.
    (user / "Documents").symlink_to(os.path.relpath(home / "Documents", user))
    (root / "Logs").mkdir()
    # Seed a window that fits. Leave later in-game changes to the user.
    settings = dict(renderer_type="DirectX12", fullscreen="false", maximize_window="false",
                    borderless_windowed_fullscreen="false", resolution_width=width,
                    resolution_height=height, shadow_type="High", texture_quality="High",
                    texture_filtering=16, use_dynamic_resolution="false", upscale="NIS",
                    upscale_resolution="UltraQuality", upscale_sharpness=0.467,
                    vsync_mode="Locked", triple_buffering="true")
    if reconstructed:
        # Only seed the opt-in DXMT grid. Game edits persist on future launches.
        settings.update(vsync_mode="Off", screenspace_effects_resolution=0)
    config = home / CONFIG
    config.parent.mkdir(parents=True)
    with config.open("x", encoding="utf-8-sig", newline="\r\n") as output:
        print("[DISPLAY]", file=output)
        for key, value in settings.items():
            print(f"{key}={value}", file=output)
        print("[GENERAL]\nengine_multithreading_mode=enabled", file=output)
