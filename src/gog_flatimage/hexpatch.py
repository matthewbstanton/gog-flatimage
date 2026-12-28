"""Byte patches written into the installed game's files at build time (community fixes such
as FFVII's crash fix, which puts a `ret` at 0x44E80 of FFVII.exe).

A patch is ``file:offset:original:new``:

- file: relative to the game folder; case doesn't matter, as on Windows
- offset: always hex (``0x`` optional), as hex editors show it
- original: the bytes expected there, or empty to skip the check. When given, the build
  stops if the file holds anything else, so a patch for another game version is never written
- new: the bytes to write; both as hex, spaces allowed (``90 90 90``)
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .util import BuildError, resolve_case_insensitive


@dataclass(frozen=True)
class HexPatch:
    file: str
    offset: int
    original: bytes | None
    new: bytes

    def __str__(self) -> str:
        original = self.original.hex(" ").upper() if self.original else ""
        return f"{self.file}:{self.offset:#x}:{original}:{self.new.hex(' ').upper()}"


def _hex_bytes(text: str, what: str) -> bytes:
    digits = "".join(t.removeprefix("0x").removeprefix("0X") for t in text.split())
    try:
        return bytes.fromhex(digits)
    except ValueError:
        raise ValueError(f"{what} must be hex bytes such as C3 or 90 90, not {text!r}") from None


def parse_patch(spec: str) -> HexPatch:
    parts = spec.rsplit(":", 3)
    if len(parts) != 4:
        raise ValueError(f"{spec!r}: expected file:offset:original:new")
    file, offset, original, new = (p.strip() for p in parts)
    if not file:
        raise ValueError(f"{spec!r}: no file")
    try:
        start = int(offset.lower().removeprefix("0x"), 16)
    except ValueError:
        raise ValueError(f"offset must be hex such as 0x44E80, not {offset!r}") from None
    new_bytes = _hex_bytes(new, "new value")
    if not new_bytes:
        raise ValueError(f"{spec!r}: no new value")
    original_bytes = _hex_bytes(original, "original value") or None
    if original_bytes and len(original_bytes) != len(new_bytes):
        raise ValueError(f"{spec!r}: original and new value must be the same length")
    return HexPatch(file, start, original_bytes, new_bytes)


def parse_patches(specs: list[str]) -> list[HexPatch]:
    try:
        return [parse_patch(s) for s in specs]
    except ValueError as e:
        raise BuildError(f"hex patch: {e}") from None


def apply_patch(game_dir: Path, patch: HexPatch) -> bool:
    """Write the patch; False if the file already holds the new bytes (a reused install)."""
    path = resolve_case_insensitive(game_dir, patch.file)
    if path is None or not path.is_file() or not path.resolve().is_relative_to(game_dir.resolve()):
        raise BuildError(f"hex patch {patch}: {patch.file} is not in the installed game")
    with open(path, "r+b") as f:
        f.seek(patch.offset)
        found = f.read(len(patch.new))
        if len(found) < len(patch.new):
            raise BuildError(f"hex patch {patch}: offset is past the end of {path.name} "
                             f"({path.stat().st_size:#x} bytes)")
        if found == patch.new:
            return False
        if patch.original is not None and found != patch.original:
            raise BuildError(f"hex patch {patch}: expected {patch.original.hex(' ').upper()} at {patch.offset:#x} "
                             f"but {path.name} has {found.hex(' ').upper()}; is it the game version the patch is for?")
        f.seek(patch.offset)
        f.write(patch.new)
    return True
