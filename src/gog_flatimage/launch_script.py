"""Optional launch scripts written next to a built image.

- Plain launch script: <Game>.sh beside the image that starts it from anywhere.
- Batocera launch script: dist/batocera/<Game>.sh plus <Game>.sh.keys (Batocera's pad
  mapping), meant to be copied with the image into /userdata/roms/ports/.

An image holding several games (a collection) gets one script of each kind per game,
each starting the image with --game <name>.
"""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path

from .util import BuildError, log

PLAIN = """#!/bin/sh
# Launch script for {name}, made by gog-flatimage. Keep it next to {image}.
cd "$(dirname "$(readlink -f "$0")")" || exit 1
{hotplug}{ensure_exec}exec ./{image_q}{game_args} "$@"
"""

BATOCERA = """#!/bin/bash
# Batocera launch script for {name}, made by gog-flatimage.
# Copy this file, {keys} and {image} to /userdata/roms/ports/,
# then Main menu > Game settings > Update gamelists. The game appears under Ports.
cd "$(dirname "$(readlink -f "$0")")" || exit 1
# Next to the image in roms/ports, or in dist/batocera/ with the image one level up.
[ -e ./{image_q} ] || cd ..
export DISPLAY="${{DISPLAY:-:0.0}}"
{hotplug}{sdl_config}{ensure_exec}exec ./{image_q}{game_args} "$@"
"""

# Batocera's xone driver names Xbox pads "Microsoft Xbox Controller". Hollow Knight (and other
# Team Cherry games) only recognise pads whose name contains "xbox one", "xbox series" or
# "switch", and fall back to a jumbled default layout otherwise. Unity takes the name from the
# SDL mapping, so give every Microsoft pad Batocera knows the standard Xbox layout under a
# name the games match. (Tested on Batocera with a wired Xbox Series pad.) The full layout
# is needed: SDL has no way to rename a pad without mapping it.
SDL_CONFIG = r"""# Name Xbox pads "Xbox One Controller" so Unity games pick the right layout.
ES_INPUT=/userdata/system/configs/emulationstation/es_input.cfg
XBOX='a:b0,b:b1,x:b2,y:b3,back:b6,guide:b8,start:b7,leftshoulder:b4,rightshoulder:b5,leftstick:b9,rightstick:b10,lefttrigger:a2,righttrigger:a5,leftx:a0,lefty:a1,rightx:a3,righty:a4,dpup:h0.1,dpdown:h0.4,dpleft:h0.8,dpright:h0.2,'
if [ -r "$ES_INPUT" ]; then
    MAPS="$(grep -o 'deviceGUID="[0-9a-f]\{8\}5e04[0-9a-f]\{20\}"' "$ES_INPUT" | cut -d'"' -f2 | sort -u | sed "s/\$/,Xbox One Controller,$XBOX/")"
    # After any mappings Batocera already set: for the same pad, the last one wins.
    [ -n "$MAPS" ] && export SDL_GAMECONTROLLERCONFIG="${SDL_GAMECONTROLLERCONFIG:+$SDL_GAMECONTROLLERCONFIG
}$MAPS"
fi
"""

# Inside the container udev's hotplug events never arrive (libudev drops them: the host's root
# is "nobody" in FlatImage's user namespace), so a pad that disconnects, even for a moment,
# never comes back. Without udev, SDL (which reads the pads: PROTON_PREFER_SDL) watches
# /dev/input itself. Set SDL_JOYSTICK_DISABLE_UDEV=0 before running the script to undo it.
HOTPLUG = """# Notice controllers reconnecting (udev's hotplug events don't reach the container).
export SDL_JOYSTICK_DISABLE_UDEV="${SDL_JOYSTICK_DISABLE_UDEV:-1}"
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

# Virtual mouse for games whose menus need one: Batocera's evmapy moves the pointer with a
# stick and turns a pad button into the left mouse button. The game gets ordinary mouse input.
MOUSE_STICKS = {"left": "joystick1", "right": "joystick2"}
# Batocera's names for the pad buttons (pageup/pagedown are LB/RB, l2/r2 the triggers).
PAD_BUTTONS = ("a", "b", "x", "y", "pageup", "pagedown", "l2", "r2", "l3", "r3", "select", "start")
DEFAULT_MOUSE_CLICK = "r3"


def script_name(display_name: str) -> str:
    """Readable file name (Batocera's Ports list shows it without .sh)."""
    name = re.sub(r"[/\\:*?\"<>|]+", " ", display_name)
    return (re.sub(r"\s+", " ", name).strip() or "game") + ".sh"


def _write(path: Path, template: str, image: Path, display_name: str, game: str | None, **extra: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = dict(name=display_name, image=image.name, image_q=shlex.quote(image.name),
                  game_args=f" --game {shlex.quote(game)}" if game else "", hotplug=HOTPLUG, **extra)
    path.write_text(template.format(ensure_exec=ENSURE_EXEC.format(**fields), **fields))
    path.chmod(0o755)
    return path


def write_launch_script(image: Path, display_name: str, game: str | None = None) -> Path:
    script = _write(image.parent / script_name(display_name), PLAIN, image, display_name, game)
    log.info("Launch script: %s", script)
    return script


def read_keys(path: Path) -> str:
    """A .keys file the user supplies, checked to be JSON (Batocera ignores a broken one silently)."""
    try:
        text = path.read_text(encoding="utf-8")
        json.loads(text)
    except OSError as e:
        raise BuildError(f"cannot read the Batocera .keys file {path}: {e.strerror}") from None
    except ValueError as e:
        raise BuildError(f"the Batocera .keys file {path} is not valid JSON: {e}") from None
    return text if text.endswith("\n") else text + "\n"


def check_mouse(stick: str | None, click: str) -> None:
    if stick is not None and stick not in MOUSE_STICKS:
        raise BuildError(f"the Batocera mouse stick must be {' or '.join(MOUSE_STICKS)}, not {stick!r}")
    if click not in PAD_BUTTONS:
        raise BuildError(f"the Batocera mouse click must be one of {', '.join(PAD_BUTTONS)}, not {click!r}")


def keys_text(keys_file: Path | None = None, mouse: str | None = None, mouse_click: str = DEFAULT_MOUSE_CLICK) -> str:
    """The .keys file: the user's (kept as written) or the default, plus the virtual mouse if asked for."""
    if keys_file and not mouse:
        return read_keys(keys_file)
    keys = json.loads(read_keys(keys_file)) if keys_file else json.loads(json.dumps(KEYS))
    if mouse:
        check_mouse(mouse, mouse_click)
        if not isinstance(keys, dict) or not isinstance(keys.setdefault("actions_player1", []), list):
            raise BuildError(f"{keys_file} has no actions_player1 list to add the virtual mouse to")
        keys["actions_player1"] += [
            {"trigger": MOUSE_STICKS[mouse], "type": "mouse", "description": "Move the mouse pointer"},
            {"trigger": mouse_click, "type": "key", "target": "BTN_LEFT", "description": "Left mouse button"},
        ]
    return json.dumps(keys, indent=2) + "\n"


def write_batocera_script(image: Path, display_name: str, xbox_name: bool = False, game: str | None = None,
                          keys_file: Path | None = None, mouse: str | None = None,
                          mouse_click: str = DEFAULT_MOUSE_CLICK) -> Path:
    script = image.parent / "batocera" / script_name(display_name)
    keys = script.with_name(script.name + ".keys")
    text = keys_text(keys_file, mouse, mouse_click)  # a bad file or setting stops before anything is written
    _write(script, BATOCERA, image, display_name, game, keys=keys.name, sdl_config=SDL_CONFIG if xbox_name else "")
    keys.write_text(text)
    log.info("Batocera launch script: %s (+ %s)", script, keys.name)
    return script
