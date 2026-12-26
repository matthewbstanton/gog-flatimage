"""Download a Steam game's files for a platform Steam didn't install, with DepotDownloader.

DepotDownloader (https://github.com/SteamRE/DepotDownloader) logs in with the
user's own Steam account and only downloads games that account owns. The first
login shows a QR code to scan with the Steam mobile app; DepotDownloader then
keeps a login token (in ~/.local/share/IsolatedStorage) and we remember the
account name, so later downloads need no interaction.

It runs inside the runtime image: its bundled .NET needs OpenSSL 3, which hosts
with only OpenSSL 4 (e.g. Fedora 45) lack.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

from .flatimage import FlatImage, image_cmd
from .util import CACHE_DIR, BuildError, copy_file, download, log

DD_VERSION = "3.4.0"
DD_URL = f"https://github.com/SteamRE/DepotDownloader/releases/download/DepotDownloader_{DD_VERSION}/DepotDownloader-linux-x64.zip"
DD_DIR = CACHE_DIR / "tools" / f"depotdownloader-{DD_VERSION}"
DEPOT_CACHE = CACHE_DIR / "steam"
ACCOUNT_FILE = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "gog-flatimage" / "steam-account"

SUCCESS_RE = re.compile(r"login with -username (\S+) -remember-password")


def ensure_depotdownloader() -> Path:
    exe = DD_DIR / "DepotDownloader"
    if exe.is_file():
        return exe
    archive = download(DD_URL, CACHE_DIR / "downloads" / f"DepotDownloader-{DD_VERSION}-linux-x64.zip")
    DD_DIR.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive) as z:
        z.extract("DepotDownloader", DD_DIR)
    exe.chmod(0o755)
    return exe


def saved_account() -> str | None:
    try:
        return ACCOUNT_FILE.read_text().strip() or None
    except OSError:
        return None


def _save_account(name: str) -> None:
    ACCOUNT_FILE.parent.mkdir(parents=True, exist_ok=True)
    ACCOUNT_FILE.write_text(name + "\n")


def _tools_image(runtime: Path) -> FlatImage:
    """A copy of the runtime with network and home access, kept just for running tools."""
    img = FlatImage(CACHE_DIR / "tools" / "tools.flatimage")
    stamp = img.path.with_suffix(".runtime")
    if not img.path.exists() or not stamp.exists() or stamp.read_text() != runtime.name:
        copy_file(runtime, img.path)
        img.path.chmod(0o755)
        img.set_perms(["network", "home"])
        stamp.write_text(runtime.name)
    return img


def _run(img: FlatImage, args: list[str]) -> tuple[int, str | None]:
    """Run DepotDownloader, echoing its output (so the UI can show the QR code)."""
    cmd = image_cmd(img.path, "fim-exec", "env", "DOTNET_SYSTEM_GLOBALIZATION_INVARIANT=1", *args)
    account = None
    with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, errors="replace") as proc:
        for line in proc.stdout:
            if line.startswith("I::"):
                continue
            sys.stdout.write(line)
            sys.stdout.flush()
            if m := SUCCESS_RE.search(line):
                account = m.group(1)
    return proc.returncode, account


def download_depot(appid: str, platform: str, runtime: Path) -> Path:
    """Download (or update) the `platform` build of a Steam app; returns the folder holding it."""
    dest = DEPOT_CACHE / f"{appid}-{platform}"
    dest.mkdir(parents=True, exist_ok=True)
    img = _tools_image(runtime)
    base = [str(ensure_depotdownloader()), "-app", appid, "-os", platform, "-osarch", "64",
            "-dir", str(dest), "-remember-password"]

    account = saved_account()
    log.info("Downloading the %s build of Steam app %s into %s", platform, appid, dest)
    if account:
        rc, _ = _run(img, [*base, "-username", account])
        if rc != 0:
            log.warning("Saved Steam login for %s didn't work; falling back to a QR code login", account)
            account = None
    if not account:
        log.info("Scan the QR code with the Steam mobile app (Steam Guard > Scan a QR code) to sign in")
        rc, account = _run(img, [*base, "-qr"])
        if account:
            _save_account(account)
    if rc != 0:
        raise BuildError(f"DepotDownloader failed (exit {rc}) downloading the {platform} build of app {appid}")
    if not any(p for p in dest.iterdir() if p.name != ".DepotDownloader"):
        raise BuildError(f"Steam has no {platform} build of app {appid} for this account")
    return dest
