"""The smaller windows: shortcuts, equalizer, network streams and folders."""

import json
import os

from gi.repository import Adw, GLib, Gtk

from . import files
from .equalizer import BANDS, CUSTOM, LIMIT, PRESETS
from .widgets import icon_button

SHORTCUTS = (
    ("Space", "Play or pause"),
    ("Left / Right", "Skip 5 seconds"),
    ("Up / Down", "Volume"),
    ("M", "Mute"),
    ("N / P", "Next or previous"),
    ("[ / ]", "Slower or faster"),
    ("F", "Full screen"),
    ("I", "Mini player"),
    ("B", "Library"),
    ("L", "Show the queue"),
    ("Ctrl + F", "Search the library"),
    ("Ctrl + O", "Open files"),
    ("Ctrl + U", "Open a network stream"),
    ("Ctrl + Q", "Quit"),
)
RECENT_STREAMS = 5


def _dialog(title, content, width, height=-1, icon=None):
    # A preferences page scrolls, so it needs a height to be fully visible.
    view = Adw.ToolbarView(content=content, css_classes=["neon-dialog"])
    header = Adw.HeaderBar()
    if icon is not None:
        heading = Gtk.Box(spacing=10)
        heading.append(Gtk.Image(icon_name=icon, css_classes=["heading-icon"]))
        heading.append(Gtk.Label(label=title, css_classes=["title-3"]))
        header.set_title_widget(heading)
    view.add_top_bar(header)
    return Adw.Dialog(
        title=title, child=view, content_width=width, content_height=height
    )


def show_shortcuts(window):
    group = Adw.PreferencesGroup()
    for keys, meaning in SHORTCUTS:
        row = Adw.ActionRow(title=meaning)
        row.add_suffix(Gtk.Label(label=keys, css_classes=["dim-label"]))
        group.add(row)
    page = Adw.PreferencesPage()
    page.add(group)
    _dialog("Keyboard Shortcuts", page, 420, 560).present(window)


def show_equalizer(window):
    equalizer = window.equalizer
    names = [*PRESETS, CUSTOM]
    switch = Adw.SwitchRow(title="Use the Equalizer", active=equalizer.enabled)
    preset = Adw.ComboRow(
        title="Preset",
        model=Gtk.StringList.new(names),
        selected=names.index(equalizer.preset),
    )
    group = Adw.PreferencesGroup()
    preset.add_css_class("preset")
    group.add(switch)
    group.add(preset)

    sliders = Gtk.Box(
        homogeneous=True, spacing=6, height_request=250, css_classes=["bands"]
    )
    scales = []
    for band, gain in zip(BANDS, equalizer.gains):
        name = f"{band // 1000}k" if band >= 1000 else str(band)
        scale = Gtk.Scale(
            orientation=Gtk.Orientation.VERTICAL,
            inverted=True,
            vexpand=True,
            halign=Gtk.Align.CENTER,
            tooltip_text=f"{name} Hz",
            adjustment=Gtk.Adjustment(
                lower=-LIMIT, upper=LIMIT, value=gain, step_increment=1, page_increment=3
            ),
        )
        scale.add_mark(0, Gtk.PositionType.LEFT, None)
        scale.update_property([Gtk.AccessibleProperty.LABEL], [f"{name} hertz"])
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        column.append(scale)
        column.append(Gtk.Label(label=name, css_classes=["caption", "band-name"]))
        sliders.append(column)
        scales.append(scale)

    state = {"busy": False, "timer": 0}

    def apply_soon():
        # Every change restarts mpv's filter, so wait until the slider rests.
        if state["timer"]:
            GLib.source_remove(state["timer"])
        state["timer"] = GLib.timeout_add(120, apply_now)

    def apply_now():
        state["timer"] = 0
        equalizer.apply()
        return GLib.SOURCE_REMOVE

    def on_switch(*_):
        equalizer.enabled = switch.get_active()
        sliders.set_sensitive(equalizer.enabled)
        preset.set_sensitive(equalizer.enabled)
        apply_soon()

    def on_preset(*_):
        name = names[preset.get_selected()]
        if state["busy"] or name == CUSTOM:
            return
        state["busy"] = True
        equalizer.gains = list(PRESETS[name])
        for scale, gain in zip(scales, equalizer.gains):
            scale.set_value(gain)
        state["busy"] = False
        apply_soon()

    def on_slider(*_):
        if state["busy"]:
            return
        state["busy"] = True
        equalizer.gains = [round(scale.get_value()) for scale in scales]
        preset.set_selected(names.index(equalizer.preset))
        state["busy"] = False
        apply_soon()

    def on_closed(*_):
        if state["timer"]:
            GLib.source_remove(state["timer"])
            apply_now()
        equalizer.save()

    switch.connect("notify::active", on_switch)
    preset.connect("notify::selected", on_preset)
    for scale in scales:
        scale.connect("value-changed", on_slider)
    sliders.set_sensitive(equalizer.enabled)
    preset.set_sensitive(equalizer.enabled)

    box = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=18,
        margin_top=6,
        margin_bottom=18,
        margin_start=18,
        margin_end=18,
    )
    box.append(group)
    box.append(sliders)
    dialog = _dialog("Equalizer", box, 540, icon="equalizer-symbolic")
    dialog.connect("closed", on_closed)
    dialog.present(window)


def show_open_stream(window):
    try:
        recent = json.loads(window.store.get("streams", "[]"))
    except ValueError:
        recent = []
    entry = Adw.EntryRow(title="Address", show_apply_button=False)
    entry.set_input_purpose(Gtk.InputPurpose.URL)
    button = Gtk.Button(
        label="Play",
        halign=Gtk.Align.CENTER,
        sensitive=False,
        css_classes=["pill", "suggested-action"],
    )
    group = Adw.PreferencesGroup(
        description="Internet radio, or a direct link to a video or song"
    )
    group.add(entry)
    page = Adw.PreferencesPage()
    page.add(group)
    dialog = _dialog("Open Network Stream", page, 480, 440 if recent else 270)

    def play(address):
        address = address.strip()
        if not files.is_stream(address):
            return
        kept = [address, *(a for a in recent if a != address)][:RECENT_STREAMS]
        window.store.set("streams", json.dumps(kept))
        dialog.close()
        window.toast("Connecting…")
        window.open_paths([address])

    entry.connect(
        "changed", lambda *_: button.set_sensitive(files.is_stream(entry.get_text().strip()))
    )
    entry.connect("entry-activated", lambda *_: play(entry.get_text()))
    button.connect("clicked", lambda *_: play(entry.get_text()))
    if recent:
        earlier = Adw.PreferencesGroup(title="Recent")
        for address in recent:
            row = Adw.ActionRow(
                title=GLib.markup_escape_text(address), title_lines=1, activatable=True
            )
            row.connect("activated", lambda _row, a=address: play(a))
            earlier.add(row)
        page.add(earlier)
    actions = Adw.PreferencesGroup()
    actions.add(button)
    page.add(actions)
    dialog.present(window)
    entry.grab_focus()


def show_library_folders(window):
    page = Adw.PreferencesPage()
    dialog = _dialog("Library Folders", page, 480, 400)
    shown = []

    def refresh():
        for group in shown:
            page.remove(group)
        shown.clear()
        group = Adw.PreferencesGroup(
            description="Videos and music in these folders appear in your library"
        )
        for folder in window.library.folders:
            row = Adw.ActionRow(
                title=GLib.markup_escape_text(os.path.basename(folder) or folder),
                subtitle=GLib.markup_escape_text(folder),
            )
            row.add_suffix(
                icon_button(
                    "window-close-symbolic",
                    "Remove from the library (keeps the files)",
                    lambda f=folder: change(
                        [x for x in window.library.folders if x != f]
                    ),
                )
            )
            group.add(row)
        add = Adw.ButtonRow(title="Add Folder…", start_icon_name="list-add-symbolic")
        add.connect("activated", lambda *_: choose())
        group.add(add)
        page.add(group)
        shown.append(group)

    def change(folders):
        window.library.set_folders(folders)
        refresh()

    def choose():
        def done(chooser, result):
            try:
                folder = chooser.select_folder_finish(result).get_path()
            except GLib.Error:
                return  # cancelled
            if folder and folder not in window.library.folders:
                change([*window.library.folders, folder])

        Gtk.FileDialog(title="Add Folder").select_folder(window, None, done)

    refresh()
    dialog.present(window)
