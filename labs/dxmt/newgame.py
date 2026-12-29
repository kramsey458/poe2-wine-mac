#!/usr/bin/env python3
"""play.py, which also accepts a game that has not been downloaded yet.

The official installer leaves only the client and an empty Content.ggpk. The client's own patcher fills it. play.py
refuses an empty archive, and it cannot learn more without a new renderer version for everybody, because it is part
of the recipe that names a version. So the one extra state is here: an empty archive beside a client with a valid
signature of Grinding Gear Games. As soon as the patcher has written anything, only the usual checks count.
"""
import os
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ARCHIVE, CLIENT = "Content.ggpk", "PathOfExile.exe"


def admit(client, check):
    """Let the client check pass an empty archive, but only in that state."""
    usual, accepted = client.regular, set()

    def regular(path):
        if path.name != ARCHIVE or not path.is_file() or path.resolve() != path or path.stat().st_size:
            return usual(path)
        program = path.with_name(CLIENT)
        # During the import the archive comes first. The client check then stops at a missing program by itself.
        if program.exists():
            info = program.stat()
            if (program, info.st_size, info.st_mtime_ns) not in accepted:
                check(program)
                accepted.add((program, info.st_size, info.st_mtime_ns))

    client.regular = regular


def load():
    sys.path.insert(0, str(HERE))
    import desk
    import installer
    play = desk.reviewed_play()
    bind = play.bind

    def bound(root):
        bind(root)
        admit(play.client, installer.check)

    play.bind = bound
    return play


if __name__ == "__main__":
    os.umask(0o077)
    try:
        load().main()
    except (OSError, ValueError, subprocess.SubprocessError) as problem:
        raise SystemExit("Lab stopped. " + str(problem)) from None
