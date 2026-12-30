"""Install a GOG game with Proton inside a FlatImage and commit it into one file."""

from __future__ import annotations

import fcntl
import json
import shutil
import subprocess
from dataclasses import dataclass, field, replace
from importlib import resources
from pathlib import Path, PurePosixPath

from .discover import FolderSource, GameSource, discover
from .launch_script import DEFAULT_MOUSE_CLICK, keys_text, write_batocera_script, write_launch_script
from .gog_linux import extract_game
from .linux_archive import extract_archive, is_linux_archive
from .hexpatch import apply_patch, parse_patches
from .osk import DEFAULT_COMBO, OSK_BIN, OSK_CONFIG, ensure_osk, osk_config
from .flatimage import ALL_PERMS, DEFAULT_DISTRO, DEFAULT_VERSION, FlatImage, image_cmd
from .gameinfo import GameInfo, guess_linux_exe, find_programs, launcher_names, read_game_info
from .proton import ensure_proton, lookup_umu_id, proton_version
from .runtime import PROTON_PATH, ensure_runtime
from .steam import SteamSource
from .util import BuildError, copy_file, force_rmtree, log, resolve_case_insensitive, run

Source = GameSource | SteamSource | FolderSource

# Container layout
GOG_ROOT = "/opt/gog"
COMPAT = f"{GOG_ROOT}/compat"
LINUX_GAMES = f"{GOG_ROOT}/linux"  # native Linux builds: run directly, no Wine prefix
GAMES_WIN = r"C:\Games"
LAUNCHER = "/usr/local/bin/gog-launch"
# Not under /mnt, /media or $HOME: the media/home permissions mount the host's over those.
INSTALLERS_MNT = "/opt/gog-installers"

# Games get full host access unless a game's settings narrow it down.
DEFAULT_PERMS = list(ALL_PERMS)

INNO_SILENT = ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-", "/NOICONS"]


@dataclass
class BuildOptions:
    output_dir: Path
    work_dir: Path
    proton: str | None = None
    fim_version: str = DEFAULT_VERSION
    distro: str = DEFAULT_DISTRO
    compression_level: int | None = None
    perms: list[str] = field(default_factory=lambda: list(DEFAULT_PERMS))
    include_dlc: bool = True
    exclude_dlc: list[str] = field(default_factory=list)  # DLC installer file names to skip
    include_patches: bool = True
    exclude_patches: list[str] = field(default_factory=list)  # patch file names to skip
    platform: str | None = None  # Steam games: "windows" / "linux" (default: the installed build)
    launch_script: bool = False  # also write a plain <Game>.sh next to the image
    batocera: bool = False  # also write dist/batocera/<Game>.sh + .sh.keys for Batocera's Ports
    batocera_xbox_name: bool = False  # the Batocera script renames Xbox pads so Unity games map them right
    batocera_keys: Path | None = None  # .keys file copied next to the Batocera script (default: Hotkey + Start quits)
    batocera_mouse: str | None = None  # "left" / "right" stick moves a virtual mouse (Batocera's evmapy)
    batocera_mouse_click: str = DEFAULT_MOUSE_CLICK  # pad button for the mouse's left click
    sdl_input: bool = True  # Proton reads controllers through SDL instead of hidraw (PROTON_PREFER_SDL)
    virtual_keyboard: bool = False  # add the on-screen keyboard (osk.py), shown with virtual_keyboard_combo
    virtual_keyboard_combo: str = DEFAULT_COMBO
    exe: str | None = None
    launchers: list[str] = field(default_factory=list)  # several exes, each with its own launch scripts
    hex_patches: list[str] = field(default_factory=list)  # file:offset:original:new, written after install
    args: list[str] | None = None
    name: str | None = None
    keep_work: bool = False
    reinstall: bool = False
    rebuild_runtime: bool = False
    replace: bool = True  # False: keep an existing image in output_dir and only (re)write the launch scripts


def selected_dlcs(src: Source, opts: BuildOptions) -> list:
    if not opts.include_dlc or isinstance(src, SteamSource):
        return []
    return [d for d in src.dlcs if d.exe.name not in opts.exclude_dlc]


def selected_patches(src: Source, opts: BuildOptions) -> list:
    if not opts.include_patches or isinstance(src, SteamSource):
        return []
    return [p for p in src.patches if p.exe.name not in opts.exclude_patches]


def container_env(umu_id: str, store: str = "gog", sdl_input: bool = True) -> dict[str, str]:
    env = {
        # Stable, writable home inside the image (shader caches, fontconfig, ...).
        "HOME": f"{GOG_ROOT}/home",
        "STEAM_COMPAT_DATA_PATH": COMPAT,
        "STEAM_COMPAT_CLIENT_INSTALL_PATH": COMPAT,
        "WINEPREFIX": f"{COMPAT}/pfx",
        # UMU_ID puts GE-Proton in no-Steam mode and selects protonfixes for the game.
        "UMU_ID": umu_id,
        "STORE": store,
        # Never write .desktop files / file associations to the host.
        "WINEDLLOVERRIDES": "winemenubuilder.exe=d",
    }
    if sdl_input:
        # Some games (e.g. Rewired ones) ignore pads that Wine exposes through hidraw.
        env["PROTON_PREFER_SDL"] = "1"
    return env


def _host(img: FlatImage, container_path: str) -> Path:
    """Where a container path lives in the uncommitted overlay, seen from the host."""
    return img.upper / container_path.lstrip("/")


def _write_host(img: FlatImage, container_path: str, data: bytes, mode: int = 0o644) -> None:
    """Drop a file straight into the overlay (parents may only exist in lower layers)."""
    path = _host(img, container_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(mode)


def _prepare(img: FlatImage, opts: BuildOptions, umu_id: str, store: str) -> None:
    img.set_perms(opts.perms)
    img.set_env(container_env(umu_id, store, opts.sdl_input))
    img.clear_binds()
    # First container run creates the overlay; then drop the launcher in from the host.
    img.exec("mkdir", "-p", f"{GOG_ROOT}/home", COMPAT)
    _write_host(img, LAUNCHER, resources.files("gog_flatimage").joinpath("data/gog-launch").read_bytes(), 0o755)


def game_dir_in_image(src: Source) -> str:
    if src.effective_platform == "linux":
        return f"{LINUX_GAMES}/{src.id}"
    return f"{COMPAT}/pfx/drive_c/Games/{src.id}"


def install_steam(img: FlatImage, src: SteamSource, opts: BuildOptions, runtime: Path) -> None:
    """Copy a Steam game into the image (into a fresh prefix if it's a Windows build).

    The files come from Steam's install folder, or, when the other platform's build is
    wanted, are downloaded with DepotDownloader first.
    """
    content = src.game.install_dir
    if src.needs_download:
        from .steam_depot import download_depot
        content = download_depot(src.game.appid, src.effective_platform, runtime)
    _prepare(img, opts, src.game.appid, "steam")
    if src.effective_platform == "windows":
        log.info("Creating the Wine prefix")
        img.exec(LAUNCHER, "--proton", "wineboot", "-u")
    dest = _host(img, game_dir_in_image(src))
    log.info("Copying the %s build of %s from %s", src.effective_platform, src.game.name, content)
    dest.parent.mkdir(parents=True, exist_ok=True)
    # --reflink: instant and space-free on btrfs/xfs; a normal copy elsewhere. Never hardlinks:
    # anything the build writes must not leak back into Steam's copy.
    run(["cp", "-a", "--reflink=auto", f"{content}/.", dest])
    force_rmtree(dest / ".DepotDownloader")  # DepotDownloader's bookkeeping, not game files


def install_folder(img: FlatImage, src: FolderSource, opts: BuildOptions) -> None:
    """Copy an installed game's files into the image (Windows: into a fresh prefix)."""
    _prepare(img, opts, "umu-default", "none")
    if src.platform == "windows":
        log.info("Creating the Wine prefix")
        img.exec(LAUNCHER, "--proton", "wineboot", "-u")
    dest = _host(img, game_dir_in_image(src))
    log.info("Copying %s", src.root)
    dest.mkdir(parents=True, exist_ok=True)
    # --reflink: instant and space-free on btrfs/xfs. Never hardlinks: the game writing into
    # its own folder must not change the source copy.
    run(["cp", "-a", "--reflink=auto", f"{src.root}/.", dest])
    (dest / "gog-flatimage.properties").unlink(missing_ok=True)


def install_gog_linux(img: FlatImage, src: GameSource, opts: BuildOptions) -> None:
    """Extract GOG Linux installers or game tarballs (base game, then DLC) straight into the image."""
    _prepare(img, opts, "umu-default", "gog")
    dest = _host(img, game_dir_in_image(src))
    installers = [src.base, *selected_dlcs(src, opts)]
    for n, inst in enumerate(installers, 1):
        log.info("[%d/%d] Extracting %s", n, len(installers), inst.exe.name)
        (extract_archive if is_linux_archive(inst.exe) else extract_game)(inst.exe, dest)


def install(img: FlatImage, src: GameSource, opts: BuildOptions, logs: Path) -> None:
    if src.platform == "linux":
        return install_gog_linux(img, src, opts)
    _prepare(img, opts, "umu-default", "gog")
    img.bind("ro", src.root, INSTALLERS_MNT)

    patches = selected_patches(src, opts)
    installers = [src.base, *patches, *selected_dlcs(src, opts)]
    drive_c = _host(img, f"{COMPAT}/pfx/drive_c")
    for n, inst in enumerate(installers, 1):
        rel = inst.exe.relative_to(src.root).as_posix()
        log.info("[%d/%d] %s %s", n, len(installers), "Patching with" if inst in patches else "Installing",
                 inst.exe.name)
        win_log = f"gog-install-{n}.log"
        rc = img.exec(LAUNCHER, "--proton", f"{INSTALLERS_MNT}/{rel}", *INNO_SILENT,
                      f"/DIR={GAMES_WIN}\\{src.id}", f"/LOG=C:\\{win_log}", check=False)
        if (drive_c / win_log).exists():
            shutil.move(drive_c / win_log, logs / f"{n:02d}-{inst.exe.stem}.log")
        if rc != 0:
            raise BuildError(f"{inst.exe.name} failed with exit code {rc}; see logs in {logs}")


def clean_overlay(img: FlatImage) -> None:
    """Drop build-time junk so it doesn't end up in the committed layer."""
    for path in ("tmp", "run", "var/cache", "var/log", f"{GOG_ROOT}/home/.cache", INSTALLERS_MNT, "mnt/gog-installers",
                 f"{COMPAT}/pfx/drive_c/users/steamuser/Temp", f"{COMPAT}/pfx/drive_c/windows/temp"):
        force_rmtree(_host(img, path))


def _launchers(game_dir: Path, info: GameInfo, exes: list[str], args: list[str] | None) -> list[GameInfo]:
    """One launch target per exe. A single one keeps the game's name (and its info's arguments)."""
    if not exes:
        return [info]
    found = []
    for exe in exes:
        path = resolve_case_insensitive(game_dir, exe)
        if path is None or not path.is_file() or not path.resolve().is_relative_to(game_dir.resolve()):
            raise BuildError(f"launcher {exe} is not in the game folder")
        found.append(str(PurePosixPath(path.relative_to(game_dir))))
    if found == [info.exe]:
        return [info]
    names = [info.name] if len(found) == 1 else launcher_names(found)
    return [GameInfo(info.game_id, name, exe, list(args or [])) for name, exe in zip(names, found)]


def package(img: FlatImage, src: Source, opts: BuildOptions, proton_dir: Path) -> list[GameInfo]:
    game_dir_c = game_dir_in_image(src)
    game_dir = _host(img, game_dir_c)
    if not game_dir.is_dir() or not any(game_dir.iterdir()):
        raise BuildError(f"installer produced no files in {game_dir}; rerun with --reinstall")

    for patch in parse_patches(opts.hex_patches):
        log.info("Hex patch %s: %s", patch, "applied" if apply_patch(game_dir, patch) else "already applied")
    linux = src.effective_platform == "linux"
    exes = opts.launchers
    if isinstance(src, FolderSource):
        exes = exes or ([opts.exe] if opts.exe else find_programs(game_dir, src.platform))
        if not exes:
            raise BuildError(f"no game program found in {src.root}; pick one in the UI or pass --launchers")
        info = GameInfo(None, src.display_name, exes[0])
    elif linux and any(game_dir.glob("goggame-*.info")):
        info = read_game_info(game_dir, src.display_name)  # GOG Linux builds ship the same launch metadata
    elif linux:
        exe = opts.exe or guess_linux_exe(game_dir)
        if not exe:
            raise BuildError(f"no Linux program found in {game_dir}; set the executable with --exe")
        info = GameInfo(None, src.display_name, exe)
    else:
        info = read_game_info(game_dir, src.display_name)
    if opts.exe and not opts.launchers:
        info.exe, info.workdir = opts.exe, None
    if opts.args is not None:
        info.args = opts.args
    launchers = _launchers(game_dir, info, exes, opts.args)
    info = launchers[0]
    for target in launchers:
        log.info("Game: %s -> %s %s", target.name, target.exe, " ".join(target.args))

    if isinstance(src, SteamSource):
        # A numeric UMU_ID makes protonfixes use its Steam fixes for this app id.
        umu_id, store = src.game.appid, "steam"
    elif isinstance(src, FolderSource):
        umu_id, store = "umu-default", "none"
    else:
        umu_id, store = (lookup_umu_id(proton_dir, info.game_id) if info.game_id else None) or "umu-default", "gog"
    _write_host(img, f"{GOG_ROOT}/game.json", json.dumps({
        "id": src.id,
        "name": src.display_name if len(launchers) > 1 else info.name,
        "gog_id": info.game_id,
        "steam_appid": src.game.appid if isinstance(src, SteamSource) else None,
        "platform": "linux" if linux else "windows",
        "version": src.version,
        "dlcs": [d.name for d in selected_dlcs(src, opts)],
        "patches": [p.name for p in selected_patches(src, opts)],
        "proton": proton_version(proton_dir),
        "game_dir": game_dir_c,
        "exe": info.exe,
        "args": info.args,
        "workdir": info.workdir,
        # The first one is the default; `./Game.flatimage --game NAME` starts another.
        "hex_patches": opts.hex_patches,
        "launchers": [{"name": t.name, "exe": t.exe, "args": t.args, "workdir": t.workdir} for t in launchers],
    }, indent=2).encode())

    _add_osk(img, opts)
    clean_overlay(img)
    img.clear_binds()
    img.set_env(container_env(umu_id, store, opts.sdl_input))
    img.set_perms(opts.perms)
    img.set_boot(LAUNCHER)
    img.commit(opts.compression_level)
    return launchers


def _add_osk(img: FlatImage, opts: BuildOptions) -> None:
    """Add or remove the on-screen keyboard (a reused install may have it from an earlier run)."""
    if not opts.virtual_keyboard:
        for path in (OSK_BIN, OSK_CONFIG):
            _host(img, path).unlink(missing_ok=True)
        return
    log.info("Adding the on-screen keyboard (show/hide: %s)", opts.virtual_keyboard_combo)
    _write_host(img, OSK_BIN, ensure_osk().read_bytes(), 0o755)
    _write_host(img, OSK_CONFIG, osk_config(opts.virtual_keyboard_combo).encode())


def output_path(src: Source, opts: BuildOptions) -> Path:
    return (opts.output_dir / f"{opts.name or src.id}.flatimage").resolve()


def _image_launchers(image: Path, fallback: str) -> list[str]:
    """The launcher names recorded in a built image's game.json (one: the game name)."""
    try:
        out = subprocess.run(image_cmd(image, "fim-exec", "cat", f"{GOG_ROOT}/game.json"), capture_output=True,
                             text=True, timeout=120).stdout
        cfg = json.loads(out)
        names = [t["name"] for t in cfg.get("launchers") or []]
        return names if len(names) > 1 else [cfg.get("name") or fallback]
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError, KeyError, TypeError) as e:
        log.debug("Could not read the game name from %s: %s", image.name, e)
        return [fallback]


def _write_scripts(out: Path, names: list[str], opts: BuildOptions) -> None:
    """Scripts for every launcher; with several, each one passes --game to pick its exe."""
    for name in names:
        game = name if len(names) > 1 else None
        if opts.launch_script:
            write_launch_script(out, name, game)
        if opts.batocera:
            write_batocera_script(out, name, opts.batocera_xbox_name, game, opts.batocera_keys,
                                  opts.batocera_mouse, opts.batocera_mouse_click)


def build_game(src: Source, opts: BuildOptions) -> Path:
    # One build per game at a time: two builds sharing build/<id>/ wreck each other's image.
    opts.work_dir.mkdir(parents=True, exist_ok=True)
    with open(opts.work_dir / f".{src.id}.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BuildError(f"{src.id} is already being built by another process") from None
        if opts.batocera:
            if opts.batocera_keys:  # relative to the game's folder, like its settings file
                opts = replace(opts, batocera_keys=(src.root / opts.batocera_keys).resolve())
            keys_text(opts.batocera_keys, opts.batocera_mouse, opts.batocera_mouse_click)  # now, not after a long build
        out = output_path(src, opts)
        if out.exists() and not opts.replace:
            log.info("Keeping the existing %s", out)
            if not (opts.launch_script or opts.batocera):
                log.info("No launch scripts are enabled, so there is nothing else to do")
            else:
                _write_scripts(out, _image_launchers(out, src.display_name), opts)
            return out
        return _build_locked(src, opts)


def _build_locked(src: Source, opts: BuildOptions) -> Path:
    if opts.platform:
        if opts.platform not in ("windows", "linux"):
            raise BuildError(f"platform must be windows or linux, not {opts.platform!r}")
        if isinstance(src, SteamSource):
            src = SteamSource(src.game, src.root, opts.platform)
        elif opts.platform != src.platform:
            src = discover(src.root, src.id, opts.platform)
    parse_patches(opts.hex_patches)  # a typo should fail now, not after a long install
    flavor = f"{src.kind}-{src.effective_platform}"
    proton_dir = ensure_proton(opts.proton)
    runtime = ensure_runtime(proton_dir, opts.fim_version, opts.distro, opts.rebuild_runtime)

    work = (opts.work_dir / src.id).resolve()
    logs = work / "logs"
    img = FlatImage(work / f"{src.id}.flatimage")
    marker = work / ".installed"

    # The marker records what was installed, so switching a Steam game's platform starts over.
    if marker.exists() and img.path.exists() and marker.read_text() == flavor and not opts.reinstall:
        log.info("Reusing the install from a previous run (pass --reinstall to start over)")
    else:
        force_rmtree(work)
        logs.mkdir(parents=True)
        copy_file(runtime, img.path)
        img.path.chmod(0o755)
        if isinstance(src, SteamSource):
            install_steam(img, src, opts, runtime)
        elif isinstance(src, FolderSource):
            install_folder(img, src, opts)
        else:
            install(img, src, opts, logs)
        marker.write_text(flavor)

    launchers = package(img, src, opts, proton_dir)

    opts.output_dir.mkdir(parents=True, exist_ok=True)
    out = output_path(src, opts)
    if out.exists():
        out.unlink()
    shutil.move(img.path, out)
    force_rmtree(img.data_dir)
    if not opts.keep_work:
        force_rmtree(work)
    log.info("Built %s (%.1f GiB)", out, out.stat().st_size / 2**30)
    _write_scripts(out, [t.name for t in launchers], opts)
    if src.game.uses_steam_api if isinstance(src, SteamSource) else getattr(src, "uses_steam_api", False):
        log.warning("%s ships Steam's API: it may refuse to start without the Steam client", src.display_name)
    return out
