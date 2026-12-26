#!/bin/sh
# Launch the gog-flatimage UI. Works from any directory, or by double-clicking.
# Optional argument: a different installers folder (default: installers/ next to this script).
cd "$(dirname "$(readlink -f "$0")")" || exit 1

# The UI needs PyGObject + GTK 4, which the distro Python usually has.
if [ -x /usr/bin/python3 ]; then
    PYTHON=/usr/bin/python3
else
    PYTHON=python3
fi

PYTHONPATH="$PWD/src${PYTHONPATH:+:$PYTHONPATH}" exec "$PYTHON" -m gog_flatimage ui "${1:-installers}"
