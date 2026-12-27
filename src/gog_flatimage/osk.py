"""On-screen keyboard for games that want typing (names, passwords) but get only a controller.

gamepad-osk (https://github.com/0x90shell/gamepad-osk, MIT) is a controller-driven keyboard:
it reads the pad from /dev/input, types through /dev/uinput, and overlays on X11 and Wayland.
It runs hidden next to the game (`--daemon`) and a button combo shows it. While shown, it grabs
the pad so typing doesn't also drive the game. The release binary links SDL3 and SDL3_ttf
dynamically, which the runtime provides (runtime.PACKAGES).
"""

from __future__ import annotations

from pathlib import Path

from .flatimage import download_release_asset
from .proton import DOWNLOAD_CACHE

OSK_REPO = "0x90shell/gamepad-osk"
OSK_VERSION = "v2.1.1"
DEFAULT_COMBO = "l3+r3"  # nothing with Start: Batocera's Hotkey + Start quits the game

# Container paths; gog-launch starts the keyboard when the config exists.
OSK_BIN = "/usr/local/bin/gamepad-osk"
OSK_CONFIG = "/opt/gog/gamepad-osk.conf"


def ensure_osk() -> Path:
    return download_release_asset(OSK_REPO, OSK_VERSION, "gamepad-osk",
                                  DOWNLOAD_CACHE / f"gamepad-osk-{OSK_VERSION}")


def osk_config(combo: str) -> str:
    return f"[gamepad]\ntoggle_combo = {combo}\n"
