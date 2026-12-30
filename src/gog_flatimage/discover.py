"""Find GOG installers in a game folder.

Expected layout (one folder per game)::

    installers/Atari50/
        setup_<game>_<version>_..._(<build>).exe
        setup_<game>_<version>_..._(<build>)-1.bin   # optional data parts
        dlc/
            setup_<dlc>_<version>_..._(<build>).exe
            setup_<dlc>_<version>_..._(<build>)-1.bin
        patch/
            patch_<game>_<from>_(<from build>)_to_<to>_(<to build>).exe

Patches are all installed right after the base game, in file name order.

A Linux game can also be a plain tarball (``<game>_linux_<ver>.tar.xz`` and the like, not
from GOG): it is unpacked like GOG's Linux installer.

A folder can instead hold an already-installed game (its files, not an installer),
Windows or Linux: see FolderSource. It may be a collection with one exe per game.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .gameinfo import find_exes
from .steam import is_linux_program
from .gog_linux import is_gog_linux_installer, read_gameinfo
from .linux_archive import is_linux_archive
from .steam import STEAM_API_LIBS
from .util import BuildError

# setup_atari_50_the_anniversary_celebration_1.04_(64bit)_(69046).exe
SETUP_RE = re.compile(
    r"^setup_(?P<name>.+?)_(?P<version>v?\d+(?:\.[0-9A-Za-z]+)+)_.*\((?P<build>[\d.]+)\)$",
    re.IGNORECASE,
)

# The build number at the end: ..._(64bit)_(94358)
BUILD_RE = re.compile(r"_\((?P<build>\d+(?:\.\d+)*)\)$")
# patch_tomb_raider_i-iii_remastered_1.0_(71009)_to_1.01_(71193).exe
PATCH_RE = re.compile(
    r"^patch_(?P<name>.+?)_(?P<from_version>[^_]+)(?:_\([^)]*\))*?_\((?P<from_build>\d+)\)"
    r"_to_(?P<to_version>[^_]+)(?:_\([^)]*\))*?_\((?P<to_build>\d+)\)$",
    re.IGNORECASE,
)

DLC_DIR_NAMES = ("dlc", "dlcs", "DLC")
PATCH_DIR_NAMES = ("patch", "patches", "Patch", "Patches")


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
    patches: list[Installer] = field(default_factory=list)  # Windows only; GOG ships no Linux patches
    platform: str = "windows"        # "windows": Inno Setup .exe under Proton; "linux": GOG .sh or a tarball, runs natively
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


@dataclass
class FolderSource:
    """An installed game's files, copied into the image as they are (no installer runs).
    Windows games get a fresh Wine prefix; Linux games run natively.

    One image can start several of its programs (a collection such as FF I-VI): each one gets
    its own launch scripts. The build's `launchers` setting picks them.
    """

    root: Path
    id: str
    uses_steam_api: bool = False  # ships Steam's API: may refuse to start without the Steam client
    platform: str = "windows"
    platforms: tuple[str, ...] = ("windows",)  # a folder can hold both (a Linux port shipping Windows data)
    kind = "files"
    version = "0"
    dlcs = ()
    patches = ()

    @property
    def effective_platform(self) -> str:
        return self.platform

    @property
    def display_name(self) -> str:
        return self.id

    @property
    def size(self) -> int:
        return sum(p.stat().st_size for p in self.root.rglob("*") if p.is_file() and not p.is_symlink())


def installed_platforms(root: Path) -> tuple[str, ...]:
    """Which installed games the folder holds, if it holds files rather than installers
    (empty if none), Windows first as the default:
    - windows: a .dll at the top level, or else no installers at the top level and an .exe
      somewhere other than dlc/ or patch/
    - linux: no installers at the top level, and a Linux program there (ELF, not a .so, or an
      executable .sh script)
    """
    if not root.is_dir():
        return ()
    if any(p.suffix.lower() == ".dll" and p.is_file() for p in root.iterdir()):
        return ("windows",)
    if available_platforms(root):
        return ()
    found = []
    if any(exe.split("/")[0] not in DLC_DIR_NAMES + PATCH_DIR_NAMES for exe in find_exes(root)):
        found.append("windows")
    if any(is_linux_program(p) for p in root.iterdir()):
        found.append("linux")
    return tuple(found)


def is_installed_folder(root: Path) -> bool:
    return bool(installed_platforms(root))


def _ships_steam_api(root: Path) -> bool:
    return any(p.name.lower() in STEAM_API_LIBS for p in root.rglob("*"))


def _parse_installer(exe: Path) -> Installer:
    if is_linux_archive(exe):
        return Installer(exe)  # no metadata: named after the folder
    if exe.suffix.lower() == ".sh":
        name, version, build = read_gameinfo(exe)
        return Installer(exe, [], name, version, build)
    stem = exe.stem
    parts = sorted(exe.parent.glob(f"{glob_escape(stem)}-*.bin"), key=_part_index)
    if m := PATCH_RE.match(stem):
        return Installer(exe, parts, f"{m['name'].replace('_', ' ')} {m['from_version']} to {m['to_version']}",
                         m["to_version"], m["to_build"])
    if m := SETUP_RE.match(stem):
        return Installer(exe, parts, m["name"].replace("_", " "), m["version"], m["build"])
    # No dotted version (e.g. "..._day_90_(64bit)_(94358)"): keep the build number anyway.
    build = m["build"] if (m := BUILD_RE.search(stem)) else None
    name = re.sub(r"(_\([^)]*\))+$", "", re.sub(r"^setup_", "", stem, flags=re.IGNORECASE))
    return Installer(exe, parts, name.replace("_", " ") if build else stem, None, build)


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
        return [p for p in files if is_gog_linux_installer(p) or is_linux_archive(p)]
    return [p for p in files if p.suffix.lower() == ".exe"]


def _subdir(root: Path, names: tuple[str, ...]) -> Path | None:
    return next((root / n for n in names if (root / n).is_dir()), None)


def available_platforms(root: Path) -> tuple[str, ...]:
    return tuple(pl for pl in ("windows", "linux") if _installers(root, pl))


def discover(root: Path, game_id: str | None = None, platform: str | None = None) -> GameSource | FolderSource:
    """Find a game's installers or installed files. With both Windows and Linux present,
    Windows is the default (pass platform="linux" for the native build)."""
    root = root.resolve()
    if not root.is_dir():
        raise BuildError(f"not a directory: {root}")
    if installed := installed_platforms(root):
        if platform and platform not in installed:
            raise BuildError(f"{root.name} holds installed {' and '.join(p.title() for p in installed)} game files; "
                             f"there is no {platform} build")
        return FolderSource(root, game_id or root.name, _ships_steam_api(root), platform or installed[0], installed)
    platforms = available_platforms(root)
    if not platforms:
        raise BuildError(f"no GOG installer (.exe or Linux .sh), Linux game archive (.tar.xz, ...) or installed game found in {root}")
    if platform and platform not in platforms:
        raise BuildError(f"{root.name} has no {platform} installer (found: {', '.join(platforms)})")
    platform = platform or platforms[0]

    candidates = [_parse_installer(p) for p in _installers(root, platform)]
    # If several top-level installers exist, the base game is the biggest one.
    base = max(candidates, key=lambda i: i.size)
    extras = [c for c in candidates if c is not base]

    d = _subdir(root, DLC_DIR_NAMES)
    dlcs = [_parse_installer(p) for p in _installers(d, platform)] if d else []
    d = _subdir(root, PATCH_DIR_NAMES)
    patches = [_parse_installer(p) for p in _installers(d, platform)] if d and platform == "windows" else []

    return GameSource(root=root, id=game_id or root.name, base=base, dlcs=extras + dlcs, patches=patches,
                      platform=platform, platforms=platforms)


def is_game_folder(path: Path) -> bool:
    return path.is_dir() and (bool(available_platforms(path)) or is_installed_folder(path))
