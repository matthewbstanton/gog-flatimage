"""Find Windows games installed by Steam (native, Flatpak or Snap)."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from .util import log

# Steam installs these as "apps", but they are tools, not games.
TOOL_NAME = re.compile(r"^(Proton|Steam Linux Runtime|Steamworks Common|SteamVR)", re.IGNORECASE)
STEAM_API_LIBS = {"steam_api.dll", "steam_api64.dll", "libsteam_api.so"}
SCAN_DEPTH = 4  # how deep to look for .exe / steam_api files under the install dir


def steam_roots() -> list[tuple[Path, str]]:
    home = Path.home()
    data = Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share")
    flatpak = home / ".var/app/com.valvesoftware.Steam"
    return [
        (home / ".steam/root", "Steam"),
        (home / ".steam/steam", "Steam"),
        (data / "Steam", "Steam"),
        (flatpak / "data/Steam", "Steam (Flatpak)"),
        (flatpak / ".local/share/Steam", "Steam (Flatpak)"),
        (home / "snap/steam/common/.local/share/Steam", "Steam (Snap)"),
    ]


def parse_vdf(text: str) -> dict:
    """Minimal parser for Steam's text KeyValues (.vdf / .acf)."""
    tokens = re.findall(r'"((?:\\.|[^"\\])*)"|([{}])', text)
    stack: list[dict] = [{}]
    key: str | None = None
    for quoted, brace in tokens:
        if brace == "{":
            child: dict = {}
            stack[-1][key or ""] = child
            stack.append(child)
            key = None
        elif brace == "}":
            if len(stack) > 1:
                stack.pop()
            key = None
        elif key is None:
            key = quoted
        else:
            stack[-1][key] = quoted.replace('\\"', '"').replace("\\\\", "\\")
            key = None
    return stack[0]


@dataclass
class SteamGame:
    appid: str
    name: str
    install_dir: Path
    buildid: str
    size: int
    source: str          # "Steam", "Steam (Flatpak)", ...
    uses_steam_api: bool  # ships Steam's API library: may refuse to start without the Steam client
    platform: str = "windows"  # "windows" (runs under Proton) or "linux" (native build, runs directly)

    @property
    def id(self) -> str:
        """Default output name: the install folder, marked as the Steam copy."""
        return re.sub(r"[^A-Za-z0-9._-]+", "", self.install_dir.name) + "-Steam"


@dataclass
class SteamSource:
    """A Steam game as a build source. Settings live in <installers>/steam/<appid>/."""

    game: SteamGame
    root: Path
    platform: str | None = None  # build to package; None = what Steam installed
    kind = "steam"
    dlcs = ()  # Steam DLC is part of the installed folder already

    @property
    def effective_platform(self) -> str:
        return self.platform or self.game.platform

    @property
    def needs_download(self) -> bool:
        """The chosen build isn't the one Steam installed, so it comes from Steam's servers."""
        return self.effective_platform != self.game.platform

    @property
    def id(self) -> str:
        return self.game.id

    @property
    def version(self) -> str:
        return f"build {self.game.buildid}"

    @property
    def display_name(self) -> str:
        return self.game.name

    @property
    def size(self) -> int:
        return self.game.size


def steam_source(game: SteamGame, installers_root: Path) -> SteamSource:
    return SteamSource(game, installers_root.resolve() / "steam" / game.appid)


def _library_paths() -> list[tuple[Path, str]]:
    libs: dict[Path, tuple[Path, str]] = {}
    for root, source in steam_roots():
        vdf = root / "steamapps/libraryfolders.vdf"
        try:
            folders = parse_vdf(vdf.read_text(encoding="utf-8", errors="replace")).get("libraryfolders", {})
        except OSError:
            continue
        paths = [root] + [Path(f["path"]) for f in folders.values() if isinstance(f, dict) and f.get("path")]
        for p in paths:
            steamapps = p / "steamapps"
            if steamapps.is_dir():
                libs.setdefault(steamapps.resolve(), (steamapps, source))
    return list(libs.values())


def is_elf_program(path: Path) -> bool:
    """An executable ELF file that isn't a shared library."""
    if ".so" in path.name or not os.access(path, os.X_OK) or not path.is_file():
        return False
    try:
        with open(path, "rb") as f:
            return f.read(4) == b"\x7fELF"
    except OSError:
        return False


def is_linux_program(path: Path) -> bool:
    """What an installed Linux game can be started with: an ELF program, or an executable .sh script."""
    if path.suffix.lower() == ".sh":
        return path.is_file() and os.access(path, os.X_OK)
    return is_elf_program(path)


def _scan(install_dir: Path) -> tuple[str | None, bool]:
    """(platform or None if nothing runnable, ships Steam's API) within SCAN_DEPTH levels."""
    has_exe = has_elf = uses_api = False
    base_depth = len(install_dir.parts)
    for dirpath, dirnames, filenames in os.walk(install_dir):
        if len(Path(dirpath).parts) - base_depth >= SCAN_DEPTH:
            dirnames.clear()
        lower = {f.lower() for f in filenames}
        has_exe = has_exe or any(f.endswith(".exe") for f in lower)
        uses_api = uses_api or bool(lower & STEAM_API_LIBS)
        if not has_exe and not has_elf:
            has_elf = any(is_elf_program(Path(dirpath, f)) for f in filenames)
    # A Windows exe wins: Steam only installs one platform's build, and Proton is the
    # tested path for mixed folders.
    return ("windows" if has_exe else "linux" if has_elf else None), uses_api


def find_steam_games() -> list[SteamGame]:
    """Fully installed games (Windows or native Linux builds) from every Steam library on this machine."""
    games: dict[str, SteamGame] = {}
    for steamapps, source in _library_paths():
        for manifest in sorted(steamapps.glob("appmanifest_*.acf")):
            try:
                app = parse_vdf(manifest.read_text(encoding="utf-8", errors="replace")).get("AppState", {})
            except OSError as e:
                log.debug("skipping %s: %s", manifest, e)
                continue
            appid, name, installdir = app.get("appid"), app.get("name", ""), app.get("installdir")
            # StateFlags bit 4 = fully installed; skip tools and half-downloaded games.
            if not appid or not installdir or appid in games or TOOL_NAME.match(name):
                continue
            if not int(app.get("StateFlags", "0")) & 4:
                continue
            install_dir = steamapps / "common" / installdir
            if not install_dir.is_dir():
                continue
            platform, uses_api = _scan(install_dir)
            if platform is None:
                continue
            games[appid] = SteamGame(appid, name, install_dir, app.get("buildid", "0"),
                                     int(app.get("SizeOnDisk", "0") or 0), source, uses_api, platform)
    return sorted(games.values(), key=lambda g: g.name.lower())


def find_steam_game(key: str) -> SteamGame | None:
    """Look a game up by app id or (case-insensitive) name / install folder."""
    key = key.removeprefix("steam:")
    for g in find_steam_games():
        if key in (g.appid, g.id) or key.lower() in (g.name.lower(), g.install_dir.name.lower()):
            return g
    return None
