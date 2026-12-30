"""Command line interface."""

from __future__ import annotations

import argparse
import logging
import os
import shlex
import signal
import sys
from pathlib import Path

from . import __version__
from .build import BuildOptions, build_game, output_path
from .discover import FolderSource, discover, is_game_folder
from .gameinfo import find_programs
from .launch_script import DEFAULT_MOUSE_CLICK, PAD_BUTTONS
from .osk import DEFAULT_COMBO
from .flatimage import DEFAULT_DISTRO, DEFAULT_VERSION, PORTAL_ENV, stop_host_processes
from .proton import cached_ge_versions, find_installed_protons, list_ge_releases
from .settings import GameSettings
from .steam import SteamSource, find_steam_game, find_steam_games, steam_source
from .util import BuildError, log

SYSTEM_PYTHON = "/usr/bin/python3"


def _add_build_args(p: argparse.ArgumentParser) -> None:
    # Options that are remembered per game default to None: the game's
    # gog-flatimage.properties fills them in, and explicit flags win.
    p.add_argument("-o", "--output", type=Path, default=Path("dist"), help="where finished images go (default: dist)")
    p.add_argument("--work-dir", type=Path, default=Path("build"), help="scratch space for installs (default: build)")
    p.add_argument("--proton", help="GE-Proton tag (e.g. GE-Proton11-19) or path to a Proton dir (default: latest)")
    p.add_argument("--flatimage-version", default=DEFAULT_VERSION, help=f"FlatImage release (default: {DEFAULT_VERSION})")
    p.add_argument("--distro", default=DEFAULT_DISTRO, help=f"FlatImage base distro (default: {DEFAULT_DISTRO})")
    p.add_argument("--compression-level", type=int, choices=range(10), metavar="0-9",
                   help="DwarFS compression level for the game layer (FlatImage default: 7)")
    p.add_argument("--perms", help="comma-separated FlatImage permissions given to the game")
    p.add_argument("--dlc", action=argparse.BooleanOptionalAction, help="install the DLC in dlc/ (default: yes)")
    p.add_argument("--patches", action=argparse.BooleanOptionalAction,
                   help="install the patches in patch/ (default: yes)")
    p.add_argument("--platform", choices=["windows", "linux"],
                   help="package this build when there is a choice (Windows and Linux installers or game files; "
                        "Steam games: downloaded from Steam if it isn't the installed one)")
    p.add_argument("--launch-script", action=argparse.BooleanOptionalAction,
                   help="also write a plain <Game>.sh launch script next to the image (default: no)")
    p.add_argument("--batocera", action=argparse.BooleanOptionalAction,
                   help="also write a Batocera launch script + .keys in <output>/batocera/ (default: no)")
    p.add_argument("--batocera-keys", metavar="FILE",
                   help="Batocera .keys file to ship with the script instead of the default (Hotkey + Start quits); "
                        "relative to the game folder, \"\" for the default")
    p.add_argument("--batocera-mouse", choices=["left", "right", "off"],
                   help="on Batocera, move a virtual mouse with this stick, for games whose menus need one "
                        "(default: off)")
    p.add_argument("--batocera-mouse-click", choices=PAD_BUTTONS, metavar="BUTTON",
                   help=f"pad button for the virtual mouse's left click: {', '.join(PAD_BUTTONS)} "
                        f"(default: {DEFAULT_MOUSE_CLICK})")
    p.add_argument("--batocera-xbox-name", action=argparse.BooleanOptionalAction,
                   help="in the Batocera script, name Xbox controllers \"Xbox One Controller\" with a fixed button "
                        "layout, for games such as Hollow Knight (default: no, Batocera's own mapping is used)")
    p.add_argument("--sdl-input", action=argparse.BooleanOptionalAction,
                   help="Windows games: have Proton read controllers through SDL, for games that ignore the pad "
                        "(default: yes)")
    p.add_argument("--virtual-keyboard", action=argparse.BooleanOptionalAction,
                   help="add an on-screen keyboard driven by the controller, for games that need typing "
                        "(default: no)")
    p.add_argument("--virtual-keyboard-combo", metavar="BUTTONS",
                   help=f"buttons that show/hide the on-screen keyboard, e.g. l3+r3 or guide+a "
                        f"(default: {DEFAULT_COMBO})")
    p.add_argument("--hex-patch", action="append", metavar="FILE:OFFSET:ORIGINAL:NEW",
                   help="write bytes into the installed game, e.g. FFVII.exe:0x44E80:48:C3 (offset in hex; "
                        "ORIGINAL may be empty, else the build stops if the file holds other bytes). Repeat for "
                        "several; replaces the saved list")
    p.add_argument("--save", action="store_true", help="remember these options in the game's properties file")
    p.add_argument("--keep-work", action="store_true", help="keep the work dir after a successful build")
    p.add_argument("--reinstall", action="store_true", help="rerun the installers even if a previous install exists")
    p.add_argument("--rebuild-runtime", action="store_true", help="rebuild the cached runtime image")
    p.add_argument("--replace", action=argparse.BooleanOptionalAction,
                   help="replace an image that already exists; --no-replace keeps it and only writes the launch "
                        "scripts (default: ask, or replace when not run from a terminal)")


def _merge(a: argparse.Namespace, folder: Path, single: bool) -> GameSettings:
    s = GameSettings.load(folder)
    overrides = {
        "proton": a.proton,
        "compression_level": a.compression_level,
        "perms": [p for p in a.perms.split(",") if p] if a.perms is not None else None,
        "dlc": a.dlc,
        "patches": a.patches,
        "platform": a.platform,
        "launch_script": a.launch_script,
        "batocera": a.batocera,
        "batocera_xbox_name": a.batocera_xbox_name,
        "batocera_keys": a.batocera_keys,
        "batocera_mouse": a.batocera_mouse,
        "batocera_mouse_click": a.batocera_mouse_click,
        "sdl_input": a.sdl_input,
        "virtual_keyboard": a.virtual_keyboard,
        "hex_patches": a.hex_patch,
        "virtual_keyboard_combo": a.virtual_keyboard_combo,
    }
    if single:
        launchers = [e.strip() for e in a.launchers.split(",") if e.strip()] if a.launchers is not None else None
        overrides.update(name=a.name, exe=a.exe, args=a.args, launchers=launchers)
    for key, value in overrides.items():
        if value is not None:
            setattr(s, key, value)
    if a.save:
        log.info("Saved settings to %s", s.save(folder))
    return s


def _options(a: argparse.Namespace, s: GameSettings) -> BuildOptions:
    return BuildOptions(
        output_dir=a.output,
        work_dir=a.work_dir,
        proton=s.proton,
        fim_version=a.flatimage_version,
        distro=a.distro,
        compression_level=s.compression_level,
        perms=s.perms,
        include_dlc=s.dlc,
        exclude_dlc=s.exclude_dlc,
        include_patches=s.patches,
        exclude_patches=s.exclude_patches,
        platform=s.platform,
        launch_script=s.launch_script,
        batocera=s.batocera,
        batocera_xbox_name=s.batocera_xbox_name,
        batocera_keys=Path(s.batocera_keys) if s.batocera_keys else None,
        batocera_mouse=s.batocera_mouse if s.batocera_mouse in ("left", "right") else None,
        batocera_mouse_click=s.batocera_mouse_click or DEFAULT_MOUSE_CLICK,
        sdl_input=s.sdl_input,
        virtual_keyboard=s.virtual_keyboard,
        virtual_keyboard_combo=s.virtual_keyboard_combo or DEFAULT_COMBO,
        exe=s.exe,
        launchers=s.launchers,
        hex_patches=s.hex_patches,
        args=shlex.split(s.args) if s.args is not None else None,
        name=s.name,
        keep_work=a.keep_work,
        reinstall=a.reinstall,
        rebuild_runtime=a.rebuild_runtime,
    )


def _confirm_replace(src, opts: BuildOptions, replace: bool | None) -> BuildOptions:
    out = output_path(src, opts)
    if replace is not None:
        opts.replace = replace
    elif out.exists() and sys.stdin.isatty():
        try:
            answer = input(f"{out} already exists. Replace it? [y/N] ")
        except EOFError:
            answer = ""
        opts.replace = answer.strip().lower() in ("y", "yes")
    return opts


def _resolve(spec: str, installers: Path):
    """A GOG installer folder, or `steam:<appid|name>` for an installed Steam game."""
    if spec.startswith("steam:"):
        game = find_steam_game(spec)
        if game is None:
            raise BuildError(f"no installed Windows Steam game matches {spec!r} (see `gog-flatimage steam`)")
        return steam_source(game, installers)
    return discover(Path(spec))


def _steam_note(game) -> str:
    return "needs Steam?" if game.uses_steam_api else "DRM-free?"


def _print_steam() -> None:
    games = find_steam_games()
    print("Installed Steam games, Windows and native Linux (build with: gog-flatimage build steam:<appid>):")
    for g in games:
        print(f"  {g.appid:>8}  {g.name[:40]:40}  {g.platform:7}  {g.size / 2**30:5.1f} GiB  {g.source:16}  "
              f"{_steam_note(g)}")
    if not games:
        print("  (none found)")
    print("\n\"needs Steam?\": ships Steam's API, so it may refuse to start without the Steam client.")


def _print_source(spec: str, installers: Path) -> None:
    src = _resolve(spec, installers)
    if isinstance(src, SteamSource):
        g = src.game
        print(f"{src.id}  (Steam app {g.appid}, {g.source}, {g.platform} build)\n  {g.name}  build {g.buildid}  "
              f"[{g.install_dir}, {g.size / 2**30:.1f} GiB]")
        if g.uses_steam_api:
            print("  warning: ships Steam's API, so it may refuse to start without the Steam client")
        return
    s = GameSettings.load(src.root)
    if s.platform in src.platforms and s.platform != src.platform:
        src = discover(src.root, src.id, s.platform)
    also = [p for p in src.platforms if p != src.platform]
    if isinstance(src, FolderSource):
        print(f"{src.id}  ({src.root}, installed {src.platform.title()} game files"
              + (f"; also has {', '.join(also)}" if also else "") + f", {src.size / 2**30:.1f} GiB)")
        exes = find_programs(src.root, src.platform)
        chosen = s.launchers or ([s.exe] if s.exe else exes)
        for exe in exes:
            print(f"  {'*' if exe in chosen else ' '} {exe}")
        print("  (* = gets a launcher; change with --launchers or in the UI)")
        if src.uses_steam_api:
            print("  warning: ships Steam's API, so it may refuse to start without the Steam client")
        return
    print(f"{src.id}  ({src.root}, {src.platform} build" + (f"; also has {', '.join(also)}" if also else "") + ")")
    for kind, inst in [("base", src.base), *(("dlc", d) for d in src.dlcs), *(("patch", p) for p in src.patches)]:
        parts = f" + {len(inst.parts)} .bin" if inst.parts else ""
        skipped = (kind == "dlc" and (not s.dlc or inst.exe.name in s.exclude_dlc)
                   or kind == "patch" and (not s.patches or inst.exe.name in s.exclude_patches))
        print(f"  {kind:5}  {inst.name}  v{inst.version or '?'}  build {inst.build or '?'}  "
              f"[{inst.exe.name}{parts}, {inst.size / 2**30:.1f} GiB]{'  (skipped)' if skipped else ''}")
    for spec in s.hex_patches:
        print(f"  hex patch  {spec}")
    if GameSettings.path(src.root).is_file():
        print(f"  settings: {GameSettings.path(src.root).name}")


def _print_protons(show_all: bool) -> None:
    installed = find_installed_protons()
    print("Installed on this machine (use the path with --proton):")
    for p in installed:
        print(f"  {p.name:28} {p.source:26} {p.path}")
    if not installed:
        print("  (none found)")
    downloaded = set(cached_ge_versions())
    releases = list_ge_releases()
    print("\nGE-Proton releases (use the tag with --proton; * = already downloaded):")
    for tag in releases if show_all else releases[:15]:
        print(f"  {'*' if tag in downloaded else ' '} {tag}")
    if not show_all and len(releases) > 15:
        print(f"  ... {len(releases) - 15} older (--all)")


def _run_ui(root: Path) -> int:
    try:
        import gi  # noqa: F401
    except ImportError:
        # pip/Homebrew Pythons rarely ship PyGObject; the distro Python usually does.
        if (os.path.exists(SYSTEM_PYTHON) and not os.environ.get("GOG_FLATIMAGE_REEXEC")
                and os.path.realpath(sys.executable) != os.path.realpath(SYSTEM_PYTHON)):
            pkg_parent = str(Path(__file__).resolve().parent.parent)
            env = dict(os.environ, GOG_FLATIMAGE_REEXEC="1",
                       PYTHONPATH=os.pathsep.join(filter(None, [pkg_parent, os.environ.get("PYTHONPATH")])))
            os.execve(SYSTEM_PYTHON, [SYSTEM_PYTHON, "-m", "gog_flatimage", "ui", str(root)], env)
        raise BuildError("the UI needs PyGObject with GTK 4 (Fedora: python3-gobject gtk4; Arch: python-gobject gtk4)")
    from .ui import run
    return run(root)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gog-flatimage",
                                     description="Install GOG Windows games with Proton into single-file FlatImages.")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    p_build = sub.add_parser("build", help="build one game: installers/<Game>/ or steam:<appid>")
    p_build.add_argument("source", help="GOG installer folder, a folder with an installed Windows game's files, "
                                        "or steam:<appid|name> for an installed Steam game")
    p_build.add_argument("--installers", type=Path, default=Path("installers"),
                         help="installers folder; Steam games keep their settings in <installers>/steam/<appid>/")
    p_build.add_argument("--name", help="output file name without extension (default: folder name)")
    p_build.add_argument("--exe", help="game exe relative to the install dir (default: from goggame-*.info)")
    p_build.add_argument("--launchers",
                         help="comma-separated exes relative to the game folder, one launch script each, for an "
                              "image holding several games; \"\" for just the default (installed game folders: "
                              "every exe in it)")
    p_build.add_argument("--args", help="arguments for the game exe; \"\" for none (default: from goggame-*.info)")
    _add_build_args(p_build)

    p_all = sub.add_parser("build-all", help="build every game folder under a directory")
    p_all.add_argument("root", type=Path, nargs="?", default=Path("installers"))
    p_all.add_argument("--steam", action="store_true", help="also build every installed Windows Steam game")
    _add_build_args(p_all)

    p_info = sub.add_parser("info", help="show which installers would be used")
    p_info.add_argument("source", nargs="+", help="GOG installer folder or steam:<appid|name>")
    p_info.add_argument("--installers", type=Path, default=Path("installers"))

    sub.add_parser("steam", help="list installed Steam games (Windows and native Linux) that can be packaged")

    p_proton = sub.add_parser("proton", help="list installed Proton builds and GE-Proton releases")
    p_proton.add_argument("--all", action="store_true", help="list every GE-Proton release")

    p_ui = sub.add_parser("ui", help="graphical game picker and settings editor")
    p_ui.add_argument("root", type=Path, nargs="?", default=Path("installers"))

    p_bundle = sub.add_parser("bundle", help="package gog-flatimage itself (UI + CLI) as one FlatImage")
    p_bundle.add_argument("-o", "--output", type=Path, default=Path("dist/gog-flatimage.flatimage"),
                          help="where the bundle goes (default: dist/gog-flatimage.flatimage)")
    p_bundle.add_argument("--work-dir", type=Path, default=Path("build"), help="scratch space (default: build)")
    p_bundle.add_argument("--flatimage-version", default=DEFAULT_VERSION,
                          help=f"FlatImage release (default: {DEFAULT_VERSION})")
    p_bundle.add_argument("--distro", default=DEFAULT_DISTRO, help=f"FlatImage base distro (default: {DEFAULT_DISTRO})")

    a = parser.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO, format="%(levelname)s: %(message)s")
    if os.environ.get(PORTAL_ENV):
        # The UI's Stop sends SIGTERM; images we started on the host have to go too.
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))

    try:
        if a.command == "ui":
            return _run_ui(a.root)
        if a.command == "bundle":
            from .bundle import build_bundle
            build_bundle(a.output, a.work_dir, a.flatimage_version, a.distro)
            return 0
        if a.command == "proton":
            _print_protons(a.all)
            return 0
        if a.command == "steam":
            _print_steam()
            return 0
        if a.command == "info":
            for s in a.source:
                _print_source(s, a.installers)
        elif a.command == "build":
            src = _resolve(a.source, a.installers)
            build_game(src, _confirm_replace(src, _options(a, _merge(a, src.root, single=True)), a.replace))
        elif a.command == "build-all":
            sources = [discover(p) for p in sorted(a.root.iterdir()) if is_game_folder(p)]
            if a.steam:
                sources += [steam_source(g, a.root) for g in find_steam_games()]
            if not sources:
                raise BuildError(f"no game folders with installers under {a.root}")
            failed = []
            for src in sources:
                try:
                    opts = _options(a, _merge(a, src.root, single=False))
                    build_game(src, _confirm_replace(src, opts, a.replace))
                except BuildError as e:
                    log.error("%s: %s", src.id, e)
                    failed.append(src.id)
            if failed:
                log.error("Failed: %s", ", ".join(failed))
                return 1
    except BuildError as e:
        log.error("%s", e)
        return 1
    except KeyboardInterrupt:
        return 130
    finally:
        if os.environ.get(PORTAL_ENV):
            stop_host_processes()
    return 0


if __name__ == "__main__":
    sys.exit(main())
