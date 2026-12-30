"""Per-game build settings, remembered in installers/<Game>/gog-flatimage.properties.

Plain ``key = value`` lines; ``#`` or ``!`` start a comment. Keys that are absent
fall back to the defaults below (e.g. no ``args`` means "use goggame-*.info").
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields
from pathlib import Path

from .build import DEFAULT_PERMS
from .util import log

PROPERTIES_FILE = "gog-flatimage.properties"

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}
# Keys older versions wrote; skipped quietly.
_RETIRED = {"desktop"}


@dataclass
class GameSettings:
    name: str | None = None               # output file name (default: folder name)
    proton: str | None = None             # GE-Proton tag or path (default: latest)
    exe: str | None = None                # launch exe override, relative to install dir
    launchers: list[str] = field(default_factory=list)  # several exes in one image, each with its own scripts
    args: str | None = None               # launch args override; "" = no args
    compression_level: int | None = None  # 0-9 (default: FlatImage's 7)
    perms: list[str] = field(default_factory=lambda: list(DEFAULT_PERMS))
    dlc: bool = True
    exclude_dlc: list[str] = field(default_factory=list)  # DLC installer file names to skip
    patches: bool = True
    exclude_patches: list[str] = field(default_factory=list)  # patch file names to skip
    platform: str | None = None           # "windows" / "linux" build when there is a choice (Steam: what Steam installed)
    launch_script: bool = False           # also write a plain <Game>.sh next to the image
    batocera: bool = False                # also write dist/batocera/<Game>.sh + .sh.keys (Batocera Ports)
    batocera_xbox_name: bool = False      # Batocera script names Xbox pads "Xbox One Controller" (fixed layout) for SDL
    batocera_keys: str | None = None      # .keys file to ship instead of the default (relative: to this folder)
    batocera_mouse: str | None = None     # "left" / "right": that stick moves a virtual mouse on Batocera
    batocera_mouse_click: str | None = None  # pad button for its left click (default: launch_script.DEFAULT_MOUSE_CLICK)
    sdl_input: bool = True                # Windows games: Proton reads controllers through SDL (PROTON_PREFER_SDL)
    virtual_keyboard: bool = False        # on-screen keyboard (gamepad-osk) in the image, shown by a pad combo
    hex_patches: list[str] = field(default_factory=list)  # file:offset:original:new, see hexpatch.py
    virtual_keyboard_combo: str | None = None  # its show/hide combo, e.g. l3+r3 (default: osk.DEFAULT_COMBO)

    def __post_init__(self) -> None:
        self.normalize()

    def normalize(self) -> "GameSettings":
        """Order-insensitive lists, so equal settings compare equal."""
        self.perms = sorted(set(self.perms))
        self.exclude_dlc = sorted(set(self.exclude_dlc))
        self.exclude_patches = sorted(set(self.exclude_patches))
        self.launchers = list(dict.fromkeys(self.launchers))  # order kept: the first one is the default
        return self

    @staticmethod
    def path(folder: Path) -> Path:
        return folder / PROPERTIES_FILE

    @classmethod
    def load(cls, folder: Path) -> "GameSettings":
        s = cls()
        p = cls.path(folder)
        if not p.is_file():
            return s
        types = {f.name: f.type for f in fields(cls)}
        for n, raw in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            line = raw.strip()
            if not line or line[0] in "#!":
                continue
            key, sep, value = line.partition("=")
            key, value = key.strip().replace("-", "_"), value.strip()
            if key in _RETIRED:
                continue
            if not sep or key not in types:
                log.warning("%s:%d: ignoring %r", p.name, n, raw)
                continue
            kind = types[key]
            try:
                if "bool" in kind:
                    if value.lower() not in _TRUE | _FALSE:
                        raise ValueError(value)
                    setattr(s, key, value.lower() in _TRUE)
                elif "list" in kind:
                    setattr(s, key, [v.strip() for v in value.split(",") if v.strip()])
                elif "int" in kind:
                    setattr(s, key, int(value) if value else None)
                elif key == "args":
                    setattr(s, key, value)  # empty is meaningful: "no arguments"
                else:
                    setattr(s, key, value or None)
            except ValueError:
                log.warning("%s:%d: bad value for %s: %r", p.name, n, key, value)
        return s.normalize()

    def save(self, folder: Path) -> Path:
        lines = [
            "# gog-flatimage build settings for this game.",
            "# Edited by `gog-flatimage ui` or by hand; delete a line to use the default.",
        ]
        for f in fields(self):
            value = getattr(self, f.name)
            if value is None or (f.name in ("exclude_dlc", "exclude_patches", "launchers", "hex_patches") and not value):
                continue
            if isinstance(value, bool):
                value = "true" if value else "false"
            elif isinstance(value, list):
                value = ",".join(value)
            lines.append(f"{f.name} = {value}")
        p = self.path(folder)
        p.parent.mkdir(parents=True, exist_ok=True)  # Steam games: <installers>/steam/<appid>/
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return p
