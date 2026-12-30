#!/usr/bin/env python3
"""A small app in ~/Applications that opens "Play PoE 2.command". Made on this Mac, with an icon of our own."""
import os
from pathlib import Path
import plistlib
import shlex
import struct
import tempfile
import zlib

APP = "Play PoE 2.app"
OURS = "org.poe2-wine-mac.play"
COMMAND = "Play PoE 2.command"
SITE = "https://github.com/kramsey458/poe2-wine-mac"
INFO = "Unofficial shortcut of the project PoE 2 Wine for Mac. Not made or supported by Grinding Gear Games."


def script(project):
    """Opens the project where it was, or where the line from the project page puts it."""
    return f"""#!/bin/zsh -f
# {INFO}
for folder in {shlex.quote(str(project))} ~/poe2-wine-mac ~/poe2-wine-mac-main; do
  [[ -x "$folder/{COMMAND}" ]] && exec /usr/bin/open "$folder/{COMMAND}"
done
answer=$(/usr/bin/osascript -e 'button returned of (display alert "The folder poe2-wine-mac is gone" message "Your game is still there. Copy the line from the project page into Terminal again, and it works as before." buttons {{"Cancel", "Open the page"}} default button 2)')
[[ $answer != "Open the page" ]] || exec /usr/bin/open {SITE}
"""


def picture(size=512):
    """A light triangle on a dark rounded square, as a PNG."""
    rows, edge, radius = bytearray(), size * 0.08, size * 0.2
    half, middle = size / 2 - edge, size / 2
    # A triangle that points to the right: the distances to its three sides, positive inside.
    left, right, tall = size * 0.37, size * 0.71, size * 0.2
    slope = (right - left) / tall
    length = (1 + slope * slope) ** 0.5
    for y in range(size):
        rows.append(0)
        v, light = abs(y + 0.5 - middle), 1 - y / size
        for x in range(size):
            h = abs(x + 0.5 - middle)
            a, b = max(h - half + radius, 0), max(v - half + radius, 0)
            cover = min(max(radius - (a * a + b * b) ** 0.5 + 0.5, 0), 1)
            inner = min(x + 0.5 - left, (right - x - 0.5 - slope * v) / length)
            mark = min(max(inner + 0.5, 0), 1)
            glow = max(1 - ((x - middle) ** 2 + (y - size * 0.4) ** 2) ** 0.5 / (size * 0.6), 0)
            base = 22 + 30 * light + 60 * glow, 20 + 16 * light + 22 * glow, 34 + 26 * light + 18 * glow
            tone = 255, 226 - 40 * (1 - light), 176 - 80 * (1 - light)
            rows += bytes(int(p + (q - p) * mark) for p, q in zip(base, tone)) + bytes((int(255 * cover),))
    def chunk(name, data):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(rows), 9)) + chunk(b"IEND", b""))


def ours(app):
    """Whether we made the app at this place. Anything else is left alone."""
    try:
        return not app.is_symlink() and plistlib.loads((app / "Contents/Info.plist").read_bytes()).get("CFBundleIdentifier") == OURS
    except Exception:  # A damaged list can fail in many ways.
        return False


def make(home, project):
    """Make the app, or make ours open this project. Returns its path, or None if another app has that name."""
    app = home / "Applications" / APP
    fresh = not os.path.lexists(app)
    if not fresh and not ours(app):
        return None
    image = picture()
    files = {
        "Contents/Info.plist": plistlib.dumps(dict(
            CFBundleIdentifier=OURS, CFBundleName="Play PoE 2", CFBundleExecutable="play", CFBundleIconFile="icon",
            CFBundlePackageType="APPL", CFBundleShortVersionString="1.0", CFBundleVersion="1", CFBundleGetInfoString=INFO,
            NSHumanReadableCopyright=INFO, LSMinimumSystemVersion="26.0", LSUIElement=True)),
        "Contents/Resources/icon.icns": b"icns" + struct.pack(">I", len(image) + 16) + b"ic09" + struct.pack(">I", len(image) + 8) + image,
        "Contents/MacOS/play": os.fsencode(script(project))}
    app.parent.mkdir(mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".play-", dir=app.parent) as tmp:
        new = Path(tmp) / APP
        for name, data in files.items():
            (new / name).parent.mkdir(parents=True, exist_ok=True)
            (new / name).write_bytes(data)
        (new / "Contents/MacOS/play").chmod(0o755)
        if fresh:
            os.rename(new, app)
        else:  # One file after the other, so that there is an app at every moment.
            for name in files:
                (app / name).parent.mkdir(parents=True, exist_ok=True)
                os.replace(new / name, app / name)
    return app
