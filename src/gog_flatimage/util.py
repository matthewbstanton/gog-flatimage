"""Shared helpers: logging, downloads, subprocesses, file trees."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

log = logging.getLogger("gog_flatimage")

CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "gog-flatimage"

USER_AGENT = "gog-flatimage/0.1"


class BuildError(Exception):
    """A build step failed in a way the user should be told about."""


def slugify(text: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-")
    return slug or "game"


def fetch_json(url: str) -> dict | list:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.load(resp)


def github_release(repo: str, tag: str = "latest") -> dict:
    path = "latest" if tag == "latest" else f"tags/{tag}"
    return fetch_json(f"https://api.github.com/repos/{repo}/releases/{path}")


def download(url: str, dest: Path) -> Path:
    """Download url to dest (atomically, via a .part file). Skips if dest exists."""
    if dest.exists():
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    log.info("Downloading %s", url)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=60) as resp, open(part, "wb") as out:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        last_pct = -1
        while chunk := resp.read(1 << 20):
            out.write(chunk)
            done += len(chunk)
            if total and sys.stderr.isatty():
                pct = done * 100 // total
                if pct != last_pct:
                    print(f"\r  {done >> 20} / {total >> 20} MiB ({pct}%)", end="", file=sys.stderr)
                    last_pct = pct
        if total and sys.stderr.isatty():
            print(file=sys.stderr)
    part.rename(dest)
    return dest


def run(cmd: list[str | os.PathLike], *, env: dict | None = None, cwd: Path | None = None,
        check: bool = True) -> int:
    log.debug("$ %s", " ".join(str(c) for c in cmd))
    rc = subprocess.call([str(c) for c in cmd], env=env, cwd=cwd)
    if check and rc != 0:
        raise BuildError(f"command failed with exit code {rc}: {cmd[0]}")
    return rc


def _link_or_copy(src: str, dst: str) -> None:
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def link_tree(src: Path, dst: Path) -> None:
    """Mirror src into dst using hardlinks where possible (fast, no extra disk)."""
    shutil.copytree(src, dst, symlinks=True, copy_function=_link_or_copy, dirs_exist_ok=True)


def resolve_case_insensitive(base: Path, rel: str) -> Path | None:
    """Resolve a Windows-style relative path under base, ignoring case."""
    cur = base
    for part in re.split(r"[\\/]+", rel.strip("\\/")):
        if not part or part == ".":
            continue
        exact = cur / part
        if exact.exists():
            cur = exact
            continue
        try:
            match = next((p for p in cur.iterdir() if p.name.lower() == part.lower()), None)
        except (NotADirectoryError, FileNotFoundError):
            return None
        if match is None:
            return None
        cur = match
    return cur


def force_rmtree(path: Path) -> None:
    """rmtree that also removes read-only directories left behind by containers."""
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists():
        subprocess.call(["chmod", "-R", "u+rwX", str(path)])
        shutil.rmtree(path)


def copy_file(src: Path, dst: Path) -> None:
    """Copy a (possibly huge) file, using a reflink when the filesystem supports it."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    run(["cp", "--reflink=auto", src, dst])
