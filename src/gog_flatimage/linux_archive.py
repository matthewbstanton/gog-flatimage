"""Linux games shipped as plain tarballs (e.g. Factorio's factorio_linux_<ver>.tar.xz from
factorio.com): unpacked into the image and run natively, like GOG's Linux installers.

Such archives usually hold one top folder (factorio/); its contents become the game
folder, so the program sits where it would after unpacking it by hand and cd-ing in.
"""

from __future__ import annotations

import shutil
import tarfile
from pathlib import Path

from .util import BuildError, force_rmtree, log

SUFFIXES = (".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz", ".tar.zst", ".tzst")


def is_linux_archive(path: Path) -> bool:
    return path.is_file() and path.name.lower().endswith(SUFFIXES)


def extract_archive(archive: Path, dest: Path) -> None:
    """Unpack archive into dest (merging with what's there), keeping modes and symlinks."""
    stage = dest.parent / f".unpack-{dest.name}"
    force_rmtree(stage)
    stage.mkdir(parents=True)
    try:
        # Streamed ("r|"): a multi-GB .tar.xz is read once. The "data" filter refuses absolute
        # paths, ".." and links pointing out of the folder.
        with tarfile.open(archive, "r|*") as tar:
            tar.extractall(stage, filter="data")
    except (tarfile.TarError, OSError) as e:
        force_rmtree(stage)
        raise BuildError(f"can't unpack {archive.name}: {e}") from None
    entries = list(stage.iterdir())
    if not entries:
        force_rmtree(stage)
        raise BuildError(f"{archive.name} is empty")
    top = entries[0] if len(entries) == 1 and entries[0].is_dir() and not entries[0].is_symlink() else stage
    if dest.exists():
        shutil.copytree(top, dest, symlinks=True, dirs_exist_ok=True)
    else:
        top.rename(dest)
    force_rmtree(stage)
    log.info("Unpacked %s%s", archive.name, f" (its {top.name}/ folder)" if top is not stage else "")
