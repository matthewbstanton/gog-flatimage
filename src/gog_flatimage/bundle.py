"""Package gog-flatimage itself as one FlatImage: Arch, Python, GTK 4 and the app.

The bundle runs anywhere FlatImages run, with no Python or GTK needed on the host.
A FlatImage started inside another one hangs while mounting its layers, so the app
runs the runtime and game images on the host through FlatImage's portal
(`flatimage.image_cmd`); everything else runs in the bundle.
"""

from __future__ import annotations

import shutil
from importlib import resources
from pathlib import Path

from .flatimage import ALL_PERMS, FlatImage, ensure_base
from .util import copy_file, force_rmtree, log

PACKAGES = ["python", "python-gobject", "gtk4", "tar", "ttf-dejavu", "noto-fonts-emoji", "adwaita-icon-theme"]

APP_DIR = "/opt/gog-flatimage"
BOOT = "/usr/local/bin/gog-flatimage"


def build_bundle(output: Path, work_dir: Path, fim_version: str, distro: str) -> Path:
    base = ensure_base(fim_version, distro)
    work = (work_dir / "bundle").resolve()
    force_rmtree(work)
    work.mkdir(parents=True)
    img = FlatImage(work / "gog-flatimage.flatimage")
    copy_file(base, img.path)
    img.path.chmod(0o755)

    log.info("Installing Python and GTK 4")
    img.set_perms(["network"])
    img.root("pacman", "-Syu", "--noconfirm", "--needed", *PACKAGES)
    img.root("pacman", "-Scc", "--noconfirm")

    log.info("Adding gog-flatimage")
    stage = work / "stage"
    shutil.copytree(Path(__file__).resolve().parent, stage / APP_DIR.lstrip("/") / "gog_flatimage",
                    ignore=shutil.ignore_patterns("__pycache__"))
    boot = stage / BOOT.lstrip("/")
    boot.parent.mkdir(parents=True)
    boot.write_bytes(resources.files("gog_flatimage").joinpath("data/gog-flatimage-boot").read_bytes())
    boot.chmod(0o755)
    img.add_layer_from_dir(stage, work / "app.layer")
    force_rmtree(stage)
    img.root("python3", "-m", "compileall", "-q", APP_DIR)  # the image is read-only once committed

    img.set_perms(ALL_PERMS)
    # Fedora Atomic and friends keep homes in /var/home, which only $HOME is mounted over.
    img.bind("rw", "$HOME", "/var/home/$USER", expand=True)
    img.set_boot(BOOT)
    img.commit()

    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output.unlink()
    shutil.move(img.path, output)
    force_rmtree(work)
    log.info("Built %s (%.0f MiB)", output, output.stat().st_size / 2**20)
    return output
