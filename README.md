# gog-flatimage

**It turns your install files into runnable games.**

Point it at the GOG installers you already own, click **Build**, and get back
one file per game. Double-click that file and the game starts. You don't need
Wine, Proton, Lutris or launchers, and nothing gets installed on the machine
that plays it. Copy the file to a USB stick, another PC, a Steam Deck or a
Batocera box, and it still runs.

![The builder with Hollow Knight selected: a list of games on the left, the game's options on the right, and Build buttons at the bottom](docs/screenshots/main.png)

- **One file per game.** Everything the game needs is inside it: its own Linux userland, the game and, for Windows games, [GE-Proton](https://github.com/GloriousEggroll/proton-ge-custom) with a Wine prefix that's already set up. It's a [FlatImage](https://github.com/flatimage/flatimage), so you run it like any program.
- **Windows and Linux games.** GOG `setup_*.exe` installers run silently under Proton at build time. GOG Linux `.sh` installers are unpacked and run natively. Installed Steam games that are DRM-free work too, and so does a folder of already-installed Windows or Linux game files.
- **DLC included.** Put the DLC installers in a `dlc` folder and they're installed into the same image. Tick off any you don't want.
- **Point and click.** The GTK app lists your games, remembers each game's options and builds a whole queue while you do something else. Everything it does also works from the command line.
- **Ready for your launcher.** It can write a launch script for each game, or a Batocera script with controller mapping so the game appears under **Ports**.

![Atari 50 selected: a Windows installer with 2 DLC, both ticked](docs/screenshots/atari50.png)

## How it works

| you have | it builds | which runs |
|---|---|---|
| GOG Windows installer (`setup_*.exe` + `.bin`) | an image with the game installed under Proton | with GE-Proton, inside the image |
| GOG Linux installer (`*.sh`) | an image with the game unpacked | natively |
| Steam game, Windows build | an image with the installed folder copied (or downloaded) | with GE-Proton, inside the image |
| Steam game, Linux build | an image with the installed folder copied (or downloaded) | natively |

```
installers/Atari50/                     dist/Atari50.flatimage
  setup_..._(69046).exe          ──►      Arch userland + GE-Proton
  setup_..._(69046)-1.bin                 + Wine prefix with the game
  dlc/setup_..._(84083).exe               and its DLC already installed
```

**Real numbers:** Atari 50 (an 11.5 GiB installer plus two DLC) becomes a 15.8 GiB
image in about 6 minutes. Hollow Knight's Linux installer becomes a 1.8 GiB native image.

Already built a game? Building it again asks before replacing the image. Choose
**Keep** to leave the image alone and just add the launch scripts.

![The "Replace the existing image?" dialog with Cancel, Keep and Replace buttons](docs/screenshots/replace.png)

## Quick start

1. **Add a game.** Make a folder for it in `installers/` and copy in the GOG
   files: the setup `.exe` with all its `.bin` files, or the Linux `.sh`. DLC
   installers go in a `dlc` folder inside it, and GOG patches in a `patch` folder.
   **Create Installer Project** in the UI makes the game folder with both of these inside.
2. **Open the UI.** Double-click `gog-flatimage-ui.sh` in the project folder
   (choose "Run" if your file manager asks), or run
   `~/source/gog-flatimage/gog-flatimage-ui.sh`. A GTK warning in the terminal is harmless.
3. **Check the options (optional).** Click a game to see its options. The
   defaults work for most games, and changes are remembered per game.
4. **Build.** Click **Build selected** and watch the log. The first build also
   downloads Proton and builds a runtime, which takes a few extra minutes.
5. **Play.** Run `./dist/<Game>.flatimage`.

From the command line, the same thing is:

```sh
cd ~/source/gog-flatimage
PYTHONPATH=src python3 -m gog_flatimage build installers/Atari50
./dist/Atari50.flatimage
```

`pip install -e .` installs a `gog-flatimage` command, so you can drop the
`PYTHONPATH=src python3 -m gog_flatimage` prefix. The examples below use the
short form.

### The builder as one file

The builder can be packaged as a FlatImage too, so it runs on any Linux machine
without Python or GTK installed:

```sh
./build-bundle.sh                                # -> dist/gog-flatimage.flatimage (about 420 MiB, ~2 minutes)
./build-bundle.sh -o ~/Games/gog-flatimage.flatimage
```

Put `gog-flatimage.flatimage` next to an `installers/` folder and run it. With
no arguments it opens the UI on that folder, and finished games go to `dist/`
beside it. With arguments it works as the command line:

```sh
./gog-flatimage.flatimage                          # the UI
./gog-flatimage.flatimage build installers/Atari50 # any command from "Command line"
```

It needs the same thing as a game image (FUSE and user namespaces) and sees your
home folder plus `/mnt`, `/media` and `/run/media`, so keep the installers there.

## Requirements

**To build:**
- Linux x86_64 with FUSE and unprivileged user namespaces (standard on Fedora, Arch, Ubuntu and SteamOS)
- Python 3.10+, standard library only
- Network access on the first build, for GE-Proton, the FlatImage base image and Arch packages
- Free disk space of about 3× the game's size while building
- **For the UI:** PyGObject with GTK 4 (`python3-gobject gtk4` on Fedora, `python-gobject gtk4` on Arch). If the Python you run doesn't have it (Homebrew and pip Pythons usually don't), the UI restarts itself with `/usr/bin/python3`.

**To play:** FUSE and user namespaces. Everything else is inside the image.

## Adding games

### GOG (Windows or Linux)

```
installers/
  <Game>/                       folder name = default output name
    setup_<game>_<ver>_..._(<build>).exe        Windows installer
    setup_<game>_<ver>_..._(<build>)-1.bin      ...and any number of .bin parts
    <game>_<ver>_<build>.sh                     or a Linux installer
    <game>_linux_<ver>.tar.xz                   or a Linux game archive (not from GOG)
    dlc/                        optional (dlcs/ and DLC/ also work)
      setup_<dlc>_....exe / <dlc>_....sh
    patch/                      optional (patches/ also works), Windows only
      patch_<game>_<from>_(<build>)_to_<to>_(<build>).exe
    gog-flatimage.properties    optional, see "Per-game settings"
```

- **Windows installers** run silently under Proton (base game first, then each DLC) into a Wine prefix inside the image.
- **Patches** in `patch/` run right after the base game (before DLC), in file name order. Tick off any you don't want.
- **Linux installers** aren't run. The game files are unpacked straight from the installer's embedded archive, keeping file permissions, and the game runs natively. The UI tags these games "Linux".
- **Linux game archives** (`.tar.xz`, `.tar.gz`, `.tar.bz2`, `.tar.zst`, `.tar`), such as Factorio's download from factorio.com, are unpacked the same way. If the archive holds a single folder (`factorio/`), its contents become the game folder. The image is named after the folder, and the program is guessed (set it with **Exe** / `--exe` if the guess is wrong).
- **Both kinds in one folder:** the UI tags it "Win + Linux" and offers a **Build** choice (`--platform windows|linux`). The default is Windows.
- **Several installers at the top level:** the largest is the base game, and the others are installed after it like DLC.
- **Launch target:** comes from the game's `goggame-<id>.info`, which GOG ships for both platforms.

### Installed game files (and collections)

A folder that holds an already-installed game, its files rather than an installer,
is packaged as it is: the whole folder is copied into the image and nothing is
installed. A Windows game goes into the image's Wine prefix, and a Linux game runs
natively. The UI tags it "Game files" (or "Game files · Linux", or "Game files · Win + Linux" when it has both).

```
installers/
  Final Fantasy I-VI Bundle Pixel Remaster/
    FF1/FINAL FANTASY.exe ...
    FF2/FINAL FANTASY II.exe ...
    gog-flatimage.properties    optional, see "Per-game settings"
```

- **Detection:** a folder counts as installed game files when it has a `.dll` at the top level, or when it has no installers at the top level and an `.exe` in some subfolder other than `dlc/` or `patch/`. Folders with GOG installers are unaffected.
- **Linux games:** a folder with no installers but a Linux program (an executable ELF file, not a `.so` library, or an executable `.sh` script) at the top level is an installed Linux game. Every Linux program and script in it is listed under **Executables**, the same way. A script must be executable (`chmod +x`) to be listed.
- **Both:** a folder can have both, for example a Linux port with the Windows game's files in a subfolder. Windows is the default; pick Linux under **Build** in the UI (or `--platform linux`), and the list of programs switches to match.
- **Several games in one image:** the UI lists every exe under **Executables**. Each checked one is a game in the image and gets its own launch scripts, named after the exe (`FINAL FANTASY II.sh`, and so on). By default every exe is checked; uncheck helpers such as redistributable installers. The first checked exe starts when the image is run directly; the others start with `--game` (see [Running the image](#running-the-image)). On the command line use `--launchers "FF1/FINAL FANTASY.exe,FF2/FINAL FANTASY II.exe"`.
- **Everything in the folder goes into the image,** extras included. Remove what you don't want (redistributable installers, soundtracks) from the folder first, and apply any fixes to the game files there too.
- **Games that ship Steam's API** are flagged as for [Steam](#steam) games.

### Steam

Click **Detect Steam games** in the UI, or run `gog-flatimage steam`. Every
Steam library is read for native, Flatpak and Snap Steam, and Steam's own tools
(Proton, runtimes) are skipped.

- **Building:** select the game and click **Build selected**, or run `gog-flatimage build steam:<appid>`. `build-all --steam` includes them all.
- **Packaging:** the installed game folder is copied into the image (a reflink on btrfs/XFS, so it's instant and takes no extra space). Images are named `<InstallFolder>-Steam` so they don't clash with a GOG copy.
- **Windows or Linux:** the UI tags Linux builds "Steam · Linux". The **Build** choice (*As installed*, *Windows* or *Linux*; `--platform`) can package the build Steam *didn't* install, by downloading it with [DepotDownloader](https://github.com/SteamRE/DepotDownloader) from your own account (it only downloads games you own):
  - **The first time**, a "Sign in to Steam" window shows a QR code to scan in the Steam mobile app (Steam Guard → Scan a QR code). No password is entered anywhere. After that a saved login token makes downloads silent.
  - **Downloads** are cached in `~/.cache/gog-flatimage/steam/<appid>-<platform>/` and only fetch changes later.
- **Launch target:** Steam's launch data isn't readable, so the program is guessed (Unity and Unreal layouts, then the largest top-level program). Set **Executable** and **Arguments** if the guess is wrong.
- **Settings** for Steam games are stored in `installers/steam/<appid>/gog-flatimage.properties`.

> **Only DRM-free Steam games work as standalone images.** Most Steam games
> check for the Steam client at startup and quit or misbehave without it. For
> example, the Steam copy of Atari 50 exits immediately, while the GOG copy
> runs. Games that ship Steam's API (`steam_api.dll`, `steam_api64.dll` or
> `libsteam_api.so`) are flagged "may need the Steam client". Some still run,
> so it's a warning, not a block. This project doesn't include tools that bypass
> Steam's ownership checks.

## The UI

```sh
./gog-flatimage-ui.sh [installers/]      # works from any directory
gog-flatimage ui [installers/]           # the same, if installed with pip
```

- **Game list:** every game folder, plus Steam games after **Detect Steam games**, each with its status ("built 1.8 GiB", "failed" or "stopped"). The folder button switches to another installers directory.
- **Options:**
  - Edit the output name, build platform, Proton version, exe and argument overrides, compression, DLC selection and launch scripts. Permissions are under **Advanced**, all on by default.
  - Changes save to the game's settings file when you switch games or close the window; **Save** and **Revert** are also there.
- **Building:** **Build selected** builds the highlighted game, and **Build checked** queues every ticked game. Builds run one at a time with live output. **Keep work dir** and **Reinstall** apply to that run only, and **Stop** cancels the current build and the queue. If a game's image is already in `dist/`, you're asked whether to **Replace** it or **Keep** it; keeping skips the build and only writes the launch scripts that are turned on.
- **Output:** images go to `dist/` and work files to `build/`, both next to the installers folder.

## Command line

```sh
gog-flatimage info installers/Atari50      # installers found, versions, sizes, skipped DLC
gog-flatimage build installers/Atari50     # -> dist/Atari50.flatimage
gog-flatimage build steam:1919470          # an installed Steam game (app id or name)
gog-flatimage build-all [--steam]          # every game folder (and Steam game); keeps going past failures
gog-flatimage steam                        # installed Steam games
gog-flatimage proton [--all]               # installed Proton builds and GE-Proton releases
gog-flatimage ui [installers/]
```

Build options. The ones marked *saved* can also come from the game's settings file, and flags win:

| option | |
|---|---|
| `--name NAME` | output file name (default: folder name). *saved* |
| `--platform windows\|linux` | which build to package, for folders with both (installers or game files) or Steam games. *saved* |
| `--proton TAG\|PATH` | GE-Proton release such as `GE-Proton11-19`, or an installed Proton's path (default: latest). *saved* |
| `--exe PATH`, `--args "..."` | launch program (relative to the install dir) and arguments; `--args ""` means none (default: from `goggame-*.info`). *saved* |
| `--launchers "A.exe,B/C.exe"` | several games in one image, each with its own launch scripts; the first is the default (default for installed game folders: every exe in it). *saved* |
| `--compression-level 0-9` | DwarFS level for the game layer; lower builds faster (default: 7). *saved* |
| `--perms gpu,xorg,...` | FlatImage permissions (default: all). *saved* |
| `--dlc` / `--no-dlc` | install the DLC in `dlc/` (default: yes). *saved* |
| `--patches` / `--no-patches` | install the patches in `patch/` (default: yes). *saved* |
| `--launch-script`, `--batocera` | also write launch scripts (default: no); see [Launch scripts](#launch-scripts). *saved* |
| `--batocera-keys FILE` | ship this `.keys` file with the Batocera script instead of the default (`""` for the default). *saved* |
| `--batocera-mouse left\|right\|off`, `--batocera-mouse-click BUTTON` | on Batocera, a stick moves a virtual mouse and a button left-clicks (default: off, `r3`). *saved* |
| `--hex-patch FILE:OFFSET:ORIGINAL:NEW` | write bytes into the installed game; repeat for several (see [Hex patches](#hex-patches)). *saved* |
| `--virtual-keyboard`, `--virtual-keyboard-combo l3+r3` | add the [on-screen keyboard](#on-screen-keyboard) and choose the buttons that show it (default: no, `l3+r3`). *saved* |
| `--save` | write the merged options back to the settings file |
| `-o DIR`, `--work-dir DIR` | output dir (default: `dist`) and scratch dir (default: `build`) |
| `--keep-work` | keep `build/<Game>/` (installer logs) after a successful build |
| `--reinstall` | reinstall even if a finished install from a failed earlier build exists |
| `--replace`, `--no-replace` | when the image already exists: rebuild it, or keep it and only write the launch scripts (default: ask; replace when not run from a terminal) |
| `--rebuild-runtime` | rebuild the cached runtime image |
| `--flatimage-version`, `--distro` | FlatImage base release (default: `v2.0.1`) and distro (default: `arch`) |
| `-v` | verbose output (prints every command) |

`--name`, `--exe`, `--launchers` and `--args` apply to `build` only. With `build-all` they come
from each game's settings file.

## Per-game settings

Options are stored in `installers/<Game>/gog-flatimage.properties`, or
`installers/steam/<appid>/` for Steam games. The UI writes the file only when
you change something. You can also edit it by hand, or let `build --save`
write it. Leave a key out to use its default. Comments go on their own line,
starting with `#`:

```properties
name = Atari50
proton = GE-Proton11-19
# present but empty: launch with no arguments (DirectX mode for Atari 50)
args =
compression_level = 5
exclude_dlc = setup_atari_50_the_first_console_war_1.05_gog_(84083).exe
launch_script = true
```

| key | meaning |
|---|---|
| `name`, `proton`, `exe`, `compression_level` | as the flags above |
| `args` | missing: GOG's arguments; present but empty: no arguments. With several launchers, they all get these |
| `launchers` | comma-separated exes relative to the game folder, one game each (the UI's **Executables**) |
| `platform` | `windows` or `linux` (default: Windows for folders with both, as installed for Steam) |
| `perms` | comma-separated subset of `audio dbus_system dbus_user dev gpu home input media network optical shm udev usb wayland xorg` (default: all) |
| `dlc` | `false` skips all DLC |
| `exclude_dlc` | comma-separated DLC installer file names to skip |
| `patches` | `false` skips all patches |
| `exclude_patches` | comma-separated patch file names to skip |
| `launch_script`, `batocera` | `true` writes the launch scripts below |
| `batocera_xbox_name` | `true` names Xbox pads "Xbox One Controller" in the Batocera script, for games such as Hollow Knight (default: `false`) |
| `batocera_keys` | a `.keys` file to ship instead of the default, relative to the game folder (see [Launch scripts](#launch-scripts)) |
| `batocera_mouse`, `batocera_mouse_click` | `left` or `right`: that stick moves a virtual mouse on Batocera; the click is a pad button (`a` … `start`, `pageup`/`pagedown` for LB/RB, `l2`/`r2` for the triggers; default `r3`) |
| `hex_patches` | comma-separated `file:offset:original:new` patches (see [Hex patches](#hex-patches)) |
| `virtual_keyboard`, `virtual_keyboard_combo` | `true` adds the on-screen keyboard; the combo shows it (default: `l3+r3`) |

## Choosing Proton

Windows games can each use a different Proton. The UI's **Proton** dropdown
(type to search) and `gog-flatimage proton` offer:

| choice | what happens |
|---|---|
| **Latest GE-Proton** (default) | the newest GE-Proton release is downloaded once and used |
| a GE-Proton release, e.g. `GE-Proton11-17` | that release is downloaded once (checksum-verified); "downloaded" marks cached ones |
| an installed Proton | used from its folder, with no download |

- **Installed builds** are found in Steam's `compatibilitytools.d` and `steamapps/common` (native, Flatpak and Snap), the system-wide Steam folders, and Heroic's and Lutris's Proton folders (native and Flatpak). That covers ProtonUp-Qt and ProtonPlus installs.
- **Valve's own builds** (such as "Proton - Experimental") are made for Steam's runtime, so GE-Proton is the safer choice.
- **The chosen Proton is copied into the image,** so the playing machine doesn't need it.
- **Pin a release** to keep games on one version. With "Latest", a new GE release triggers a one-off runtime rebuild.

## Launch scripts

Two optional checkboxes (off by default, saved per game) write small scripts
next to the image:

| option | writes | for |
|---|---|---|
| **Create a launch script** (`--launch-script`) | `dist/<Game>.sh` | any Linux desktop: starts the image beside it, from any folder |
| **Create a Batocera launch script** (`--batocera`) | `dist/batocera/<Game>.sh` and `<Game>.sh.keys` | Batocera's **Ports** menu |

An image holding several games (see [Installed game files](#installed-game-files-and-collections))
gets one script of each kind per game, named after its exe, and each starts the image with `--game <name>`.

Both kinds set `SDL_JOYSTICK_DISABLE_UDEV=1`, so a controller that drops out (a
Bluetooth pad losing its link for a moment, say) is picked up again when it reconnects.
Started without a script, an image may lose such a pad until the game restarts. To turn
it off, run the script with `SDL_JOYSTICK_DISABLE_UDEV=0` set.

To add launch scripts to an image you've already built, build it again and choose **Keep** (or pass `--no-replace`).

The `.sh.keys` file is Batocera's controller mapping for that script: **Hotkey +
Start** quits the game and returns to EmulationStation, like emulated games.
To ship your own instead, put the file in the game's folder and name it under
**Advanced → Batocera → .keys file** (`batocera_keys = Peggle.sh.keys`,
`--batocera-keys`). It's copied as `<Game>.sh.keys` every time the scripts are
written; a file that isn't valid JSON stops the build.

Some games' menus need a mouse. **Advanced → Batocera → Virtual mouse** adds one
to the `.keys` file (yours or the default): the chosen stick moves the pointer
and the chosen button left-clicks. Pick a stick and button the game doesn't use,
or it sees both.

The game gets Batocera's own controller mapping, so any controller you've set up
in EmulationStation works as it does elsewhere. Games such as Hollow Knight only
recognise Xbox pads by name and jumble their buttons otherwise: for those, tick
**Name Xbox controllers "Xbox One Controller"** (`batocera_xbox_name = true`).
It gives every Xbox pad a fixed Xbox button layout, so leave it off for other games.

**On Batocera:** copy `batocera/<Game>.sh`, its `.sh.keys` and the `.flatimage`
into `/userdata/roms/ports/`, then use *Main menu → Game settings → Update
gamelists*. The game appears under **Ports**.

## Hex patches

Some games need a byte changed in one of their files, the kind of fix a forum post
gives as "open FFVII.exe in a hex editor and change offset 0x44E80 from 48 to C3".
The **Hex patches** section in the UI does this at build time, so the image is
built with the fix. Each row is:

| column | |
|---|---|
| **File** | relative to the game folder, e.g. `FFVII.exe` or `x64/Game.exe`; case doesn't matter |
| **Offset** | always hex, `0x` optional (`0x44E80` or `44E80`) |
| **Original** | optional: the bytes the guide says are there (`48`). When set, the build stops if the file holds anything else, which means the patch is for a different version of the game |
| **New** | the bytes to write (`C3`); several are fine, e.g. `90 90 90`, as long as Original has the same count |

- **When:** patches are written after the installers, patches and DLC have run, into the copy inside the image; the files in your installers folder are never changed.
- **Mistakes:** a row with a mistake turns red (hover to see why), and the build stops before installing anything.
- **Saved form:** in the settings file a patch is `file:offset:original:new`, e.g. `hex_patches = FFVII.exe:0x44E80:48:C3`, or `--hex-patch FFVII.exe:0x44E80:48:C3` on the command line.
- **Rebuilds:** an install reused from an earlier failed build is patched again, which is harmless, but a patch you remove is only undone by **Reinstall**.

## On-screen keyboard

Some games ask you to type (a character name, say) and normally rely on Steam's
on-screen keyboard, which isn't there without the Steam client. Tick
**On-screen keyboard** (`virtual_keyboard = true`) and the image includes
[gamepad-osk](https://github.com/0x90shell/gamepad-osk), a keyboard you drive
with the controller:

- **Showing it:** it runs hidden next to the game. Press the combo (default **L3 + R3**, i.e. both sticks clicked; set your own, such as `guide+a`) to show it, and **B** to hide it.
- **Typing:** move with the left stick or D-pad and press **A** for the highlighted key. **X** is Backspace, **Y** Space, **RT** Enter, and holding **LT** is Shift. The right stick moves the mouse, and **RB** clicks.
- **While it's shown,** the controller types instead of playing. This needs **Read controllers through SDL** (on by default) for Windows games: without it, Proton reads the pad directly and the game sees the presses too.
- **Permissions:** it types through `/dev/uinput`. Batocera runs as root, so it just works there. On a desktop your user needs write access to `/dev/uinput`: Steam's udev rules usually grant it, or add yourself to the `input` group. If it can't start, the game runs without it.
- **Combos with Start** are best avoided on Batocera, where Hotkey + Start quits the game.

The keyboard is a pinned release (verified against GitHub's checksum) and adds about 5 MB to the image.

## Running the image

```sh
./Atari50.flatimage                    # play
./Atari50.flatimage --proton winecfg   # run a program in the game's prefix (Windows games)
./Atari50.flatimage --info             # show the launch configuration
./FF.flatimage --game "FINAL FANTASY II"  # images with several games: start one of them (name or number)
./Atari50.flatimage fim-help           # FlatImage's own commands
```

- **Saves and settings** go into `.Atari50.flatimage.data/` next to the image, along with anything else the game writes. Move that folder with the file, and delete it to reset the game.
- **Rebuilding** to the same path keeps the `.data` folder. Saves carry over, but so does anything the old version changed in its prefix.
- **Permissions** are stored in the binary and can be changed without rebuilding, for example `./Atari50.flatimage fim-perms set gpu,audio,xorg,wayland,input`.

## How it works

1. **Runtime image:** built once and cached in `~/.cache/gog-flatimage/runtime/`. It is the FlatImage Arch base, plus the graphics (Mesa, Vulkan for AMD and Intel), audio, X11 and video-decoding libraries games need, plus a layer with GE-Proton at `/opt/proton`. A new Proton version or package list makes a new runtime.
2. **Install:** the runtime is copied to `build/<Game>/`, and then:
   - **GOG Windows:** the installers run silently under Proton into the prefix at `/opt/gog/compat/pfx` (game in `C:\Games\<Game>`), from the installer folder mounted read-only at `/opt/gog-installers`.
   - **GOG Linux or a game archive:** the game is unpacked into `/opt/gog/linux/<Game>`.
   - **Steam:** the game folder is copied into the prefix (Windows) or `/opt/gog/linux/` (Linux).
   - **Installed game files:** the folder is copied into the prefix (Windows) or `/opt/gog/linux/` (Linux).
3. **Package:**
   - The launch program comes from `goggame-<id>.info` or a guess.
   - The launcher `/usr/local/bin/gog-launch` becomes the boot command, with its configuration in `/opt/gog/game.json`. Windows games start through Proton, and Linux games run directly.
   - GOG and Steam ids are passed to GE-Proton so its per-game fixes (protonfixes) apply.
   - Temp files are removed, and `fim-layer commit binary` compresses everything into the file.

Paths inside the container never change, so the prefix built at install time
stays valid wherever the image runs. Cached downloads (`downloads/`, `proton/`,
`runtime/`, `steam/`, `tools/`) live in `~/.cache/gog-flatimage/` and can be
deleted at any time; they're fetched or rebuilt when needed.

## Troubleshooting

- **Installer failed:** each Windows installer writes an Inno Setup log to `build/<Game>/logs/`. Rerun with `-v` to see every command.
- **Game won't start or misbehaves:**
  - Run `PROTON_LOG=1 ./Game.flatimage` and read the terminal output.
  - Unity games also write `Player.log` inside the `.data` folder.
  - Try other launch arguments; for example Atari 50 defaults to `--gfx opengl`, and `--args ""` uses DirectX through DXVK.
- **Packaging failed after a long install:** fix the problem and build again. The install is reused unless you pass `--reinstall`.
- **"already being built by another process":** a game can only be built by one process at a time (for example the UI and a terminal).
- **FlatImage problems:** set `FIM_DEBUG=1` for FlatImage's own debug output.

## Limitations

- **macOS installers** aren't supported.
- **Steam games** generally need to be DRM-free (see [Steam](#steam)).
- **NVIDIA** relies on FlatImage sharing the host driver through the `gpu` permission. It's untested, and probably fails on distros that keep libraries in `/usr/lib64` (Fedora, openSUSE).
- **32-bit Windows games** can't play in-game video: Arch no longer packages a 32-bit `libvdpau`.
- **Batocera** hasn't been tested (it runs everything as root, and needs FUSE and user namespaces).

## Development

Source is in `src/gog_flatimage/`. See [AGENTS.md](AGENTS.md) for the
architecture, conventions and known gotchas.
