"""Thin wrapper around a FlatImage binary and its ``fim-*`` commands.

See https://github.com/flatimage/flatimage (v2 command set).
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from .proton import DOWNLOAD_CACHE, file_digest
from .util import BuildError, download, github_release, log, run

FLATIMAGE_REPO = "flatimage/flatimage"
DEFAULT_VERSION = "v2.0.1"
DEFAULT_DISTRO = "arch"

# Set by the gog-flatimage bundle's boot script (see bundle.py): FlatImages started from
# inside a FlatImage hang, so the bundle runs them on the host through fim_portal.
PORTAL_ENV = "GOG_FLATIMAGE_PORTAL"
# On the host: clear the bundle's own FIM_* variables (listed by the boot script), which
# would make the image think it is the bundle; then run it in its own session, listed in
# a file (/tmp is shared) while it runs. Killing fim_portal doesn't reach the host side,
# so stop_host_processes() kills what's listed.
_HOST_RUN = """unset $GOG_FLATIMAGE_FIM_VARS; cd "$2" 2>/dev/null || cd /; groups=$1; shift 2
exec setsid -w sh -c 'echo $$ >> "$0"; "$@"; rc=$?; sed -i "/^$$\\$/d" "$0"; exit $rc' "$groups" "$@"
"""


def _wordexp_escape(path: str) -> str:
    return "".join(c if c.isalnum() or c in "/._-+,:=@%" else "\\" + c for c in path)


def _host_groups() -> Path:
    return Path(f"/tmp/gog-flatimage-{os.getpid()}.groups")


def image_cmd(*args: str | os.PathLike) -> list[str]:
    """Command line that runs a FlatImage, on the host when we are inside the bundle."""
    cmd = [str(a) for a in args]
    if os.environ.get(PORTAL_ENV):
        return ["fim_portal", "sh", "-c", _HOST_RUN, "sh", str(_host_groups()), os.getcwd(),
                os.path.abspath(cmd[0]), *cmd[1:]]
    return cmd


def stop_host_processes() -> None:
    """Kill the images this process started on the host through the portal (bundle only)."""
    groups = _host_groups()
    try:
        ids = groups.read_text().split()
    except OSError:
        return
    if ids:
        subprocess.run(["fim_portal", "sh", "-c", 'for g; do kill -TERM -- "-$g" 2>/dev/null; done; true', "sh",
                        *ids], timeout=30, check=False)
    groups.unlink(missing_ok=True)


# Everything `fim-perms` accepts (besides the catch-all "all").
ALL_PERMS = ["audio", "dbus_system", "dbus_user", "dev", "gpu", "home", "input", "media",
             "network", "optical", "shm", "udev", "usb", "wayland", "xorg"]


def ensure_base(version: str = DEFAULT_VERSION, distro: str = DEFAULT_DISTRO) -> Path:
    """Download (and cache) a FlatImage base image, verified by GitHub's asset digest."""
    return download_release_asset(FLATIMAGE_REPO, version, f"{distro}-x86_64.flatimage",
                                  DOWNLOAD_CACHE / f"{distro}-x86_64-{version}.flatimage")


def download_release_asset(repo: str, tag: str, name: str, dest: Path) -> Path:
    """Download (and cache) a GitHub release asset, verified by GitHub's asset digest."""
    if dest.exists():
        return dest
    release = github_release(repo, tag)
    asset = next((a for a in release["assets"] if a["name"] == name), None)
    if asset is None:
        raise BuildError(f"{repo} {tag} has no {name} asset")
    part = download(asset["browser_download_url"], dest.with_name(dest.name + ".unverified"))
    # The release's .sha256sum files have been stale before; the API digest is authoritative.
    algo, _, expected = (asset.get("digest") or "").partition(":")
    if expected and file_digest(part, algo) != expected:
        part.unlink()
        raise BuildError(f"{algo} mismatch for {asset['name']}; deleted, please retry")
    part.rename(dest)
    return dest


class FlatImage:
    def __init__(self, path: Path):
        self.path = path.resolve()

    @property
    def data_dir(self) -> Path:
        """Host directory holding uncommitted changes and runtime state."""
        return self.path.parent / f".{self.path.name}.data"

    @property
    def upper(self) -> Path:
        """Writable overlay layer: the container's / as seen from the host."""
        return self.data_dir / "root"

    def fim(self, command: str, *args: str | os.PathLike, env: dict | None = None, check: bool = True) -> int:
        full_env = dict(os.environ, **(env or {}))
        return run(image_cmd(self.path, f"fim-{command}", *args), env=full_env, check=check)

    def exec(self, *args: str | os.PathLike, check: bool = True) -> int:
        return self.fim("exec", *args, check=check)

    def root(self, *args: str | os.PathLike, check: bool = True) -> int:
        return self.fim("root", *args, check=check)

    def set_perms(self, perms: list[str]) -> None:
        if perms:
            self.fim("perms", "set", ",".join(perms))
        else:
            self.fim("perms", "clear")

    def set_env(self, env: dict[str, str]) -> None:
        self.fim("env", "set", *(f"{k}={v}" for k, v in env.items()))

    def bind(self, kind: str, src: str | os.PathLike, dst: str, expand: bool = False) -> None:
        """Bind src to dst. FlatImage word-expands both, so a space would silently break the
        bind (it just doesn't appear); paths are escaped unless ``expand`` asks for $VARS."""
        if not expand:
            src, dst = _wordexp_escape(str(src)), _wordexp_escape(dst)
        self.fim("bind", "add", kind, src, dst)

    def clear_binds(self) -> None:
        out = subprocess.run(image_cmd(self.path, "fim-bind", "list"), capture_output=True, text=True,
                             check=True).stdout
        binds = json.loads(out) if out.strip() else {}
        # Indices shift on delete, so remove from the highest down.
        for index in sorted((int(i) for i in binds), reverse=True):
            self.fim("bind", "del", str(index))

    def set_boot(self, program: str, *args: str) -> None:
        self.fim("boot", "set", program, *args)

    def add_layer_from_dir(self, src: Path, layer: Path) -> None:
        self.fim("layer", "create", src, layer)
        self.fim("layer", "add", layer)
        layer.unlink()

    def commit(self, compression_level: int | None = None) -> None:
        env = {"FIM_COMPRESSION_LEVEL": str(compression_level)} if compression_level is not None else None
        log.info("Compressing changes into %s (this can take a while)", self.path.name)
        self.fim("layer", "commit", "binary", env=env)
