# AGENTS.md

Guidance for AI coding agents (and people) working on gog-flatimage. User-facing
docs are in [README.md](README.md).

## What this is

A Python tool that turns GOG installers (Windows `.exe` and Linux `.sh`),
installed Steam games and folders of installed Windows or Linux game files into single-file [FlatImage](https://github.com/flatimage/flatimage)
containers. Windows games run under a GE-Proton bundled in the image, and Linux
games run natively in the image's Arch userland. It has a CLI and a GTK 4 UI.

## Ground rules

- **Python 3.10+, standard library only.** No runtime dependencies. The UI uses PyGObject, which comes from the distro, not pip.
- **No DRM circumvention.** Don't add Steam emulators, Goldberg-style replacements, `steam_api` patching or anything else that bypasses ownership checks. Games that need the Steam client are flagged ("may need the Steam client"), not worked around.
- **No desktop/menu entries.** The user removed them deliberately. Don't re-add FlatImage desktop integration.
- **Don't rebuild or launch images unless asked.** Builds take minutes and gigabytes, and launching a game takes over the user's screen. Verify with `py_compile`, unit-level calls and scripted UI checks instead. If you must exercise a real image, use a throwaway copy (`cp --reflink=auto` into `build/<something>/`) rather than the user's `dist/` images and their `.data` save folders.
- **Never `rm -rf` a path held in a shell variable.** Use literal paths.

## Running things

```sh
PYTHONPATH=src python3 -m gog_flatimage info installers/HollowKnight   # quick sanity check, no build
PYTHONPATH=src python3 -m gog_flatimage steam                         # Steam detection
PYTHONPATH=src python3 -m gog_flatimage proton                        # Proton detection
/usr/bin/python3 -m py_compile src/gog_flatimage/*.py                 # syntax check (system Python has GTK)
./gog-flatimage-ui.sh                                                 # the UI
./build-bundle.sh                                                     # the tool as dist/gog-flatimage.flatimage (~2 min)
```

- **UI needs GTK:** the default `python3` on the dev machine is Homebrew's, which has no GTK, so the UI only imports under `/usr/bin/python3`. `cli._run_ui` re-execs there automatically.
- **Scripted UI checks:** build `ui.Window` inside a `Gtk.Application`, drive widgets (`set_selected`, `emit("clicked")`), then quit from a `GLib.timeout_add`. Screenshots work with `spectacle -b -n -a -o file.png` (KDE).
- **No test suite exists.**

## Layout

```
src/gog_flatimage/
  cli.py           argparse front end; merges per-game settings with flags; `ui` re-exec
  ui.py            GTK 4 window: game list, options form, build queue (subprocesses), QR sign-in window
  settings.py      GameSettings <-> gog-flatimage.properties (key = value)
  discover.py      GOG folder -> GameSource (Windows .exe/.bin or Linux .sh, DLC in dlc/, patches in patch/),
                   or FolderSource (installed Windows or Linux game files, maybe several games)
  gog_linux.py     GOG Linux .sh: read gameinfo, unpack data/noarch/game/ from the appended zip
  linux_archive.py Linux game tarballs (Factorio's .tar.xz): unpacked like a GOG .sh, single top folder stripped
  steam.py         Steam libraries/manifests -> SteamGame/SteamSource (platform, Steam API flag)
  steam_depot.py   DepotDownloader for the platform Steam didn't install (QR login, cached)
  build.py         build pipeline: install -> package -> commit; per-game lock; launch scripts
  runtime.py       cached runtime image = FlatImage Arch base + PACKAGES + GE-Proton layer
  flatimage.py     thin wrapper over `fim-*` commands; base image download/verify
  proton.py        GE-Proton releases/downloads, installed-Proton detection, umu-id lookup
  gameinfo.py      goggame-*.info parsing; exe guessing (Windows and Linux)
  launch_script.py optional <Game>.sh and Batocera <Game>.sh + .sh.keys
  hexpatch.py      per-game byte patches (file:offset:original:new) written into the installed game
  osk.py           optional on-screen keyboard (gamepad-osk release binary, pinned and digest-verified)
  bundle.py        `bundle` command / build-bundle.sh: the tool itself as dist/gog-flatimage.flatimage
  data/gog-launch  launcher that runs *inside* the image (boot command)
  data/gog-flatimage-boot  boot command of the bundle (UI with no args, else the CLI)
```

## Build pipeline

`build.build_game(src, opts)` takes a per-game `fcntl` lock (`build/.<id>.lock`) and then runs these steps:

1. **Runtime:** `ensure_proton` and `ensure_runtime`. The runtime is cached by FlatImage version, Proton version and a hash of `runtime.PACKAGES`, so changing `PACKAGES` rebuilds it automatically.
2. **Work image:** copy the runtime to `build/<id>/<id>.flatimage`. A `.installed` marker holding `<kind>-<platform>` allows reuse after a failed packaging step.
3. **Install,** by source:
   - **GOG Windows:** `install()` runs the Inno installers via `gog-launch --proton setup.exe /VERYSILENT /DIR=C:\Games\<id>`: the base game, then every patch in `patch/` (file name order), then DLC.
   - **GOG Linux:** `install_gog_linux()` extracts into `/opt/gog/linux/<id>` (GOG `.sh` via `gog_linux`, tarballs via `linux_archive`, which is a `GameSource` with an unnamed `Installer`).
   - **Steam:** `install_steam()` copies the folder (after `download_depot` if the other platform was chosen).
   - **Installed files:** `install_folder()` copies the folder into a fresh prefix, or into `/opt/gog/linux/<id>` for a Linux folder (`discover.installed_platforms`: no installers and a Linux program at the top level, i.e. an ELF program or an executable `.sh`, `steam.is_linux_program`). A folder with both an `.exe` and a top-level ELF program (a Linux port that ships Windows data, such as PegglePort) offers both; Windows is the default and the `platform` setting picks.
4. **Package:** `package()` writes the `hex_patches` (`hexpatch.apply_patch`; already-patched bytes are skipped, other unexpected bytes stop the build), works out the launch targets, writes `/opt/gog/game.json` and the env, cleans temp files and runs `fim-layer commit binary`.
5. **Output:** move to `dist/`, and optionally write launch scripts.

**Several launch targets:** the `launchers` setting (exes relative to the game dir; for a `FolderSource` it defaults to every exe in the folder, or every ELF program and executable `.sh` for a Linux one, `gameinfo.find_programs`) gives `game.json` a `launchers` list. Its top-level `exe`/`args`/`workdir` mirror the first entry, so older readers still work. `gog-launch --game NAME|N` picks an entry, and each launcher gets its own scripts passing `--game`. With one launcher nothing changes: no `--game`, and the script is named after the game.

Files are placed in the image by writing directly into the overlay's upper dir on the host (`FlatImage.upper`, i.e. `.<image>.data/root/`) while no container is running. `build._write_host` does this.

## Gotchas (all learned the hard way)

**FlatImage v2.0.1** (v3 is a Rust alpha with a different CLI; stay on v2 unless asked):
- **`fim-bind del <n>` returns 0 even when there's nothing to delete.** Use `fim-bind list` (JSON on stdout) and delete indices from highest to lowest (`FlatImage.clear_binds`).
- **`fim-bind` word-expands src and dst** (that's how `$HOME` works), so an unescaped space makes the bind silently vanish inside the container. `FlatImage.bind` backslash-escapes paths unless `expand=True`.
- **Directories that exist only in a lower layer aren't copied up** by `mkdir -p` inside the container. When writing into `upper` from the host, create parents yourself (`_write_host`).
- **The `media` and `home` permissions mount the host's `/mnt`, `/media`, `/run/media` and `$HOME` over the container's.** So the installer bind lives at `/opt/gog-installers`, never under `/mnt`. Permissions default to *all*, so this matters.
- **Inside the container every file appears owned by the running user,** so prefixes are portable across UIDs.
- **The release `.sha256sum` files are stale.** Verify downloads against the GitHub API asset `digest` instead.
- **Desktop integration** (unused now) embedded the name in MIME/icon IDs, which broke on spaces and colons.

**GE-Proton:**
- **The proton script uses the unresolved `sys.argv[0]`,** and `default_pfx` ships prebuilt, so it runs fine from the read-only image.
- **`UMU_ID` puts it in no-Steam mode** (lsteamclient disabled) and selects protonfixes. A numeric `UMU_ID` plus `STORE=steam` selects Steam fixes, and `umu-...` plus `STORE=gog` selects GOG ones.
- **In-game video uses FFmpeg (winedmo),** which hard-links `libva` and `libvdpau`. If those are missing, every video fails with `0xd000007a` and Unity games go black. Arch has no `lib32-libvdpau`, so 32-bit games get no video.
- **After changing `runtime.PACKAGES`,** scan Proton's `.so` files with `ldd` inside the runtime for `not found`.
- **Without `SteamGameId`, `PROTON_LOG` doesn't create a file;** output goes to the terminal.
- **Controllers need `libSDL2` (`sdl2-compat`) in the runtime.** winebus's udev backend defers gamepads to its SDL backend, which `dlopen`s the host-side `libSDL2-2.0.so.0` (Steam's runtime normally supplies it). Without it every pad is silently dropped. Check with `WINEDEBUG=+hid ./Game.flatimage --proton cmd /c "ping -n 6 127.0.0.1"`: look for `exposing mapped ... as Xbox 360`.

- **Controller hotplug:** libudev drops udev's netlink events inside the container (their sender, the host's root, is `nobody` in the user namespace), so a pad that disconnects never comes back. winebus only bypasses udevd when it sees `/run/pressure-vessel` or `/.flatpak-info`, which FlatImage doesn't create. Both launch scripts export `SDL_JOYSTICK_DISABLE_UDEV=1` (SDL reads the pads under `PROTON_PREFER_SDL`, and then watches `/dev/input` with inotify). It's in the scripts, not the image, so existing images get it with **Keep**. Untested on real hardware. If it isn't enough, winebus's own switch is `DisableUdevd` (REG_DWORD 1) under `HKLM\System\CurrentControlSet\Services\winebus`.

**Steam:**
- **Library discovery:** `libraryfolders.vdf` in each Steam root lists the libraries; `appmanifest_*.acf` with StateFlags bit 4 means installed.
- **Undocumented formats:** Steam's appinfo cache is a sharded binary format, so launch targets are guessed instead (`gameinfo.guess_exe` / `guess_linux_exe`).
- **DepotDownloader 3.4.0** bundles .NET 9, which needs OpenSSL 3. Fedora 45 only has OpenSSL 4, so it runs inside a copy of the runtime (`~/.cache/gog-flatimage/tools/tools.flatimage`, perms `network,home`). Its stdin is `/dev/null`; the UI watches stdout for the QR code and the `Success! ... -username X` line.

**Batocera:** its xone driver names Xbox Series pads "Microsoft Xbox Controller" (SDL GUID bus `0006`, virtual). Team Cherry's Unity games only match names containing "xbox one", "xbox series" or "switch" and otherwise use a jumbled default layout (their Player.log says "Unable to match controller of name"). Unity takes the name from the SDL mapping, so the Batocera script exports `SDL_GAMECONTROLLERCONFIG` with the standard Xbox layout named "Xbox One Controller" for every Microsoft (`5e04`) GUID in `/userdata/system/configs/emulationstation/es_input.cfg`. Verified on a wired pad. Host env passes into the container. It's off by default (`batocera_xbox_name`): the fixed layout assumes the xone driver's button numbers, and in PegglePort (its own SDL3) Start quit the game with it on. Off, the script leaves `SDL_GAMECONTROLLERCONFIG` alone, so Batocera's mapping or SDL's own applies to any pad. (Start still quit PegglePort with it off.) A game can ship its own `.keys` instead of the default Hotkey + Start one: `batocera_keys`, resolved against `src.root` and JSON-checked in `build_game` before anything slow. `batocera_mouse` (`left`/`right`) appends evmapy's mouse actions to whichever `.keys` is used: `{"trigger": "joystick2", "type": "mouse"}` and the click button as `"type": "key", "target": "BTN_LEFT"` (`launch_script.keys_text`). Not yet tried on Batocera.

**GOG Linux installers:** makeself plus MojoSetup with a zip appended. Python's `zipfile` reads them directly. Keep modes from `external_attr >> 16`, recreate symlinks, and reject paths that escape the target.

**The bundle (gog-flatimage.flatimage):**
- **A FlatImage started inside another FlatImage hangs:** `fim_boot` spins at 100% CPU right after spawning `dwarfs` for its first layer. (It worked exactly once in testing; fusermount3 and clearing `FIM_*` weren't enough.) So the bundle never nests: every image is started through `flatimage.image_cmd`, which inside the bundle goes through FlatImage's `fim_portal` and runs on the host. Any new code that runs a `.flatimage` must use `image_cmd`.
- **`fim_portal` forwards the caller's environment,** including the bundle's `FIM_*` state, which makes the image take the bundle's data dir for its own ("Another instance is running on ..."). The boot script lists those variables in `GOG_FLATIMAGE_FIM_VARS`, and the host side unsets exactly them, so `FIM_COMPRESSION_LEVEL` still gets through. The portal also doesn't keep the working directory (`image_cmd` passes it) and can't run a bare image path ("program not found"), hence the `sh -c` wrapper.
- **Killing `fim_portal` doesn't kill the host process.** Host-side commands run under `setsid` and list their process group in `/tmp/gog-flatimage-<pid>.groups` (the bundle shares the host's `/tmp`) while they run. The CLI kills what's listed on SIGTERM (the UI's Stop), Ctrl-C or exit (`stop_host_processes`).
- **Only `$HOME` is mounted, at `/home/<user>`.** Fedora Atomic paths (`/var/home/<user>`, from `cwd`, `libraryfolders.vdf` and so on) would be missing, so the bundle binds `$HOME` to `/var/home/$USER` (fim-bind expands variables).
- **FlatImage ignores `TMPDIR`:** `/tmp/fim` is hardcoded.

**On-screen keyboard (gamepad-osk):** the release binary links SDL3 and SDL3_ttf dynamically (`sdl3`, `sdl3_ttf` in `runtime.PACKAGES`; check with `readelf -d`, never `ldd` on downloads), and its key labels need a font (`ttf-dejavu`). `build._add_osk` writes the binary to `/usr/local/bin/gamepad-osk` and `/opt/gog/gamepad-osk.conf` (just `toggle_combo`); `gog-launch` starts `--daemon --config` when that file exists. It types through `/dev/uinput` (root on Batocera; a uaccess ACL or the `input` group on desktops) and `EVIOCGRAB`s the pad while shown, which only stops the game seeing presses when Proton reads the pad through SDL/evdev (`sdl_input`), not hidraw. Not yet tried in a real image.

**Shell:** `pkill -f pattern` matches its own shell command line. Use a self-excluding pattern such as `pkill -f '[/]opt/gog/linux/Game/'`.

## Conventions

- **Code style:** match the existing code: small modules, type hints, `from __future__ import annotations`, module docstrings that explain *why*, and few comments.
- **Errors:** raise `util.BuildError` for user-facing failures; the CLI prints it without a traceback.
- **Logging:** log through `util.log` (`logging`). Build subprocess output streams to the UI log pane, with FlatImage's `I::` lines filtered out.
- **New per-game options:** add the field to `settings.GameSettings`, `build.BuildOptions`, `cli._add_build_args` / `_merge` / `_options` and `ui.OptionsPanel` (`show_game` and `current`). Retired settings keys go in `settings._RETIRED` so old files load quietly.
- **Docs:** keep README.md user-facing; implementation notes belong here.
