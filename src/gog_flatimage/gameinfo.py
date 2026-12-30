"""Work out how to launch an installed game: goggame-<id>.info, else a best guess."""

from __future__ import annotations

import json
import os
import shlex
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from .util import BuildError, log, resolve_case_insensitive

# Executables that are never the game itself.
NOT_GAME = ("unins", "setup", "redist", "vcredist", "vc_redist", "dxsetup", "dxwebsetup", "dotnet", "crashreport",
            "crashpad", "crashhandler", "unitycrashhandler", "ue4prereq", "ueprereq", "oalinst", "physx", "easyanticheat")


@dataclass
class GameInfo:
    game_id: str | None
    name: str
    exe: str  # relative to the game dir, POSIX separators, real on-disk case
    args: list[str] = field(default_factory=list)
    workdir: str | None = None


def _rel(game_dir: Path, win_path: str) -> str | None:
    found = resolve_case_insensitive(game_dir, win_path)
    return str(PurePosixPath(found.relative_to(game_dir))) if found else None


def _load_infos(game_dir: Path) -> list[dict]:
    infos = []
    for p in sorted(game_dir.glob("goggame-*.info")):
        try:
            infos.append(json.loads(p.read_text(encoding="utf-8-sig")))
        except (OSError, json.JSONDecodeError) as e:
            log.warning("Ignoring unreadable %s: %s", p.name, e)
    return infos


def read_game_info(game_dir: Path, fallback_name: str) -> GameInfo:
    infos = _load_infos(game_dir)
    # The base game's info has rootGameId == gameId; DLC infos point at it.
    infos.sort(key=lambda i: i.get("rootGameId", i.get("gameId")) != i.get("gameId"))
    for info in infos:
        tasks = [t for t in info.get("playTasks", []) if t.get("type") == "FileTask" and t.get("path")]
        task = next((t for t in tasks if t.get("isPrimary")), None) or next(
            (t for t in tasks if t.get("category") == "game"), None)
        if not task:
            continue
        exe = _rel(game_dir, task["path"])
        if not exe:
            log.warning("%s lists %s but it is not installed", info.get("gameId"), task["path"])
            continue
        workdir = _rel(game_dir, task["workingDir"]) if task.get("workingDir") else None
        return GameInfo(
            game_id=str(info.get("gameId")) if info.get("gameId") else None,
            name=info.get("name") or fallback_name,
            exe=exe,
            args=shlex.split(task.get("arguments") or ""),
            workdir=workdir,
        )

    # No usable metadata (e.g. a Steam game): guess.
    exe = guess_exe(game_dir)
    if exe is None:
        raise BuildError(f"no goggame-*.info and no game executable under {game_dir}; use --exe")
    log.warning("No launch metadata, guessing %s (override with --exe or in the UI)", exe)
    return GameInfo(None, fallback_name, exe)


def find_exes(game_dir: Path) -> list[str]:
    """Every .exe under game_dir, sorted, relative with POSIX separators."""
    return sorted(str(PurePosixPath(p.relative_to(game_dir))) for p in game_dir.rglob("*")
                  if p.suffix.lower() == ".exe" and p.is_file())


def find_linux_programs(game_dir: Path) -> list[str]:
    """Every ELF program (executable, not a .so) and executable .sh script under game_dir, sorted,
    relative with POSIX separators."""
    from .steam import is_linux_program

    return sorted(str(PurePosixPath(p.relative_to(game_dir))) for p in game_dir.rglob("*") if is_linux_program(p))


def find_programs(game_dir: Path, platform: str) -> list[str]:
    return find_linux_programs(game_dir) if platform == "linux" else find_exes(game_dir)


def guess_exe(game_dir: Path) -> str | None:
    """Pick the game's exe: Unity's Name.exe + Name_Data, Unreal's *-Shipping.exe, else shallowest/largest."""
    exes = [p for p in game_dir.rglob("*") if p.suffix.lower() == ".exe" and p.is_file()
            and not p.name.lower().startswith(NOT_GAME) and not any(part.lower() in ("__redist", "_commonredist", "redist")
                                                                   for part in p.parts)]
    if not exes:
        return None
    unity = [e for e in exes if (e.parent / f"{e.stem}_Data").is_dir()]
    unreal = [e for e in exes if e.stem.lower().endswith("-shipping")]
    pool = unity or unreal or exes
    best = min(pool, key=lambda p: (len(p.relative_to(game_dir).parts), -p.stat().st_size))
    return str(PurePosixPath(best.relative_to(game_dir)))


def launcher_names(exes: list[str]) -> list[str]:
    """Readable, distinct names for several launch targets: the exe name, plus its folder where two clash."""
    stems = [PurePosixPath(e).stem for e in exes]
    return [f"{PurePosixPath(e).parent.name} {s}".strip() if stems.count(s) > 1 else s for e, s in zip(exes, stems)]


# Helpers shipped next to Linux games that are never the game itself.
NOT_GAME_LINUX = ("unitycrashhandler", "crashpad_handler", "chrome-sandbox", "chrome_crashpad", "xdg-", "steam")


def guess_linux_exe(game_dir: Path) -> str | None:
    """Pick a native Linux game's program: Unity's Name.x86_64 + Name_Data, then *.x86_64/*.x86, any ELF, *.sh."""
    from .steam import is_elf_program

    base = len(game_dir.parts)
    cands = [p for p in game_dir.rglob("*") if len(p.parts) - base <= 3 and p.is_file()
             and not p.name.lower().startswith(NOT_GAME_LINUX)]
    elf = [p for p in cands if is_elf_program(p)]
    scripts = [p for p in cands if p.suffix == ".sh" and os.access(p, os.X_OK)]
    unity = [p for p in elf if (p.parent / f"{p.stem}_Data").is_dir()]
    arch = [p for p in elf if p.suffix in (".x86_64", ".x86", ".bin")]
    pool = unity or arch or elf or scripts
    if not pool:
        return None
    best = min(pool, key=lambda p: (len(p.relative_to(game_dir).parts), -p.stat().st_size))
    return str(PurePosixPath(best.relative_to(game_dir)))
