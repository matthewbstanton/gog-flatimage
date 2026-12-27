"""Build (and cache) the shared runtime image: FlatImage base + host libs + GE-Proton.

Every game image starts as a copy of this, so the slow package install and
Proton layer happen once per (FlatImage version, Proton version, package set).
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from .flatimage import FlatImage, ensure_base
from .proton import proton_version
from .util import CACHE_DIR, copy_file, force_rmtree, link_tree, log

RUNTIME_CACHE = CACHE_DIR / "runtime"

# Container path of the bundled Proton.
PROTON_PATH = "/opt/proton"

# Libraries Proton expects from the host (Steam normally provides them via its runtime).
PACKAGES = [
    "python",
    "mesa", "lib32-mesa",
    "libglvnd", "lib32-libglvnd",
    "vulkan-icd-loader", "lib32-vulkan-icd-loader",
    "vulkan-radeon", "lib32-vulkan-radeon",
    "vulkan-intel", "lib32-vulkan-intel",
    "libpulse", "lib32-libpulse",
    "alsa-lib", "lib32-alsa-lib",
    "alsa-plugins", "lib32-alsa-plugins",
    "libx11", "lib32-libx11",
    "libxkbcommon", "lib32-libxkbcommon",
    "libxcomposite", "lib32-libxcomposite",
    "libxrandr", "lib32-libxrandr",
    "libxi", "lib32-libxi",
    "libxinerama", "lib32-libxinerama",
    "libxcursor", "lib32-libxcursor",
    "wayland", "lib32-wayland",
    "freetype2", "lib32-freetype2",
    "fontconfig", "lib32-fontconfig",
    "gnutls", "lib32-gnutls",
    # FFmpeg (winedmo: all in-game video) won't load without these, even for software decoding.
    "libva", "lib32-libva",
    "libvdpau",  # no 32-bit build in Arch any more: 32-bit games get no video
    "libpipewire", "lib32-libpipewire",
    "pcsclite",
    "libusb", "lib32-libusb",
    "sqlite", "lib32-sqlite",
    # winebus hands every gamepad to its SDL backend; without libSDL2 no controller reaches the game.
    "sdl2-compat",
    # The optional on-screen keyboard (osk.py): its binary links these, and its key labels need a font.
    "sdl3", "sdl3_ttf", "ttf-dejavu",
]


def ensure_runtime(proton_dir: Path, fim_version: str, distro: str, rebuild: bool = False) -> Path:
    key = hashlib.sha256(" ".join(PACKAGES).encode()).hexdigest()[:8]
    dest = RUNTIME_CACHE / f"runtime-{distro}-{fim_version}-{proton_version(proton_dir)}-{key}.flatimage"
    if dest.exists() and not rebuild:
        log.info("Using cached runtime %s", dest.name)
        return dest

    base = ensure_base(fim_version, distro)
    work = RUNTIME_CACHE / "work"
    force_rmtree(work)
    work.mkdir(parents=True)
    img = FlatImage(work / "runtime.flatimage")
    copy_file(base, img.path)
    img.path.chmod(0o755)

    log.info("Installing runtime packages")
    img.set_perms(["network"])
    img.root("pacman", "-Syu", "--noconfirm", "--needed", *PACKAGES)
    img.root("pacman", "-Scc", "--noconfirm")

    log.info("Adding %s", proton_dir.name)
    stage = work / "stage"
    link_tree(proton_dir, stage / PROTON_PATH.lstrip("/"))
    img.add_layer_from_dir(stage, work / "proton.layer")
    force_rmtree(stage)

    img.set_perms([])
    img.commit()
    dest.parent.mkdir(parents=True, exist_ok=True)
    img.path.rename(dest)
    force_rmtree(work)
    return dest
