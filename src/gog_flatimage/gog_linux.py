"""GOG's Linux installers: MojoSetup/makeself shell scripts with a zip archive appended.

Everything the game needs sits under data/noarch/ in that zip (game/ holds the
game files, gameinfo has name/version/build), so the files are extracted directly
instead of running the installer.
"""

from __future__ import annotations

import os
import shutil
import stat
import zipfile
from pathlib import Path

from .util import BuildError, log

GAME_PREFIX = "data/noarch/game/"
GAMEINFO = "data/noarch/gameinfo"


def is_gog_linux_installer(path: Path) -> bool:
    if path.suffix.lower() != ".sh" or not path.is_file():
        return False
    try:
        with zipfile.ZipFile(path) as z:
            return GAMEINFO in z.NameToInfo or any(n.startswith(GAME_PREFIX) for n in z.namelist())
    except (zipfile.BadZipFile, OSError):
        return False


def read_gameinfo(path: Path) -> tuple[str, str | None, str | None]:
    """(name, version, build) from the installer's gameinfo file."""
    try:
        with zipfile.ZipFile(path) as z:
            lines = z.read(GAMEINFO).decode("utf-8", "replace").splitlines()
    except (KeyError, zipfile.BadZipFile, OSError):
        return path.stem, None, None
    get = lambda i: lines[i].strip() if len(lines) > i and lines[i].strip() else None  # noqa: E731
    return (get(0) or path.stem).rstrip(":"), get(1), get(2)


def extract_game(installer: Path, dest: Path) -> None:
    """Extract data/noarch/game/ into dest, keeping exec bits and symlinks."""
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    count = 0
    with zipfile.ZipFile(installer) as z:
        for info in z.infolist():
            if not info.filename.startswith(GAME_PREFIX) or info.filename == GAME_PREFIX:
                continue
            target = (dest / info.filename[len(GAME_PREFIX):]).resolve()
            if root not in target.parents:
                raise BuildError(f"{installer.name} contains an unsafe path: {info.filename}")
            mode = info.external_attr >> 16
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_symlink() or target.exists():
                target.unlink()
            if stat.S_ISLNK(mode):
                os.symlink(z.read(info).decode(), target)
            else:
                with z.open(info) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out, 1 << 20)
                os.chmod(target, (mode & 0o777) or 0o644)
            count += 1
    if not count:
        raise BuildError(f"{installer.name} has no game files under {GAME_PREFIX}")
    log.info("Extracted %d files from %s", count, installer.name)
