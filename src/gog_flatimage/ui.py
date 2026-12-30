"""GTK 4 front end: pick games, edit their remembered options, build them.

Each game's options live in installers/<Game>/gog-flatimage.properties, which the
CLI reads too. Builds run as `python -m gog_flatimage build ...` subprocesses, one
at a time, with their output streamed into the log pane.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib, GObject, Gtk, Pango  # noqa: E402

from .discover import FolderSource, GameSource, discover, is_game_folder  # noqa: E402
from .flatimage import ALL_PERMS  # noqa: E402
from .gameinfo import find_programs  # noqa: E402
from .hexpatch import parse_patch  # noqa: E402
from .launch_script import DEFAULT_MOUSE_CLICK, PAD_BUTTONS  # noqa: E402
from .osk import DEFAULT_COMBO  # noqa: E402
from .proton import cached_ge_versions, find_installed_protons, list_ge_releases  # noqa: E402
from .settings import GameSettings  # noqa: E402
from .steam import SteamSource, find_steam_games, steam_source  # noqa: E402
from .util import BuildError  # noqa: E402

APP_ID = "org.bstanton.GogFlatimage"
COMPRESSION = ["Default (7)", *(str(i) for i in range(10))]
# Hex patch columns: header, placeholder hint, width.
HEX_COLUMNS = [("File", "path in game folder", 16), ("Offset (hex)", "0x…", 10),
               ("Original (optional)", "hex bytes", 10), ("New", "hex bytes", 10)]
LOG_MAX_LINES = 5000


@dataclass
class EmptyProject:
    """A folder under installers/ with no GOG installers in it yet. It's listed so its
    options can be set up front, but it can't be built."""

    root: Path
    id: str
    platforms: tuple[str, ...] = ()
    dlcs: list = field(default_factory=list)
    patches: list = field(default_factory=list)

    @property
    def display_name(self) -> str:
        return self.id


PAD_LABELS = {"a": "A", "b": "B", "x": "X", "y": "Y", "pageup": "LB", "pagedown": "RB", "l2": "LT", "r2": "RT",
              "l3": "L3 (left stick click)", "r3": "R3 (right stick click)", "select": "Select", "start": "Start"}


class GameRow(Gtk.ListBoxRow):
    def __init__(self, src: GameSource | SteamSource | FolderSource | EmptyProject):
        super().__init__()
        self.src = src
        box = Gtk.Box(spacing=8, margin_top=6, margin_bottom=6, margin_start=6, margin_end=8)
        self.check = Gtk.CheckButton(tooltip_text="Include in “Build checked”")
        title = Gtk.Label(label=src.id, xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END)
        self.status = Gtk.Label(xalign=1)
        self.status.add_css_class("dim-label")
        widgets = [self.check, title]
        if isinstance(src, SteamSource):
            linux = src.game.platform == "linux"
            tag = Gtk.Label(label="Steam · Linux" if linux else "Steam",
                            tooltip_text=f"{'Native Linux build' if linux else 'Windows build'}, "
                                         f"installed by {src.game.source}")
            tag.add_css_class("dim-label")
            widgets.append(tag)
        elif isinstance(src, FolderSource):
            both = len(src.platforms) > 1
            tag = Gtk.Label(label="Game files · Win + Linux" if both else
                                  "Game files" if src.platform == "windows" else "Game files · Linux",
                            tooltip_text="Installed game files with Windows and Linux programs" if both else
                                         f"An installed {src.platform.title()} game, copied into the image as is"
                                         + (": runs natively" if src.platform == "linux" else ""))
            tag.add_css_class("dim-label")
            widgets.append(tag)
        elif "linux" in src.platforms:
            both = len(src.platforms) > 1
            tag = Gtk.Label(label="Win + Linux" if both else "Linux",
                            tooltip_text="Has Windows and Linux installers" if both else "Linux game: runs natively")
            tag.add_css_class("dim-label")
            widgets.append(tag)
        for w in (*widgets, self.status):
            box.append(w)
        self.set_child(box)


class OptionsPanel(Gtk.Box):
    """Form for one game's GameSettings."""

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                         margin_top=12, margin_bottom=12, margin_start=12, margin_end=12)
        self.src: GameSource | None = None
        self.loaded: GameSettings | None = None

        self.heading = Gtk.Label(xalign=0, wrap=True)
        self.heading.add_css_class("title-3")
        self.subheading = Gtk.Label(xalign=0, wrap=True, selectable=True)
        self.subheading.add_css_class("dim-label")
        self.warning = Gtk.Label(xalign=0, wrap=True, visible=False)
        self.warning.add_css_class("warning")
        self.append(self.heading)
        self.append(self.subheading)
        self.append(self.warning)

        grid = Gtk.Grid(column_spacing=12, row_spacing=8)
        self.append(grid)
        self.name = Gtk.Entry(hexpand=True)
        self.proton = Gtk.DropDown(enable_search=True, hexpand=True)
        self.proton.set_expression(Gtk.PropertyExpression.new(Gtk.StringObject, None, "string"))
        self.proton_values: list[str | None] = []
        self.releases = list_ge_releases(offline=True)
        self.installed = find_installed_protons()
        self._fill_proton(None)
        self.exe = Gtk.Entry(placeholder_text="from goggame-*.info")
        self.args_override = Gtk.CheckButton(label="Override")
        self.args = Gtk.Entry(hexpand=True, placeholder_text="no arguments", sensitive=False)
        self.args_override.connect("toggled", lambda b: self.args.set_sensitive(b.get_active()))
        args_box = Gtk.Box(spacing=8)
        args_box.append(self.args_override)
        args_box.append(self.args)
        self.compression = Gtk.DropDown.new_from_strings(COMPRESSION)
        self.compression.set_halign(Gtk.Align.START)
        self.launch_script = Gtk.CheckButton(
            label="Create a launch script",
            tooltip_text="Writes <Game>.sh next to the image, to start it from anywhere")
        self.batocera = Gtk.CheckButton(
            label="Create a Batocera launch script",
            tooltip_text="Writes batocera/<Game>.sh and its .sh.keys (Hotkey + Start quits). Copy them with the "
                         "image to /userdata/roms/ports/ and the game appears under Ports")
        self.batocera_xbox_name = Gtk.CheckButton(
            label="Name Xbox controllers “Xbox One Controller”",
            tooltip_text="Batocera calls Xbox pads “Microsoft Xbox Controller”, which games such as Hollow Knight "
                         "don't recognise, so their buttons come out jumbled. The script renames them for the game, "
                         "with a fixed Xbox button layout. Leave it off for other games: they use Batocera's mapping, "
                         "which suits any controller")
        self.batocera.bind_property("active", self.batocera_xbox_name, "sensitive",
                                    GObject.BindingFlags.SYNC_CREATE)
        self.batocera_keys = Gtk.Entry(
            placeholder_text="default: Hotkey + Start quits", hexpand=True,
            tooltip_text="A .keys file (Batocera's pad-to-action mapping) to ship with the script instead of the "
                         "default. Relative paths are from the game's folder, e.g. Peggle.sh.keys")
        keys_box = Gtk.Box(spacing=8)
        keys_box.append(Gtk.Label(label=".keys file"))
        keys_box.append(self.batocera_keys)
        self.batocera.bind_property("active", keys_box, "sensitive", GObject.BindingFlags.SYNC_CREATE)
        self.batocera_mouse = Gtk.DropDown.new_from_strings(["Off", "Left stick", "Right stick"])
        self.batocera_mouse.set_tooltip_text("For games whose menus need a mouse: the stick moves the pointer "
                                             "(Batocera's evmapy, added to the .keys file)")
        self.batocera_mouse_click = Gtk.DropDown.new_from_strings([PAD_LABELS[b] for b in PAD_BUTTONS])
        self.batocera_mouse_click.set_tooltip_text("Pad button that left-clicks. Pick one the game doesn't use, "
                                                   "or it gets both the button and the click")
        mouse_box = Gtk.Box(spacing=8)
        for w in (Gtk.Label(label="Virtual mouse"), self.batocera_mouse, Gtk.Label(label="click with"),
                  self.batocera_mouse_click):
            mouse_box.append(w)
        self.batocera_mouse.connect("notify::selected", lambda *_: self.batocera_mouse_click.set_sensitive(
            self.batocera_mouse.get_selected() != 0))
        self.batocera.bind_property("active", mouse_box, "sensitive", GObject.BindingFlags.SYNC_CREATE)
        self.sdl_input = Gtk.CheckButton(
            label="Read controllers through SDL",
            tooltip_text="Sets PROTON_PREFER_SDL. Try it when a game ignores the controller but takes the keyboard "
                         "(some Rewired games). Needs a rebuild")
        self.virtual_keyboard = Gtk.CheckButton(
            label="On-screen keyboard, shown with",
            tooltip_text="Adds a keyboard you drive with the controller, for games that need typing (names) "
                         "and normally rely on Steam's keyboard. Press the buttons together to show it; B hides it. "
                         "While it's shown, the controller types instead of playing. Needs a rebuild")
        self.virtual_keyboard_combo = Gtk.Entry(
            placeholder_text=DEFAULT_COMBO, width_chars=16,
            tooltip_text="2-4 of a, b, x, y, lb, rb, lt, rt, l3, r3, start, select, guide, up, down, left, right, "
                         "joined with +. Avoid Start on Batocera: Hotkey + Start quits the game")
        self.virtual_keyboard.bind_property("active", self.virtual_keyboard_combo, "sensitive",
                                            GObject.BindingFlags.SYNC_CREATE)
        keyboard_box = Gtk.Box(spacing=8)
        keyboard_box.append(self.virtual_keyboard)
        keyboard_box.append(self.virtual_keyboard_combo)
        self.platform = Gtk.DropDown.new_from_strings(["As installed", "Windows", "Linux"])
        self.platform.set_halign(Gtk.Align.START)
        self.platform.connect("notify::selected", lambda *_: self._platform_changed())
        self.platform_hint = Gtk.Label(xalign=0, wrap=True, hexpand=True)
        self.platform_hint.add_css_class("dim-label")
        platform_box = Gtk.Box(spacing=12)
        platform_box.append(self.platform)
        platform_box.append(self.platform_hint)

        rows = [
            ("Output name", self.name, "File name of the image, without .flatimage"),
            ("Build", platform_box, "Which platform's build to package, when there is a choice"),
            ("Proton", self.proton, "GE-Proton release to download, or a Proton already installed on this machine"),
            ("Executable", self.exe, "Game exe relative to the install folder"),
            ("Arguments", args_box, "Replace the launch arguments from goggame-*.info"),
            ("Compression", self.compression, "DwarFS level for the game layer: lower builds faster, higher is smaller"),
            ("Controller", self.sdl_input, None),
            ("Keyboard", keyboard_box, None),
            ("Launch script", self.launch_script, None),
        ]
        self.row_labels: dict[Gtk.Widget, Gtk.Label] = {}
        for i, (label, widget, tip) in enumerate(rows):
            lbl = Gtk.Label(label=label, xalign=1)
            lbl.add_css_class("dim-label")
            grid.attach(lbl, 0, i, 1, 1)
            grid.attach(widget, 1, i, 1, 1)
            self.row_labels[widget] = lbl
            if tip:
                widget.set_tooltip_text(tip)
        self.platform_row = platform_box

        self.append(self._section("Batocera"))
        self.append(self.batocera)

        self.launcher_section = self._section("Executables")
        self.launcher_hint = Gtk.Label(
            xalign=0, wrap=True,
            label="Each checked program is a game in this image and gets its own launch scripts, named after it. "
                  "The first one starts when the image is run directly.")
        self.launcher_hint.add_css_class("dim-label")
        self.launcher_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.dlc_section = self._section("DLC")
        self.dlc_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.patch_section = self._section("Patches")
        self.patch_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.hex_hint = Gtk.Label(
            xalign=0, wrap=True,
            label="Bytes written into the installed game's files at build time, such as a community crash fix. "
                  "The file is relative to the game folder and the offset is hex. Original is optional: when it's "
                  "set, the build stops if the file holds other bytes there (another version of the game).")
        self.hex_hint.add_css_class("dim-label")
        self.hex_grid = Gtk.Grid(column_spacing=6, row_spacing=4)
        self.hex_rows: list[tuple[Gtk.Entry, ...]] = []
        add_hex = Gtk.Button(label="Add hex patch", halign=Gtk.Align.START)
        add_hex.connect("clicked", lambda _b: self._add_hex_row(""))
        for w in (self.launcher_section, self.launcher_hint, self.launcher_box,
                  self.dlc_section, self.dlc_box, self.patch_section, self.patch_box,
                  self._section("Hex patches"), self.hex_hint, self.hex_grid, add_hex):
            self.append(w)

        advanced = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin_top=6)
        advanced.append(self._section("Permissions"))
        perms = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, max_children_per_line=4,
                            column_spacing=8, row_spacing=2, homogeneous=True)
        self.perm_checks = {p: Gtk.CheckButton(label=p) for p in ALL_PERMS}
        for check in self.perm_checks.values():
            perms.append(check)
        advanced.append(perms)
        advanced.append(self._section("Batocera"))
        advanced.append(self.batocera_xbox_name)
        advanced.append(keys_box)
        advanced.append(mouse_box)
        self.append(Gtk.Expander(label="Advanced", child=advanced, margin_top=6))

        buttons = Gtk.Box(spacing=8, halign=Gtk.Align.END, margin_top=8)
        self.revert_btn = Gtk.Button(label="Revert")
        self.save_btn = Gtk.Button(label="Save")
        self.save_btn.add_css_class("suggested-action")
        self.revert_btn.connect("clicked", lambda _b: self.src and self.show_game(self.src))
        self.save_btn.connect("clicked", lambda _b: self.save())
        buttons.append(self.revert_btn)
        buttons.append(self.save_btn)
        self.append(buttons)
        self.dlc_checks: dict[str, Gtk.CheckButton] = {}
        self.patch_checks: dict[str, Gtk.CheckButton] = {}
        self.launcher_checks: dict[str, Gtk.CheckButton] = {}
        self.default_launchers: list[str] = []
        self.set_sensitive(False)

    def _has_platform_choice(self) -> bool:
        return isinstance(self.src, SteamSource) or (self.src is not None and len(self.src.platforms) > 1)

    def _chosen_platform(self) -> str | None:
        if not self._has_platform_choice():
            return None
        return [None, "windows", "linux"][self.platform.get_selected()]

    def _platform_changed(self) -> None:
        src = self.src
        steam = isinstance(src, SteamSource)
        if src is None:
            effective = "windows"
        else:
            default = src.game.platform if steam else (src.platforms or ("windows",))[0]
            effective = self._chosen_platform() or default
        if isinstance(src, FolderSource) and effective != src.platform:
            self.src = src = discover(src.root, src.id, effective)  # its programs are the other platform's
            self.subheading.set_label(self._folder_subheading(src))
            self._fill_launchers(src, self.loaded)
        native = effective == "linux"
        self.proton.set_sensitive(not native)
        self.sdl_input.set_sensitive(not native)
        self.proton.set_tooltip_text("Linux build: Proton isn't used" if native else
                                     "GE-Proton release to download, or a Proton already installed on this machine")
        if steam and effective != src.game.platform:
            self.platform_hint.set_label(f"Steam installed the {src.game.platform.title()} build: the "
                                         f"{effective.title()} files will be downloaded from Steam with your account "
                                         "(QR code sign-in the first time)")
        else:
            self.platform_hint.set_label("")

    def _fill_proton(self, selected: str | None) -> None:
        """(Re)build the Proton choices and select `selected` (a tag, a path, or None = latest)."""
        downloaded = set(cached_ge_versions())
        choices: list[tuple[str, str | None]] = [("Latest GE-Proton", None)]
        choices += [(f"{p.name}   · installed, {p.source}", str(p.path)) for p in self.installed]
        choices += [(f"{t}   · downloaded", t) for t in sorted(downloaded, reverse=True) if t not in self.releases]
        choices += [(f"{t}   · downloaded" if t in downloaded else t, t) for t in self.releases]
        if selected not in [v for _, v in choices]:
            choices.insert(1, (f"{selected}   · saved", selected))
        self.proton_values = [v for _, v in choices]
        self.proton.set_model(Gtk.StringList.new([label for label, _ in choices]))
        self.proton.set_selected(self.proton_values.index(selected))

    def set_releases(self, releases: list[str]) -> bool:
        if releases and releases != self.releases:
            current = self.proton_values[self.proton.get_selected()] if self.proton_values else None
            self.releases = releases
            self._fill_proton(current)
        return False

    @staticmethod
    def _section(text: str) -> Gtk.Label:
        lbl = Gtk.Label(label=text, xalign=0, margin_top=6)
        lbl.add_css_class("heading")
        return lbl

    def show_game(self, src: GameSource | SteamSource | FolderSource | EmptyProject) -> None:
        s = GameSettings.load(src.root)
        if not isinstance(src, SteamSource) and s.platform in src.platforms and s.platform != src.platform:
            src = discover(src.root, src.id, s.platform)  # show that build's installers and DLC
        self.src = src
        self.loaded = s
        self.set_sensitive(True)
        self.heading.set_label(src.display_name)
        if isinstance(src, SteamSource):
            g = src.game
            kind = "native Linux build (runs without Proton)" if g.platform == "linux" else "Windows build"
            self.subheading.set_label(f"{g.install_dir}\nSteam app {g.appid} · {g.source} · build {g.buildid} · "
                                      f"{src.size / 2**30:.1f} GiB · {kind}")
            self.warning.set_label("⚠ Ships Steam's API: this game may refuse to start without the Steam client. "
                                   "Only DRM-free Steam games are expected to work as standalone images.")
            self.warning.set_visible(g.uses_steam_api)
        elif isinstance(src, EmptyProject):
            self.subheading.set_label(f"{src.root}\nNo GOG installers yet: add the setup .exe (and .bin) or "
                                      "Linux .sh files to this folder, a Linux game archive (.tar.xz), or an installed Windows game's files, "
                                      "then rescan")
            self.warning.set_visible(False)
        elif isinstance(src, FolderSource):
            self.subheading.set_label(self._folder_subheading(src))
            self.warning.set_label("⚠ Ships Steam's API: this game may refuse to start without the Steam client.")
            self.warning.set_visible(src.uses_steam_api)
        else:
            kind = "Linux installer (runs natively)" if src.platform == "linux" else "Windows installer"
            patches = f"{len(src.patches)} patch{'es' if len(src.patches) != 1 else ''} · " if src.patches else ""
            version = (f"v{src.base.version} · " if src.base.version else
                       f"build {src.base.build} · " if src.base.build else "")
            self.subheading.set_label(f"{src.root}\n{version}{len(src.dlcs)} DLC · {patches}"
                                      f"{src.size / 2**30:.1f} GiB of installers · {kind}")
            self.warning.set_visible(False)

        self.name.set_text(s.name or "")
        self.name.set_placeholder_text(src.id)
        self.exe.set_placeholder_text("auto-detected" if isinstance(src, SteamSource) else "from goggame-*.info")
        folder = isinstance(src, FolderSource)
        self.exe.set_visible(not folder)
        self.row_labels[self.exe].set_visible(not folder)
        for w in (self.launcher_section, self.launcher_hint, self.launcher_box):
            w.set_visible(folder)
        for w in (self.dlc_section, self.dlc_box, self.patch_section, self.patch_box):
            w.set_visible(not folder)
        self._fill_launchers(src, s)
        steam = isinstance(src, SteamSource)
        choice = self._has_platform_choice()
        self.platform_row.set_visible(choice)
        self.row_labels[self.platform_row].set_visible(choice)
        if choice:
            first = (f"As installed ({src.game.platform.title()})" if steam
                     else f"Default ({src.platforms[0].title()})")
            self.platform.set_model(Gtk.StringList.new([first, "Windows", "Linux"]))
            self.platform.set_selected({None: 0, "windows": 1, "linux": 2}.get(s.platform, 0))
        self._platform_changed()
        self._fill_proton(s.proton)
        self.exe.set_text(s.exe or "")
        self.args_override.set_active(s.args is not None)
        self.args.set_text(s.args or "")
        self.compression.set_selected(0 if s.compression_level is None else s.compression_level + 1)
        self.launch_script.set_active(s.launch_script)
        self.batocera.set_active(s.batocera)
        self.batocera_xbox_name.set_active(s.batocera_xbox_name)
        self.batocera_keys.set_text(s.batocera_keys or "")
        self.batocera_mouse.set_selected({"left": 1, "right": 2}.get(s.batocera_mouse or "", 0))
        click = s.batocera_mouse_click if s.batocera_mouse_click in PAD_BUTTONS else DEFAULT_MOUSE_CLICK
        self.batocera_mouse_click.set_selected(PAD_BUTTONS.index(click))
        self.batocera_mouse_click.set_sensitive(self.batocera_mouse.get_selected() != 0)
        self.sdl_input.set_active(s.sdl_input)
        self.virtual_keyboard.set_active(s.virtual_keyboard)
        self.virtual_keyboard_combo.set_text(s.virtual_keyboard_combo or "")
        for p, check in self.perm_checks.items():
            check.set_active(p in s.perms)

        while (child := self.dlc_box.get_first_child()) is not None:
            self.dlc_box.remove(child)
        self.dlc_checks = {}
        for d in src.dlcs:
            check = Gtk.CheckButton(label=f"{d.name.title()}  (v{d.version or '?'})",
                                    active=s.dlc and d.exe.name not in s.exclude_dlc,
                                    tooltip_text=d.exe.name)
            self.dlc_checks[d.exe.name] = check
            self.dlc_box.append(check)
        if not src.dlcs:
            text = ("DLC installed through Steam is already part of the game folder"
                    if isinstance(src, SteamSource) else "No DLC installers in dlc/")
            none = Gtk.Label(label=text, xalign=0)
            none.add_css_class("dim-label")
            self.dlc_box.append(none)

        self.hex_rows = []
        for spec in s.hex_patches:
            self._add_hex_row(spec)
        self._render_hex()

        while (child := self.patch_box.get_first_child()) is not None:
            self.patch_box.remove(child)
        self.patch_checks = {}
        for p in [] if isinstance(src, SteamSource) else src.patches:
            check = Gtk.CheckButton(label=p.name.title(), active=s.patches and p.exe.name not in s.exclude_patches,
                                    tooltip_text=p.exe.name)
            self.patch_checks[p.exe.name] = check
            self.patch_box.append(check)
        if not self.patch_checks:
            text = ("Steam keeps the game up to date" if isinstance(src, SteamSource)
                    else "No patches in patch/")
            none = Gtk.Label(label=text, xalign=0)
            none.add_css_class("dim-label")
            self.patch_box.append(none)

    def _add_hex_row(self, spec: str) -> None:
        parts = spec.rsplit(":", 3) if spec.count(":") >= 3 else [spec, "", "", ""]
        row = tuple(Gtk.Entry(text=text.strip(), placeholder_text=hint, width_chars=width, hexpand=i == 0)
                    for i, (text, (_, hint, width)) in enumerate(zip(parts, HEX_COLUMNS)))
        for entry in row:
            entry.connect("changed", lambda _e, r=row: self._check_hex_row(r))
        self.hex_rows.append(row)
        self._render_hex()
        self._check_hex_row(row)

    def _remove_hex_row(self, row: tuple[Gtk.Entry, ...]) -> None:
        self.hex_rows.remove(row)
        self._render_hex()

    def _render_hex(self) -> None:
        while (child := self.hex_grid.get_first_child()) is not None:
            self.hex_grid.remove(child)
        if not self.hex_rows:
            return
        for col, (header, _, _) in enumerate(HEX_COLUMNS):
            label = Gtk.Label(label=header, xalign=0)
            label.add_css_class("dim-label")
            self.hex_grid.attach(label, col, 0, 1, 1)
        for i, row in enumerate(self.hex_rows, 1):
            for col, entry in enumerate(row):
                self.hex_grid.attach(entry, col, i, 1, 1)
            remove = Gtk.Button(icon_name="list-remove-symbolic", tooltip_text="Remove this patch")
            remove.connect("clicked", lambda _b, r=row: self._remove_hex_row(r))
            self.hex_grid.attach(remove, len(HEX_COLUMNS), i, 1, 1)

    @staticmethod
    def _hex_spec(row: tuple[Gtk.Entry, ...]) -> str:
        texts = [e.get_text().strip() for e in row]
        return ":".join(texts) if any(texts) else ""

    def _check_hex_row(self, row: tuple[Gtk.Entry, ...]) -> None:
        error = None
        if spec := self._hex_spec(row):
            try:
                parse_patch(spec)
            except ValueError as e:
                error = str(e)
        for entry in row:
            if error:
                entry.add_css_class("error")
            else:
                entry.remove_css_class("error")
            entry.set_tooltip_text(error)

    @staticmethod
    def _folder_subheading(src: FolderSource) -> str:
        return (f"{src.root}\nInstalled {src.platform.title()} game files, copied into the image as they are"
                f"{' (runs natively)' if src.platform == 'linux' else ''} · {src.size / 2**30:.1f} GiB")

    def _fill_launchers(self, src, s: GameSettings) -> None:
        while (child := self.launcher_box.get_first_child()) is not None:
            self.launcher_box.remove(child)
        self.launcher_checks = {}
        if not isinstance(src, FolderSource):
            return
        exes = self.default_launchers = find_programs(src.root, src.platform)
        chosen = [e for e in s.launchers or ([s.exe] if s.exe else []) if e in exes] or exes
        for exe in exes:
            check = Gtk.CheckButton(label=exe, active=exe in chosen)
            check.connect("toggled", self._launcher_toggled)
            self.launcher_checks[exe] = check
            self.launcher_box.append(check)
        if not exes:
            none = Gtk.Label(label=f"No game {'program' if src.platform == 'linux' else '.exe'} found in this folder",
                             xalign=0)
            none.add_css_class("dim-label")
            self.launcher_box.append(none)

    def _launcher_toggled(self, check: Gtk.CheckButton) -> None:
        if not any(c.get_active() for c in self.launcher_checks.values()):
            check.set_active(True)  # an image needs something to start

    def _launchers(self) -> list[str]:
        if not isinstance(self.src, FolderSource):
            return list(self.loaded.launchers) if self.loaded else []  # set from the CLI: keep it
        chosen = [e for e, c in self.launcher_checks.items() if c.get_active()]
        return [] if chosen == self.default_launchers else chosen

    def current(self) -> GameSettings | None:
        if self.src is None:
            return None
        level = self.compression.get_selected()
        excluded = [name for name, c in self.dlc_checks.items() if not c.get_active()]
        all_off = bool(self.dlc_checks) and len(excluded) == len(self.dlc_checks)
        excluded_patches = [name for name, c in self.patch_checks.items() if not c.get_active()]
        patches_off = bool(self.patch_checks) and len(excluded_patches) == len(self.patch_checks)
        return GameSettings(
            name=self.name.get_text().strip() or None,
            proton=self.proton_values[self.proton.get_selected()] if self.proton_values else None,
            exe=None if isinstance(self.src, FolderSource) else self.exe.get_text().strip() or None,
            launchers=self._launchers(),
            hex_patches=[spec for row in self.hex_rows if (spec := self._hex_spec(row))],
            args=self.args.get_text().strip() if self.args_override.get_active() else None,
            compression_level=None if level == 0 else level - 1,
            perms=[p for p, c in self.perm_checks.items() if c.get_active()],
            dlc=not all_off,
            exclude_dlc=[] if all_off else excluded,
            patches=not patches_off,
            exclude_patches=[] if patches_off else excluded_patches,
            platform=self._chosen_platform(),
            launch_script=self.launch_script.get_active(),
            batocera=self.batocera.get_active(),
            batocera_xbox_name=self.batocera_xbox_name.get_active(),
            batocera_keys=self.batocera_keys.get_text().strip() or None,
            batocera_mouse=[None, "left", "right"][self.batocera_mouse.get_selected()],
            batocera_mouse_click=None if (click := PAD_BUTTONS[self.batocera_mouse_click.get_selected()])
                                 == DEFAULT_MOUSE_CLICK else click,
            sdl_input=self.sdl_input.get_active(),
            virtual_keyboard=self.virtual_keyboard.get_active(),
            virtual_keyboard_combo=self.virtual_keyboard_combo.get_text().strip() or None,
        )

    def save(self, only_if_changed: bool = False) -> None:
        s = self.current()
        if s is None or (only_if_changed and s == self.loaded):
            return
        # Don't litter folders with files that just restate the defaults.
        if s == GameSettings() and not GameSettings.path(self.src.root).exists():
            return
        s.save(self.src.root)
        self.loaded = s


class Window(Gtk.ApplicationWindow):
    def __init__(self, app: Gtk.Application, root: Path):
        super().__init__(application=app, title="GOG FlatImage Builder", default_width=1100, default_height=900)
        self.root = root.resolve()
        self.proc: subprocess.Popen | None = None
        self.queue: list[GameRow] = []
        self.results: dict[Path, str] = {}  # last non-success outcome per game folder
        self.replace: dict[Path, bool] = {}  # per game folder, for queued games whose image already exists
        self.steam_games: list | None = None  # None until "Detect Steam games" is clicked
        self._qr_lines: list[str] | None = None  # collecting a DepotDownloader QR code
        self._qr_window: Gtk.Window | None = None
        self._qr_label: Gtk.Label | None = None
        self.current_row: GameRow | None = None
        self.keep_work = Gtk.CheckButton(label="Keep work dir")
        self.reinstall = Gtk.CheckButton(label="Reinstall")

        header = Gtk.HeaderBar()
        self.folder_btn = Gtk.Button(tooltip_text="Choose the installers folder")
        self.folder_btn.connect("clicked", self.on_choose_folder)
        refresh = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Rescan installers")
        refresh.connect("clicked", lambda _b: self.load_games())
        self.steam_btn = Gtk.Button(label="Detect Steam games",
                                    tooltip_text="Find games installed by Steam (native, Flatpak or Snap Steam)")
        self.steam_btn.connect("clicked", self.on_detect_steam)
        header.pack_start(self.folder_btn)
        header.pack_start(refresh)
        header.pack_end(self.steam_btn)
        self.set_titlebar(header)

        self.games = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.games.connect("row-selected", self.on_row_selected)
        games_scroll = Gtk.ScrolledWindow(child=self.games, width_request=260, vexpand=True)
        new_project = Gtk.Button(label="Create Installer Project", margin_top=6, margin_bottom=6,
                                 margin_start=6, margin_end=6,
                                 tooltip_text="Make a folder in the installers folder for a game's GOG installers")
        new_project.add_css_class("suggested-action")
        new_project.connect("clicked", lambda _b: self.on_create_project())
        games_pane = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        games_pane.append(new_project)
        games_pane.append(games_scroll)
        self.options = OptionsPanel()
        options_scroll = Gtk.ScrolledWindow(child=self.options, hexpand=True)
        top = Gtk.Paned(start_child=games_pane, end_child=options_scroll, position=280,
                        shrink_start_child=False)

        self.log_view = Gtk.TextView(editable=False, monospace=True, cursor_visible=False,
                                     wrap_mode=Gtk.WrapMode.WORD_CHAR, left_margin=8, top_margin=6)
        self.log_scroll = Gtk.ScrolledWindow(child=self.log_view, vexpand=True)

        bar = Gtk.Box(spacing=8, margin_top=6, margin_bottom=6, margin_start=8, margin_end=8)
        self.status = Gtk.Label(xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END)
        self.build_btn = Gtk.Button(label="Build selected")
        self.build_btn.add_css_class("suggested-action")
        self.build_btn.connect("clicked", lambda _b: self.start_builds(checked=False))
        self.build_checked_btn = Gtk.Button(label="Build checked")
        self.build_checked_btn.connect("clicked", lambda _b: self.start_builds(checked=True))
        self.stop_btn = Gtk.Button(label="Stop", sensitive=False)
        self.stop_btn.add_css_class("destructive-action")
        self.stop_btn.connect("clicked", lambda _b: self.stop())
        for w in (self.status, self.keep_work, self.reinstall, self.stop_btn, self.build_checked_btn, self.build_btn):
            bar.append(w)

        bottom = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        bottom.append(bar)
        bottom.append(self.log_scroll)
        self.set_child(Gtk.Paned(orientation=Gtk.Orientation.VERTICAL, start_child=top,
                                 end_child=bottom, position=640))
        self.connect("close-request", self.on_close)
        self.load_games()
        # Refresh the GE-Proton release list from GitHub without blocking the window.
        threading.Thread(target=lambda: GLib.idle_add(self.options.set_releases, list_ge_releases()),
                         daemon=True).start()

    # -- paths -----------------------------------------------------------------

    @property
    def project_dir(self) -> Path:
        return self.root.parent

    @property
    def output_dir(self) -> Path:
        return self.project_dir / "dist"

    @property
    def work_dir(self) -> Path:
        return self.project_dir / "build"

    def image_path(self, row: GameRow) -> Path:
        s = GameSettings.load(row.src.root)
        return self.output_dir / f"{s.name or row.src.id}.flatimage"

    # -- game list -------------------------------------------------------------

    def load_games(self) -> None:
        self.options.save(only_if_changed=True)
        self.folder_btn.set_label(f"📁 {self.root}")
        while (row := self.games.get_row_at_index(0)) is not None:
            self.games.remove(row)
        self.current_row = None
        found = 0
        if self.root.is_dir():
            for folder in sorted(p for p in self.root.iterdir() if p.is_dir() and not p.name.startswith(".")):
                try:
                    src = discover(folder) if is_game_folder(folder) else EmptyProject(folder.resolve(), folder.name)
                    self.games.append(GameRow(src))
                    found += 1
                except BuildError as e:
                    self.log(f"skipping {folder.name}: {e}\n")
        for game in self.steam_games or []:
            self.games.append(GameRow(steam_source(game, self.root)))
            found += 1
        self.refresh_statuses()
        self.status.set_label(f"{found} game(s) in {self.root} → images go to {self.output_dir}")
        if first := self.games.get_row_at_index(0):
            self.games.select_row(first)

    def on_detect_steam(self, btn: Gtk.Button) -> None:
        btn.set_sensitive(False)
        btn.set_label("Scanning…")

        def scan() -> None:
            try:
                games, error = find_steam_games(), None
            except Exception as e:  # noqa: BLE001 - a broken Steam library shouldn't break the UI
                games, error = [], e
            GLib.idle_add(self._steam_detected, games, error)

        threading.Thread(target=scan, daemon=True).start()

    def _steam_detected(self, games: list, error: Exception | None) -> bool:
        self.steam_btn.set_sensitive(True)
        self.steam_btn.set_label("Detect Steam games")
        if error:
            self.log(f"could not read Steam libraries: {error}\n")
        self.steam_games = games
        selected = self.current_row.src.id if self.current_row else None
        self.load_games()
        for row in self.rows():  # keep the selection across the reload
            if row.src.id == selected:
                self.games.select_row(row)
        needs = sum(g.uses_steam_api for g in games)
        self.status.set_label(f"Found {len(games)} Steam game(s)"
                              + (f", {needs} may need the Steam client" if needs else "") if games
                              else "No installed Steam games found")
        return False

    def rows(self) -> list[GameRow]:
        rows, i = [], 0
        while (row := self.games.get_row_at_index(i)) is not None:
            rows.append(row)
            i += 1
        return rows

    def refresh_statuses(self) -> None:
        for row in self.rows():
            if row in self.queue:
                continue
            img = self.image_path(row)
            if isinstance(row.src, EmptyProject):
                row.status.set_label("no installers")
            elif row.src.root in self.results:
                row.status.set_label(self.results[row.src.root])
            else:
                row.status.set_label(f"built {img.stat().st_size / 2**30:.1f} GiB" if img.exists() else "")

    def on_row_selected(self, _box, row: GameRow | None) -> None:
        self.options.save(only_if_changed=True)
        self.current_row = row
        if row is not None:
            self.options.show_game(row.src)
        self.refresh_statuses()

    def on_choose_folder(self, _btn) -> None:
        dialog = Gtk.FileDialog(title="Installers folder", initial_folder=Gio.File.new_for_path(str(self.root)))

        def done(d, result):
            try:
                folder = d.select_folder_finish(result)
            except GLib.Error:
                return  # cancelled
            self.root = Path(folder.get_path())
            self.load_games()

        dialog.select_folder(self, None, done)

    def on_create_project(self) -> None:
        win = Gtk.Window(title="Create Installer Project", transient_for=self, modal=True, resizable=False)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=12, margin_bottom=12,
                      margin_start=12, margin_end=12)
        entry = Gtk.Entry(placeholder_text="Game name", activates_default=True, width_chars=36)
        error = Gtk.Label(xalign=0, visible=False)
        error.add_css_class("error")
        cancel = Gtk.Button(label="Cancel")
        create = Gtk.Button(label="Create")
        create.add_css_class("suggested-action")
        buttons = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        buttons.append(cancel)
        buttons.append(create)
        for w in (Gtk.Label(label="Game name:", xalign=0), entry, error, buttons):
            box.append(w)
        win.set_child(box)
        win.set_default_widget(create)

        def submit(_w) -> None:
            name = entry.get_text().strip()
            if not name or name in (".", "..") or "/" in name or "\0" in name:
                error.set_label("Enter a name without slashes")
                error.set_visible(True)
                return
            folder = self.root / name
            existed = folder.is_dir()
            try:
                for sub in ("dlc", "patch"):
                    (folder / sub).mkdir(parents=True, exist_ok=True)
            except OSError as e:
                error.set_label(f"Could not create the folder: {e.strerror}")
                error.set_visible(True)
                return
            win.close()
            self._project_created(folder, existed)

        cancel.connect("clicked", lambda _b: win.close())
        create.connect("clicked", submit)
        win.present()

    def _project_created(self, folder: Path, existed: bool) -> None:
        win = Gtk.Window(title="Installer Project Ready", transient_for=self, modal=True, resizable=False)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=12, margin_bottom=12,
                      margin_start=12, margin_end=12)
        path = Gtk.Label(label=str(folder), selectable=True, xalign=0, wrap=True,
                         wrap_mode=Pango.WrapMode.CHAR, max_width_chars=60)
        path.add_css_class("monospace")
        hint = Gtk.Label(label="Add your GOG installer files into this folder, then press ⟳ to rescan.\n"
                               "DLC installers go in the dlc/ subfolder inside it, and GOG patches in patch/.\n"
                               "A game that is already installed works too: copy its files in instead.",
                         xalign=0, wrap=True)
        open_btn = Gtk.Button(label="Open Folder")
        open_btn.connect("clicked", lambda _b: Gtk.FileLauncher(file=Gio.File.new_for_path(str(folder)))
                         .launch(win, None, None))
        ok = Gtk.Button(label="OK")
        ok.add_css_class("suggested-action")
        ok.connect("clicked", lambda _b: win.close())
        buttons = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        buttons.append(open_btn)
        buttons.append(ok)
        for w in (Gtk.Label(label="This folder already existed:" if existed else "Created:", xalign=0),
                  path, hint, buttons):
            box.append(w)
        win.set_child(box)
        win.set_default_widget(ok)
        win.connect("close-request", lambda _w: (self._select_folder(folder), False)[1])
        win.present()

    def _select_folder(self, folder: Path) -> None:
        self.load_games()
        for row in self.rows():
            if row.src.root == folder.resolve():
                self.games.select_row(row)

    # -- building --------------------------------------------------------------

    def start_builds(self, checked: bool) -> None:
        self.options.save(only_if_changed=True)
        rows = [r for r in self.rows() if r.check.get_active()] if checked else [self.current_row]
        rows = [r for r in rows if r is not None and r not in self.queue]
        if not rows:
            self.status.set_label("Nothing to build: check some games first" if checked else "Select a game")
            return
        if empty := [r for r in rows if isinstance(r.src, EmptyProject)]:
            names = "\n".join(f"• {r.src.root}" for r in empty)
            Gtk.AlertDialog(message="No GOG installers found", modal=True,
                            detail=f"Add the game's GOG installer files, or an installed Windows game's files, to:"
                                   f"\n{names}\n\n"
                                   "then press ⟳ to rescan and build again.").show(self)
            self.status.set_label("Build cancelled: no GOG installers")
            return
        existing = [r for r in rows if self.image_path(r).exists()]
        if not existing:
            self._enqueue(rows)
            return
        names = "\n".join(f"• {self.image_path(r).name}" for r in existing)
        dialog = Gtk.AlertDialog(
            message="Replace the existing image?" if len(existing) == 1 else "Replace the existing images?",
            detail=f"{names}\n\nKeeping skips the build and only writes the launch scripts that are turned on.",
            buttons=["Cancel", "Keep", "Replace"], cancel_button=0, default_button=2, modal=True)

        def done(d, result):
            try:
                choice = d.choose_finish(result)
            except GLib.Error:
                choice = 0
            if choice == 0:
                self.status.set_label("Build cancelled")
                return
            for r in existing:
                self.replace[r.src.root] = choice == 2
            self._enqueue(rows)

        dialog.choose(self, None, done)

    def _enqueue(self, rows: list[GameRow]) -> None:
        rows = [r for r in rows if r not in self.queue]
        for r in rows:
            r.status.set_label("queued")
        self.queue.extend(rows)
        if self.proc is None and self.queue:
            self.run_next()

    def run_next(self) -> None:
        if not self.queue:
            self.proc = None
            self.stop_btn.set_sensitive(False)
            self.refresh_statuses()
            return
        row = self.queue[0]
        source = f"steam:{row.src.game.appid}" if isinstance(row.src, SteamSource) else str(row.src.root)
        cmd = [sys.executable, "-m", "gog_flatimage", "build", source, "--installers", str(self.root),
               "--output", str(self.output_dir), "--work-dir", str(self.work_dir)]
        if self.keep_work.get_active():
            cmd.append("--keep-work")
        if self.reinstall.get_active():
            cmd.append("--reinstall")
        replace = self.replace.pop(row.src.root, None)
        if replace is not None:
            cmd.append("--replace" if replace else "--no-replace")
        pkg_parent = str(Path(__file__).resolve().parent.parent)
        env = dict(os.environ, PYTHONUNBUFFERED="1",
                   PYTHONPATH=os.pathsep.join(filter(None, [pkg_parent, os.environ.get("PYTHONPATH")])))
        self.log(f"\n━━ Building {row.src.id} ━━\n$ {' '.join(cmd)}\n")
        row.status.set_label("building…")
        self.status.set_label(f"Building {row.src.id} ({len(self.queue) - 1} more queued)")
        self.stop_btn.set_sensitive(True)
        # New session so Stop can take down the whole tree (FlatImage, Proton, installers).
        self.proc = subprocess.Popen(cmd, cwd=self.project_dir, env=env, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True, errors="replace",
                                     start_new_session=True)
        threading.Thread(target=self._pump, args=(self.proc, row), daemon=True).start()

    def _pump(self, proc: subprocess.Popen, row: GameRow) -> None:
        for line in proc.stdout:
            if not line.startswith("I::"):  # FlatImage's chatty info lines
                GLib.idle_add(self.log, line)
        rc = proc.wait()
        GLib.idle_add(self.on_build_done, row, rc)

    def on_build_done(self, row: GameRow, rc: int) -> bool:
        self._close_qr()
        if self.queue and self.queue[0] is row:
            self.queue.pop(0)
        if rc == 0:
            self.results.pop(row.src.root, None)
            self.log(f"✔ {row.src.id}: {self.image_path(row)}\n")
        else:
            self.results[row.src.root] = "stopped" if rc < 0 else "failed"
            self.log(f"✘ {row.src.id} exited with {rc}\n")
        self.status.set_label(f"{row.src.id}: {'done' if rc == 0 else 'failed'}")
        self.run_next()
        return False

    def stop(self) -> None:
        for r in self.queue[1:]:
            r.status.set_label("")
        self.queue = self.queue[:1]
        if self.proc and self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass

    def on_close(self, _win) -> bool:
        self.options.save(only_if_changed=True)
        self.stop()
        return False

    # -- log -------------------------------------------------------------------

    def _watch_qr(self, line: str) -> None:
        """Show DepotDownloader's sign-in QR code in its own window (it's too tall for the log)."""
        if "sign in with this QR code" in line:
            self._qr_lines = []
            return
        if "Success! Next time you can login" in line or "Logged in" in line:
            self._close_qr()
            return
        if self._qr_lines is None:
            return
        self._qr_lines.append(line.rstrip("\n"))
        drawn = [i for i, l in enumerate(self._qr_lines) if l.strip()]
        # The code is complete once it's followed by a few blank lines.
        if drawn and len(self._qr_lines) - 1 - drawn[-1] >= 3:
            self._show_qr("\n".join(self._qr_lines[drawn[0]:drawn[-1] + 1]))
            self._qr_lines = None

    def _show_qr(self, code: str) -> None:
        if self._qr_window is None:
            self._qr_window = Gtk.Window(title="Sign in to Steam", transient_for=self, resizable=False)
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=12, margin_bottom=12,
                          margin_start=12, margin_end=12)
            hint = Gtk.Label(label="Open the Steam app on your phone → Steam Guard → Scan a QR code.\n"
                                   "This is needed once to download a game's files with your account.",
                             wrap=True)
            self._qr_label = Gtk.Label()
            box.append(hint)
            box.append(self._qr_label)
            self._qr_window.set_child(box)
            self._qr_window.connect("close-request", lambda w: (setattr(self, "_qr_window", None), False)[1])
        self._qr_label.set_markup(f'<span font_family="monospace" size="x-small" line_height="0.8">'
                                  f"{GLib.markup_escape_text(code)}</span>")
        self._qr_window.present()

    def _close_qr(self) -> None:
        self._qr_lines = None
        if self._qr_window is not None:
            self._qr_window.close()
            self._qr_window = None

    def log(self, text: str) -> bool:
        self._watch_qr(text)
        buf = self.log_view.get_buffer()
        buf.insert(buf.get_end_iter(), text)
        if buf.get_line_count() > LOG_MAX_LINES:
            buf.delete(buf.get_start_iter(), buf.get_iter_at_line(buf.get_line_count() - LOG_MAX_LINES)[1])
        adj = self.log_scroll.get_vadjustment()
        if adj.get_value() + adj.get_page_size() >= adj.get_upper() - 50:
            GLib.idle_add(lambda: adj.set_value(adj.get_upper()) and False)
        return False


def run(root: Path) -> int:
    app = Gtk.Application(application_id=APP_ID, flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.connect("activate", lambda a: Window(a, root).present())
    return app.run([sys.argv[0]])
