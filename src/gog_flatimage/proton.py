"""Find, list and fetch Proton builds."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import tarfile
import time
from dataclasses import dataclass
from pathlib import Path

from .util import CACHE_DIR, BuildError, download, fetch_json, github_release, log, run

GE_PROTON_REPO = "GloriousEggroll/proton-ge-custom"
PROTON_CACHE = CACHE_DIR / "proton"
DOWNLOAD_CACHE = CACHE_DIR / "downloads"
RELEASES_CACHE = CACHE_DIR / "ge-proton-releases.json"


def _is_proton(path: Path) -> bool:
    return (path / "proton").is_file() and (path / "files").is_dir()


def _cached(tag: str) -> Path | None:
    for path in sorted(PROTON_CACHE.glob(f"{tag}*")):
        # Exact match: a prefix glob alone would let GE-Proton11-1 pick up GE-Proton11-19.
        if _is_proton(path) and proton_version(path) == tag:
            return path
    return None


def cached_ge_versions() -> list[str]:
    """GE-Proton releases already downloaded into the cache, newest first."""
    if not PROTON_CACHE.is_dir():
        return []
    return sorted({proton_version(p) for p in PROTON_CACHE.iterdir() if _is_proton(p)}, key=_version_key, reverse=True)


def _version_key(tag: str) -> list:
    return [int(n) if n.isdigit() else n for n in tag.replace("-", ".").split(".")]


def list_ge_releases(refresh: bool = False, max_age: float = 86400, offline: bool = False) -> list[str]:
    """GE-Proton release tags, newest first. Cached for a day; stale cache if offline."""
    cached: list[str] = []
    try:
        data = json.loads(RELEASES_CACHE.read_text())
        cached = data["tags"]
        if offline or (not refresh and time.time() - data["fetched"] < max_age):
            return cached
    except (OSError, ValueError, KeyError):
        if offline:
            return []
    try:
        tags: list[str] = []
        for page in (1, 2):
            releases = fetch_json(f"https://api.github.com/repos/{GE_PROTON_REPO}/releases?per_page=100&page={page}")
            # Pre-2022 "6.x-GE" releases use a different archive layout; skip them.
            tags += [r["tag_name"] for r in releases
                     if r["tag_name"].startswith("GE-Proton") and not r.get("draft") and not r.get("prerelease")]
            if len(releases) < 100:
                break
    except Exception as e:  # noqa: BLE001 - offline / rate limited: fall back to what we have
        log.debug("Could not list GE-Proton releases: %s", e)
        return cached
    RELEASES_CACHE.parent.mkdir(parents=True, exist_ok=True)
    RELEASES_CACHE.write_text(json.dumps({"fetched": time.time(), "tags": tags}))
    return tags


@dataclass(frozen=True)
class InstalledProton:
    name: str
    path: Path
    source: str


def _proton_search_dirs() -> list[tuple[Path, str]]:
    from .steam import steam_roots

    home = Path.home()
    data = Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share")
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    flatpak = home / ".var/app"
    roots = steam_roots()
    dirs = [(root / "compatibilitytools.d", src) for root, src in roots]
    # Valve's own builds; they expect Steam's runtime, so they may not work as well as GE.
    dirs += [(root / "steamapps/common", f"{src}, Valve") for root, src in roots]
    dirs += [
        (Path("/usr/share/steam/compatibilitytools.d"), "system"),
        (Path("/usr/local/share/steam/compatibilitytools.d"), "system"),
        (config / "heroic/tools/proton", "Heroic"),
        (flatpak / "com.heroicgameslauncher.hgl/config/heroic/tools/proton", "Heroic (Flatpak)"),
        (data / "lutris/runners/proton", "Lutris"),
        (flatpak / "net.lutris.Lutris/data/lutris/runners/proton", "Lutris (Flatpak)"),
    ]
    return dirs


def find_installed_protons() -> list[InstalledProton]:
    """Proton builds installed by Steam, Heroic, Lutris, ProtonUp-Qt etc. (native or Flatpak)."""
    found: dict[Path, InstalledProton] = {}
    for base, source in _proton_search_dirs():
        try:
            entries = sorted(base.iterdir())
        except OSError:
            continue
        for path in entries:
            if source.endswith("Valve") and not path.name.lower().startswith("proton"):
                continue
            if not _is_proton(path):
                continue
            real = path.resolve()
            if real not in found:  # ~/.steam/root and friends are usually symlinks to one Steam
                found[real] = InstalledProton(path.name, path, source)
    return sorted(found.values(), key=lambda p: _version_key(p.name), reverse=True)


def ensure_proton(spec: str | None = None) -> Path:
    """Return a Proton directory.

    spec may be a path to an existing Proton install, a GE-Proton release tag
    (e.g. ``GE-Proton11-19``) or ``None``/``latest`` for the newest release.
    Downloads are verified against the published sha512 and cached.
    """
    if spec and (local := Path(spec).expanduser()).exists():
        if not _is_proton(local):
            raise BuildError(f"{local} does not look like a Proton directory")
        return local.resolve()

    tag = spec or "latest"
    if tag != "latest" and (cached := _cached(tag)):
        return cached

    release = github_release(GE_PROTON_REPO, tag)
    tag = release["tag_name"]
    if cached := _cached(tag):
        log.info("Using cached %s", cached.name)
        return cached

    assets = {a["name"]: a["browser_download_url"] for a in release["assets"]}
    tar_name = next((n for n in (f"{tag}-x86_64.tar.gz", f"{tag}.tar.gz") if n in assets), None)
    if tar_name is None:
        raise BuildError(f"no x86_64 tarball in GE-Proton release {tag}")
    tarball = download(assets[tar_name], DOWNLOAD_CACHE / tar_name)

    sum_name = tar_name.removesuffix(".tar.gz") + ".sha512sum"
    if sum_name in assets:
        expected = download(assets[sum_name], DOWNLOAD_CACHE / sum_name).read_text().split()[0]
        if file_digest(tarball, "sha512") != expected:
            tarball.unlink()
            raise BuildError(f"sha512 mismatch for {tar_name}; deleted, please retry")

    with tarfile.open(tarball) as tf:
        top = {m.name.split("/", 1)[0] for m in tf.getmembers()}
    if len(top) != 1:
        raise BuildError(f"unexpected layout in {tar_name}")
    PROTON_CACHE.mkdir(parents=True, exist_ok=True)
    log.info("Extracting %s", tar_name)
    run(["tar", "-xzf", tarball, "-C", PROTON_CACHE])
    dest = PROTON_CACHE / top.pop()
    if not _is_proton(dest):
        raise BuildError(f"extracted {tar_name} but no proton script found")
    return dest


def file_digest(path: Path, algo: str) -> str:
    h = hashlib.new(algo)
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def proton_version(proton_dir: Path) -> str:
    try:
        return (proton_dir / "version").read_text().split()[-1]
    except (OSError, IndexError):
        return proton_dir.name


def lookup_umu_id(proton_dir: Path, gog_id: str) -> str | None:
    """Map a GOG product id to its umu id via protonfixes' bundled database."""
    db = proton_dir / "protonfixes" / "umu-database.csv"
    if not db.is_file():
        return None
    with open(db, newline="", encoding="utf-8") as f:
        for row in csv.reader(f):
            if len(row) > 3 and row[1] == "gog" and row[2] == gog_id:
                return row[3]
    return None
