"""Optional launch scripts written next to a built image.

- Plain launch script: <Game>.sh beside the image that starts it from anywhere.
- Batocera launch script: dist/batocera/<Game>.sh plus <Game>.sh.keys (Batocera's pad
  mapping), meant to be copied with the image into /userdata/roms/ports/.
"""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path

from .util import log

PLAIN = """#!/bin/sh
# Launch script for {name}, made by gog-flatimage. Keep it next to {image}.
cd "$(dirname "$(readlink -f "$0")")" || exit 1
{ensure_exec}exec ./{image_q} "$@"
"""

BATOCERA = """#!/bin/bash
# Batocera launch script for {name}, made by gog-flatimage.
# Copy this file, {keys} and {image} to /userdata/roms/ports/,
# then Main menu > Game settings > Update gamelists. The game appears under Ports.
cd "$(dirname "$(readlink -f "$0")")" || exit 1
# Next to the image in roms/ports, or in dist/batocera/ with the image one level up.
[ -e ./{image_q} ] || cd ..
export DISPLAY="${{DISPLAY:-:0.0}}"
{ensure_exec}exec ./{image_q} "$@"
"""

# Copying through a network share or a FAT/exFAT drive drops the executable bit.
ENSURE_EXEC = """[ -x ./{image_q} ] || chmod +x ./{image_q} 2>/dev/null
if [ ! -x ./{image_q} ]; then
    echo "{image} is not executable and chmod +x failed: move it to a Linux filesystem (ext4, btrfs)" >&2
    exit 1
fi
"""

# Batocera pad mapping: Hotkey + Start quits, the same as for emulated games.
KEYS = {
    "actions_player1": [
        {"trigger": ["hotkey", "start"], "type": "exec", "target": "batocera-es-swissknife --emukill"},
    ],
}


def script_name(display_name: str) -> str:
    """Readable file name (Batocera's Ports list shows it without .sh)."""
    name = re.sub(r"[/\\:*?\"<>|]+", " ", display_name)
    return (re.sub(r"\s+", " ", name).strip() or "game") + ".sh"


def _write(path: Path, template: str, image: Path, display_name: str, **extra: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = dict(name=display_name, image=image.name, image_q=shlex.quote(image.name), **extra)
    path.write_text(template.format(ensure_exec=ENSURE_EXEC.format(**fields), **fields))
    path.chmod(0o755)
    return path


def write_launch_script(image: Path, display_name: str) -> Path:
    script = _write(image.parent / script_name(display_name), PLAIN, image, display_name)
    log.info("Launch script: %s", script)
    return script


def write_batocera_script(image: Path, display_name: str) -> Path:
    script = image.parent / "batocera" / script_name(display_name)
    keys = script.with_name(script.name + ".keys")
    _write(script, BATOCERA, image, display_name, keys=keys.name)
    keys.write_text(json.dumps(KEYS, indent=2) + "\n")
    log.info("Batocera launch script: %s (+ %s)", script, keys.name)
    return script
