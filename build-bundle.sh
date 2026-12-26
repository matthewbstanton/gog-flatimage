#!/bin/sh
# Build dist/gog-flatimage.flatimage: the whole suite (UI + CLI) as one runnable file.
# Extra arguments go to `gog-flatimage bundle` (e.g. -o ~/Games/gog-flatimage.flatimage).
cd "$(dirname "$(readlink -f "$0")")" || exit 1
PYTHONPATH="$PWD/src${PYTHONPATH:+:$PYTHONPATH}" exec python3 -m gog_flatimage bundle "$@"
