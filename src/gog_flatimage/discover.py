"""Find GOG installers in a game folder.

Expected layout (one folder per game)::

    installers/Atari50/
        setup_<game>_<version>_..._(<build>).exe
        setup_<game>_<version>_..._(<build>)-1.bin   # optional data parts
        dlc/
            setup_<dlc>_<version>_..._(<build>).exe
            setup_<dlc>_<version>_..._(<build>)-1.bin
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .gog_linux import is_gog_linux_installer, read_gameinfo
from .util import BuildError

# setup_atari_50_the_anniversary_celebration_1.04_(64bit)_(69046).exe
SETUP_RE = re.compile(
    r"^setup_(?P<name>.+?)_(?P<version>v?\d+(?:\.[0-9A-Za-z]+)+)_.*\((?P<build>[\d.]+)\)$",
    re.IGNORECASE,
)

DLC_DIR_NAMES = ("dlc", "dlcs", "DLC")


@dataclass
class Installer:
    exe: Path
    parts: list[Path] = field(default_factory=list)
    name: str = ""
    version: str | None = None
    build: str | None = None

    @property
    def size(self) -> int:
        return sum(p.stat().st_size for p in [self.exe, *self.parts])


@dataclass
class GameSource:
    root: Path
    id: str
    base: Installer
    dlcs: list[Installer] = field(default_factory=list)
    platform: str = "windows"        # "windows": Inno Setup .exe under Proton; "linux": GOG .sh, runs natively
    platforms: tuple[str, ...] = ("windows",)  # which installer kinds the folder has

    kind = "gog"

    @property
    def effective_platform(self) -> str:
        return self.platform

    @property
    def version(self) -> str:
        return self.base.version or "0"

    @property
    def display_name(self) -> str:
        return self.base.name.title() if self.base.name and self.platform == "windows" else self.base.name or self.id

    @property
    def size(self) -> int:
        return sum(i.size for i in [self.base, *self.dlcs])


def _parse_installer(exe: Path) -> Installer:
    if exe.suffix.lower() == ".sh":
        name, version, build = read_gameinfo(exe)
        return Installer(exe, [], name, version, build)
    stem = exe.stem
    parts = sorted(exe.parent.glob(f"{glob_escape(stem)}-*.bin"), key=_part_index)
    m = SETUP_RE.match(stem)
    if m:
        return Installer(exe, parts, m["name"].replace("_", " "), m["version"], m["build"])
    return Installer(exe, parts, stem)


def glob_escape(text: str) -> str:
    return re.sub(r"([\[\]*?])", r"[\1]", text)


def _part_index(p: Path) -> int:
    m = re.search(r"-(\d+)\.bin$", p.name)
    return int(m[1]) if m else 0


def _installers(folder: Path, platform: str) -> list[Path]:
    if not folder.is_dir():
        return []
    files = sorted(p for p in folder.iterdir() if p.is_file())
    if platform == "linux":
        return [p for p in files if is_gog_linux_installer(p)]
    return [p for p in files if p.suffix.lower() == ".exe"]


def available_platforms(root: Path) -> tuple[str, ...]:
    return tuple(pl for pl in ("windows", "linux") if _installers(root, pl))


def discover(root: Path, game_id: str | None = None, platform: str | None = None) -> GameSource:
    """Find a game's installers. With both Windows and Linux installers present, Windows
    is the default (pass platform="linux" for the native build)."""
    root = root.resolve()
    if not root.is_dir():
        raise BuildError(f"not a directory: {root}")
    platforms = available_platforms(root)
    if not platforms:
        raise BuildError(f"no GOG installer (.exe or Linux .sh) found in {root}")
    if platform and platform not in platforms:
        raise BuildError(f"{root.name} has no {platform} installer (found: {', '.join(platforms)})")
    platform = platform or platforms[0]

    candidates = [_parse_installer(p) for p in _installers(root, platform)]
    # If several top-level installers exist, the base game is the biggest one.
    base = max(candidates, key=lambda i: i.size)
    extras = [c for c in candidates if c is not base]

    dlcs: list[Installer] = []
    for name in DLC_DIR_NAMES:
        d = root / name
        if d.is_dir():
            dlcs = [_parse_installer(p) for p in _installers(d, platform)]
            break

    return GameSource(root=root, id=game_id or root.name, base=base, dlcs=extras + dlcs,
                      platform=platform, platforms=platforms)


def is_game_folder(path: Path) -> bool:
    return path.is_dir() and bool(available_platforms(path))
