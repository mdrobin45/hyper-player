"""The main window: library, video or music view, controls and the queue."""

import os
import shutil

from gi.repository import Adw, Gdk, Gio, GLib, Graphene, Gtk, Pango

from . import APP_NAME, dialogs, files
from .engine import Engine, VideoArea
from .equalizer import Equalizer
from .library_page import LibraryPage
from .mpris import MediaControls
from .playlist import Playlist
from .spectrum import CoverFrame, Spectrum, animations_enabled
from .thumbnails import SeekPreview
from .widgets import icon_button

HIDE_CONTROLS_AFTER = 2500  # milliseconds
SAVE_POSITION_EVERY = 10  # seconds
SMALLEST_COVER, LARGEST_COVER = 150, 320
AROUND_COVER = 410  # height of everything above and below the cover
BARS_EVERY = 50  # milliseconds between moves of the bars around the cover
SUBTITLES_LOW = 100  # percent of the height, at the bottom edge
SUBTITLES_RAISED = 82  # clear of the controls
SPEEDS = (0.5, 0.75, 1.0, 1.25, 1.5, 2.0)
REPEAT_LOOK = {
    "off": ("media-playlist-repeat-symbolic", "Repeat: off"),
    "all": ("media-playlist-repeat-symbolic", "Repeat: all"),
    "one": ("media-playlist-repeat-song-symbolic", "Repeat: this one"),
}
MINI_VIDEO_WIDTH = 420
MINI_MUSIC_SIZE = (420, 210)
MINI_COVER_SIZE = 64
PREVIEW_WIDTH, PREVIEW_HEIGHT = 176, 99
PREVIEW_STEPS = 200  # pictures along the whole seek bar


class PlayerWindow(Adw.ApplicationWindow):
    def __init__(self, app, store):
        super().__init__(
            application=app,
            title=APP_NAME,
            default_width=1100,
            default_height=720,
            width_request=420,
            height_request=500,
        )
        self.add_css_class("player")
        self.store = store
        self.playlist = Playlist()
        self.engine = Engine(volume=store.get("volume", 80.0))
        self.equalizer = Equalizer(self.engine, store)
        self.mode = "empty"  # what is playing: "empty", "video" or "music"
        self.browsing = False  # the library is open while something plays
        self.mini = False
        self._size_before_mini = None
        self._wanted_size = None
        self._previews = SeekPreview()
        self._preview_key = None
        self._failures = 0
        self._hide_timer = 0
        self._inhibit_cookie = 0
        self._pointer = None
        self._updating = False  # widgets are being set from engine values
        self.cover_path = None
        self._cover_wanted = False
        self._cover_count = 0
        # In the cache, not /tmp: a Snap's /tmp is private, and the desktop's
        # media controls have to read the cover too.
        self._cover_folder = os.path.join(
            GLib.get_user_cache_dir(), "hyper-player", "covers"
        )
        self._clear_covers()
        self._spectrum = Spectrum(
            os.path.join(GLib.get_user_cache_dir(), "hyper-player", "spectrum")
        )
        self._bars_timer = 0

        self._load_css()
        self._add_actions()
        self._build()
        self._connect_input()

        self.engine.connect("changed", self._on_engine_changed)
        self.engine.connect("loaded", self._on_loaded)
        self.engine.connect("finished", self._on_finished)
        self.connect("close-request", self._on_close)
        self.media = MediaControls(self, app.get_dbus_connection())
        self._save_timer = GLib.timeout_add_seconds(
            SAVE_POSITION_EVERY, self._save_position
        )
        self._set_mode("empty")

    # Building the interface

    def _load_css(self):
        provider = Gtk.CssProvider()
        provider.load_from_path(os.path.join(os.path.dirname(__file__), "style.css"))
        Gtk.StyleContext.add_provider_for_display(
            self.get_display(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        Gtk.IconTheme.get_for_display(self.get_display()).add_search_path(
            os.path.join(os.path.dirname(__file__), "icons")
        )

    def _add_actions(self):
        for name, callback in (
            ("open", self.choose_files),
            ("open-folder", self.choose_folder),
            ("add-subtitle", self.choose_subtitle),
            ("open-stream", lambda: dialogs.show_open_stream(self)),
            ("equalizer", lambda: dialogs.show_equalizer(self)),
            ("library-folders", lambda: dialogs.show_library_folders(self)),
            ("rescan", lambda: self.library.scan()),
            ("search", self.search_library),
            ("mini", self.toggle_mini),
            ("shortcuts", lambda: dialogs.show_shortcuts(self)),
        ):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda _a, _p, run=callback: run())
            self.add_action(action)
        for name, keys in (
            ("open", "<Control>o"),
            ("open-stream", "<Control>u"),
            ("search", "<Control>f"),
        ):
            self.get_application().set_accels_for_action(f"win.{name}", [keys])

        self._choices = {}
        for name, prop in (("subtitle", "sid"), ("audio", "aid"), ("speed", "speed")):
            action = Gio.SimpleAction.new_stateful(
                name, GLib.VariantType.new("s"), GLib.Variant("s", "")
            )
            action.connect("activate", self._on_choice, prop)
            self.add_action(action)
            self._choices[name] = action

    def _build(self):
        self.video = VideoArea(self.engine)
        self.video.add_css_class("video-surface")
        self.library = LibraryPage(self)
        self.pages = Gtk.Stack(
            transition_type=Gtk.StackTransitionType.CROSSFADE,
            hhomogeneous=False,  # the mini player is smaller than the library
            vhomogeneous=False,
        )
        self.pages.add_named(self.library, "library")
        self.pages.add_named(self._build_music_page(), "music")
        self.library.tabs.connect("notify::visible-child-name", lambda *_: self._show_tone())
        self.backdrop = Adw.Bin(child=self.pages, css_classes=["backdrop"])
        stage = Gtk.Overlay(child=self.video)
        stage.add_overlay(self.backdrop)
        stage.add_overlay(self._build_preview())

        self.header = self._build_header()
        self.controls = self._build_controls()
        # The background continues behind the bars, but the pages stay between them.
        self.view = Adw.ToolbarView(
            content=stage,
            extend_content_to_top_edge=True,
            extend_content_to_bottom_edge=True,
        )
        for bar in ("top-bar-height", "bottom-bar-height"):
            # Announced in the middle of the layout, where margins must not change.
            self.view.connect(f"notify::{bar}", lambda *_: GLib.idle_add(self._fit_pages))
        self.view.add_top_bar(self.header)
        self.view.add_bottom_bar(self.controls)

        self.split = Adw.OverlaySplitView(
            content=self.view,
            sidebar=self._build_queue(),
            sidebar_position=Gtk.PackType.END,
            show_sidebar=False,
            pin_sidebar=True,  # resizing the window must not open or close it
            min_sidebar_width=320,
            max_sidebar_width=360,
        )
        self.split.bind_property(
            "show-sidebar",
            self.queue_button,
            "active",
            2 | 1,  # bidirectional, sync on create
        )
        self.toasts = Adw.ToastOverlay(child=self.split)
        self.set_content(self.toasts)

        narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 700sp"))
        narrow.add_setter(self.split, "collapsed", True)
        narrow.add_setter(self.volume, "visible", False)
        self.add_breakpoint(narrow)

    def _build_header(self):
        header = Adw.HeaderBar()
        self.title = Adw.WindowTitle(title=APP_NAME)
        self.badge = Gtk.Image(
            icon_name="media-playback-start-symbolic",
            valign=Gtk.Align.CENTER,
            css_classes=["app-badge"],
        )
        title = Gtk.Box()
        title.append(self.badge)
        title.append(self.title)
        header.set_title_widget(title)
        self.library_button = icon_button(
            "view-app-grid-symbolic", "Library (B)", self.toggle_library, Gtk.ToggleButton
        )
        self.open_button = icon_button(
            "document-open-symbolic", "Open files (Ctrl+O)", self.choose_files
        )
        header.pack_start(self.library_button)
        header.pack_start(self.open_button)
        menu = Gio.Menu()
        opening, library, sound = Gio.Menu(), Gio.Menu(), Gio.Menu()
        opening.append("Open Folder…", "win.open-folder")
        opening.append("Open Network Stream…", "win.open-stream")
        library.append("Library Folders…", "win.library-folders")
        library.append("Look for New Files", "win.rescan")
        sound.append("Equalizer…", "win.equalizer")
        sound.append("Mini Player", "win.mini")
        for section in (opening, library, sound):
            menu.append_section(None, section)
        menu.append("Keyboard Shortcuts", "win.shortcuts")
        menu.append(f"About {APP_NAME}", "app.about")
        self.menu_button = Gtk.MenuButton(
            icon_name="open-menu-symbolic",
            menu_model=menu,
            primary=True,
            tooltip_text="Main menu",
        )
        header.pack_end(self.menu_button)
        return header

    def _build_music_page(self):
        self.cover = Gtk.Picture(
            content_fit=Gtk.ContentFit.COVER,
            width_request=SMALLEST_COVER,
            height_request=SMALLEST_COVER,
        )
        self.cover_icon = Gtk.Image(
            icon_name="audio-x-generic-symbolic", pixel_size=SMALLEST_COVER // 2
        )
        self.cover_stack = Gtk.Stack(
            halign=Gtk.Align.CENTER,
            overflow=Gtk.Overflow.HIDDEN,
        )
        self.cover_stack.add_css_class("cover")
        self.cover_stack.add_named(self.cover_icon, "none")
        # Without the clamp, a large image would grow past the window.
        self.cover_clamp = Adw.Clamp(child=self.cover, maximum_size=SMALLEST_COVER)
        self.cover_stack.add_named(self.cover_clamp, "cover")

        def label(*styles):
            result = Gtk.Label(
                ellipsize=Pango.EllipsizeMode.END,
                justify=Gtk.Justification.CENTER,
                max_width_chars=40,
            )
            for style in styles:
                result.add_css_class(style)
            return result

        self.song = label("song")
        self.artist = label("artist")
        self.genre = label("genre", "caption")
        self.genre.set_halign(Gtk.Align.CENTER)
        self.genre.set_margin_top(6)
        self.cover_frame = CoverFrame(
            child=self.cover_stack, halign=Gtk.Align.CENTER, margin_bottom=20
        )
        box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=12,
            valign=Gtk.Align.CENTER,
            margin_start=24,
            margin_end=24,
        )
        names = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=6, valign=Gtk.Align.CENTER
        )
        names.append(self.song)
        names.append(self.artist)
        names.append(self.genre)
        box.append(self.cover_frame)
        box.append(names)
        self.music_box = box
        page = Adw.Bin(child=box)
        page.add_css_class("music-page")
        return page

    def _build_controls(self):
        self.elapsed = Gtk.Label(label="0:00", width_chars=7)
        self.total = Gtk.Label(label="0:00", width_chars=7)
        for label in (self.elapsed, self.total):
            label.add_css_class("numeric")
            label.add_css_class("time")
        self.seek = Gtk.Scale(
            hexpand=True,
            adjustment=Gtk.Adjustment(upper=1, step_increment=5, page_increment=30),
        )
        self.seek.connect("change-value", self._on_seek)
        self.seek.update_property([Gtk.AccessibleProperty.LABEL], ["Position"])
        hover = Gtk.EventControllerMotion()
        hover.connect("motion", lambda _c, x, _y: self._show_preview(x))
        hover.connect("leave", lambda *_: self._hide_preview())
        self.seek.add_controller(hover)
        timeline = Gtk.Box()
        for child in (self.elapsed, self.seek, self.total):
            timeline.append(child)

        self.shuffle_button = icon_button(
            "media-playlist-shuffle-symbolic",
            "Shuffle",
            lambda: self.set_shuffle(self.shuffle_button.get_active()),
            Gtk.ToggleButton,
        )
        self.play_button = icon_button(
            "media-playback-start-symbolic", "Play (Space)", self.toggle_play
        )
        self.play_button.remove_css_class("flat")
        for style in ("circular", "suggested-action", "play-button"):
            self.play_button.add_css_class(style)
        self.repeat_button = icon_button(
            REPEAT_LOOK["off"][0], REPEAT_LOOK["off"][1], self.cycle_repeat
        )
        self.repeat_button.add_css_class("dim-label")
        middle = Gtk.Box(spacing=6)
        for child in (
            self.shuffle_button,
            icon_button("media-skip-backward-symbolic", "Previous (P)", self.previous),
            self.play_button,
            icon_button("media-skip-forward-symbolic", "Next (N)", self.next),
            self.repeat_button,
        ):
            middle.append(child)

        self.volume = Gtk.Scale(
            width_request=110,
            valign=Gtk.Align.CENTER,
            adjustment=Gtk.Adjustment(upper=100, step_increment=5, page_increment=10),
        )
        self.volume.connect("value-changed", self._on_volume)
        self.volume.update_property([Gtk.AccessibleProperty.LABEL], ["Volume"])
        self.mute_button = icon_button(
            "audio-volume-high-symbolic", "Mute (M)", self.toggle_mute
        )
        left = self.left_controls = Gtk.Box()
        left.append(self.mute_button)
        left.append(self.volume)

        self.tracks_button = Gtk.MenuButton(
            icon_name="media-view-subtitles-symbolic",
            tooltip_text="Subtitles, audio and speed",
            valign=Gtk.Align.CENTER,
            direction=Gtk.ArrowType.UP,
        )
        self.tracks_button.add_css_class("flat")
        self.queue_button = icon_button(
            "view-list-symbolic", "Queue (L)", lambda: None, Gtk.ToggleButton
        )
        self.fullscreen_button = icon_button(
            "view-fullscreen-symbolic", "Full screen (F)", self.toggle_fullscreen
        )
        self.mini_button = icon_button(
            "mini-player-symbolic", "Mini player (I)", self.toggle_mini
        )
        right = Gtk.Box()
        for child in (
            self.tracks_button,
            self.queue_button,
            self.mini_button,
            self.fullscreen_button,
        ):
            right.append(child)

        controls = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        controls.add_css_class("player-controls")
        controls.append(timeline)
        controls.append(
            Gtk.CenterBox(
                start_widget=left,
                center_widget=middle,
                end_widget=right,
                css_classes=["control-row"],
            )
        )
        return controls

    def _build_queue(self):
        self.queue = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.queue.add_css_class("queue")
        self.queue.set_placeholder(
            Gtk.Label(label="Nothing queued yet", margin_top=48, css_classes=["dim-label"])
        )
        self.queue.connect("row-activated", lambda _l, row: self.play(row.get_index()))
        self.queue_title = Gtk.Label(
            label="Queue", xalign=0, hexpand=True, css_classes=["queue-title"]
        )
        add = icon_button("list-add-symbolic", "Add files", self.choose_files)
        add.add_css_class("add")
        header = Gtk.Box(spacing=8, css_classes=["queue-header"])
        header.append(Gtk.Image(icon_name="view-list-symbolic"))
        header.append(self.queue_title)
        header.append(add)
        header.append(
            icon_button("edit-clear-all-symbolic", "Clear the queue", self.clear_queue)
        )
        view = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=self.queue, vexpand=True))
        view.add_top_bar(Adw.HeaderBar(title_widget=Gtk.Box()))
        view.add_top_bar(header)
        return view

    def _connect_input(self):
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._on_key)
        self.add_controller(keys)

        motion = Gtk.EventControllerMotion(
            propagation_phase=Gtk.PropagationPhase.CAPTURE
        )
        motion.connect("motion", self._on_motion)
        self.add_controller(motion)

        clicks = Gtk.GestureClick()
        clicks.connect(
            "pressed", lambda _g, count, *_: count == 2 and self.toggle_fullscreen()
        )
        self.video.add_controller(clicks)

        drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop.connect("drop", self._on_drop)
        self.add_controller(drop)
        self.connect("realize", self._watch_height)
        self.connect("notify::fullscreened", self._on_fullscreened)
        self.connect("notify::suspended", lambda *_: self._apply_size(10))
        self.connect("notify::suspended", lambda *_: self._move_bars_soon())

    # Opening

    def open_paths(self, paths, show_queue=True):
        subtitles = [p for p in paths if files.is_subtitle(p)]
        media = files.expand([p for p in paths if not files.is_subtitle(p)])
        if media:
            first = self.playlist.add(media)
            for path in media:
                self.queue.append(self._queue_row(path))
            hidden = self.is_fullscreen() or self.mini or not show_queue
            if len(self.playlist) > 1 and not hidden:
                self.split.set_show_sidebar(not self.split.get_collapsed())
            self._failures = 0
            self.browsing = False
            self.play(first)
        elif subtitles and self.mode == "video":
            for path in subtitles:
                self.engine.add_subtitle(path)
        elif paths:
            self.toast("No videos or music found there")

    def play_video(self, path):
        """From the library: add it to the queue, or go to it if it is there."""
        if path in self.playlist.items:
            self.browsing = False
            self.play(self.playlist.items.index(path))
        else:
            self.open_paths([path], show_queue=False)

    def play_songs(self, paths, position, shuffled):
        """From the library: replace the queue, and keep the library open."""
        self._save_position()
        self.playlist.clear()
        self.queue.remove_all()
        self.playlist.add(paths)
        for path in paths:
            self.queue.append(self._queue_row(path))
        self._failures = 0
        self.browsing = True
        self.playlist.select(position)
        # Set even if it is on already: this mixes the new songs.
        self.set_shuffle(shuffled or self.playlist.shuffle)
        self._play_current()

    def _dialog(self, title, patterns=None):
        dialog = Gtk.FileDialog(title=title)
        if patterns:
            kinds = Gtk.FileFilter(name=title)
            for suffix in sorted(patterns):
                kinds.add_suffix(suffix)
            everything = Gtk.FileFilter(name="All files")
            everything.add_pattern("*")
            filters = Gio.ListStore.new(Gtk.FileFilter)
            filters.append(kinds)
            filters.append(everything)
            dialog.set_filters(filters)
        return dialog

    def choose_files(self):
        def done(dialog, result):
            try:
                chosen = dialog.open_multiple_finish(result)
            except GLib.Error:
                return  # cancelled
            self.open_paths([f.get_path() or f.get_uri() for f in chosen])

        self._dialog(
            "Videos and music", files.VIDEO_EXTENSIONS | files.AUDIO_EXTENSIONS
        ).open_multiple(self, None, done)

    def choose_folder(self):
        def done(dialog, result):
            try:
                folder = dialog.select_folder_finish(result)
            except GLib.Error:
                return
            self.open_paths([folder.get_path()])

        self._dialog("Open Folder").select_folder(self, None, done)

    def choose_subtitle(self):
        def done(dialog, result):
            try:
                chosen = dialog.open_finish(result)
            except GLib.Error:
                return
            self.engine.add_subtitle(chosen.get_path())

        self._dialog("Subtitles", files.SUBTITLE_EXTENSIONS).open(self, None, done)

    def _on_drop(self, _target, dropped, _x, _y):
        self.open_paths([f.get_path() or f.get_uri() for f in dropped.get_files()])
        return True

    # Queue

    def _queue_row(self, path):
        icon = "audio-x-generic-symbolic" if files.is_audio(path) else "video-x-generic-symbolic"
        box = Gtk.Box(spacing=10)
        box.append(Gtk.Image(icon_name=icon, valign=Gtk.Align.CENTER, css_classes=["tile"]))
        box.append(
            Gtk.Label(
                label=self.library.titles.get(path) or files.display_name(path),
                tooltip_text=path,
                ellipsize=Pango.EllipsizeMode.END,
                xalign=0,
                hexpand=True,
            )
        )
        row = Gtk.ListBoxRow(child=box)
        length = self.library.lengths.get(path)
        row.length = Gtk.Label(
            label=files.format_time(length) if length else "",
            css_classes=["numeric", "caption", "dim-label"],
        )
        row.playing = Gtk.Image(
            icon_name="playing-symbolic", visible=False, css_classes=["playing"]
        )
        box.append(row.length)
        box.append(row.playing)
        box.append(
            icon_button(
                "window-close-symbolic",
                "Remove from the queue",
                lambda: self.remove(row.get_index()),
            )
        )
        return row

    def _mark_current(self):
        position = 0
        while (row := self.queue.get_row_at_index(position)) is not None:
            current = position == self.playlist.index
            if current:
                row.add_css_class("current-item")
            else:
                row.remove_css_class("current-item")
            row.playing.set_visible(current)
            position += 1
        self.queue_title.set_label(f"Queue ({position})" if position else "Queue")
        self.media.sync()

    def remove(self, position):
        if position == self.playlist.index:
            self._save_position()
        self.queue.remove(self.queue.get_row_at_index(position))
        if self.playlist.remove(position):
            if self.playlist.next() is not None:
                self._play_current()
            else:
                self._stop()
        self._mark_current()

    def clear_queue(self):
        self._save_position()
        self.playlist.clear()
        self.queue.remove_all()
        self._stop()
        self._mark_current()

    # Playback

    def play(self, position):
        self._save_position()
        self.playlist.select(position)
        self._play_current()

    def _play_current(self):
        path = self.playlist.current
        start = self.store.position(path)
        self.cover_path = None
        self._cover_wanted = False
        self._spectrum.close()
        self._mark_current()
        self.engine.load(path, start)
        if start:
            toast = Adw.Toast(
                title=f"Resumed at {files.format_time(start)}", button_label="Start Over"
            )
            toast.connect("button-clicked", lambda *_: self.engine.seek(0))
            self.toasts.add_toast(toast)

    def stop(self):
        self._save_position()
        self._stop()

    def _stop(self):
        self.engine.stop()
        self._spectrum.close()
        self._set_mode("empty")

    def toggle_play(self):
        if self.browsing and self.mode == "video" and not self.engine.playing:
            self.browsing = False
            self._update_page()
        if not self.engine.idle:
            self.engine.toggle_pause()
        elif self.playlist.current is not None:
            self._play_current()
        elif len(self.playlist):
            self.play(0)
        else:
            self.choose_files()

    def next(self):
        self._save_position()
        if self.playlist.next() is not None:
            self._play_current()

    def previous(self):
        # Like most players: go back to the start first, then to the one before.
        if (self.engine.values["time-pos"] or 0) > 5:
            self.engine.seek(0)
            return
        self._save_position()
        if self.playlist.previous() is not None:
            self._play_current()

    def _on_loaded(self, *_):
        self._failures = 0
        if self.engine.has_video:
            self.browsing = False
        self._set_mode("video" if self.engine.has_video else "music")
        self.cover_stack.set_visible_child_name("none")
        path = self.playlist.current
        if self.mode == "music" and not files.is_stream(path):
            self._spectrum.open(path)
            self._move_bars_soon()
        self._cover_wanted = True
        self._look_for_cover()

    def _look_for_cover(self):
        """Pictures next to the song are found a moment after it has loaded."""
        if self._cover_wanted and self.mode == "music" and self.engine.has_cover:
            self._cover_wanted = False
            GLib.timeout_add(150, self._load_cover, self.playlist.current, 10)

    def _load_cover(self, path, attempts):
        """Ask mpv for the cover image; it needs a moment to decode it."""
        if self.engine.mpv is None or self.playlist.current != path:
            return GLib.SOURCE_REMOVE
        # A new name each time, because the desktop remembers images by name.
        self._cover_count += 1
        target = os.path.join(self._cover_folder, f"{self._cover_count}.png")
        try:
            self._clear_covers()
            os.makedirs(self._cover_folder, exist_ok=True)
            self.engine.save_cover(target)
            self.cover.set_paintable(Gdk.Texture.new_from_filename(target))
        except (SystemError, OSError, GLib.Error):
            if attempts > 1:
                GLib.timeout_add(150, self._load_cover, path, attempts - 1)
            return GLib.SOURCE_REMOVE
        self.cover_stack.set_visible_child_name("cover")
        self.cover_path = target
        self.media.sync()
        return GLib.SOURCE_REMOVE

    def _clear_covers(self):
        shutil.rmtree(self._cover_folder, ignore_errors=True)

    def _on_finished(self, _engine, failed):
        path = self.playlist.current
        if path is None:
            return
        if failed:
            self._failures += 1
            self.toast(f"Couldn’t play “{files.display_name(path)}”")
        else:
            self.store.forget_position(path)
        if self._failures < max(1, len(self.playlist)) and (
            self.playlist.next(automatic=not failed) is not None
        ):
            self._play_current()
        else:
            self._set_mode("empty")

    def _save_position(self):
        if self.mode == "video" and not self.engine.idle:
            self.store.save_position(
                self.playlist.current,
                self.engine.values["time-pos"],
                self.engine.values["duration"],
            )
        return GLib.SOURCE_CONTINUE

    # Reacting to the engine

    def _on_engine_changed(self, engine, name):
        value = engine.values[name]
        self._updating = True
        if name == "time-pos":
            self.elapsed.set_label(files.format_time(value))
            self.seek.set_value(value or 0)
        elif name == "duration":
            self.seek.set_range(0, value or 1)
            row = self.queue.get_row_at_index(self.playlist.index)
            if value and row is not None:
                row.length.set_label(files.format_time(value))
            self._show_length()
        elif name in ("pause", "idle-active"):
            self._show_play_state()
        elif name == "seekable":
            self._show_length()
        elif name in ("volume", "mute"):
            self._show_volume()
        elif name in ("media-title", "metadata"):
            self._show_title()
        elif name in ("track-list", "speed"):
            self._show_tracks()
            self._look_for_cover()
        self._updating = False

    def _show_play_state(self):
        playing = self.engine.playing
        self.play_button.set_icon_name(
            "media-playback-pause-symbolic" if playing else "media-playback-start-symbolic"
        )
        self.play_button.set_tooltip_text("Pause (Space)" if playing else "Play (Space)")
        self._show_length()
        self._move_bars_soon()
        self._keep_awake(playing and self.mode == "video")
        self._show_controls()

    def _keep_awake(self, keep_awake):
        app = self.get_application()
        if keep_awake and not self._inhibit_cookie:
            self._inhibit_cookie = app.inhibit(
                self, Gtk.ApplicationInhibitFlags.IDLE, "Playing a video"
            )
        elif not keep_awake and self._inhibit_cookie:
            app.uninhibit(self._inhibit_cookie)
            self._inhibit_cookie = 0

    def _show_length(self):
        live = self.engine.live
        self.total.set_label(
            "Live" if live else files.format_time(self.engine.values["duration"])
        )
        self.seek.set_sensitive(not live and not self.engine.idle)

    def _show_volume(self):
        level = self.engine.values["volume"] or 0
        self.volume.set_value(level)
        if self.engine.values["mute"] or level == 0:
            name = "muted"
        else:
            name = "low" if level < 34 else "medium" if level < 67 else "high"
        self.mute_button.set_icon_name(f"audio-volume-{name}-symbolic")

    @property
    def track_title(self):
        path = self.playlist.current
        if files.is_stream(path):
            # Radio stations send the current song as "icy-title".
            return self.engine.tag("icy-title") or self.engine.values["media-title"] or path
        return self.engine.tag("title") or files.display_name(path)

    def _show_title(self):
        path = self.playlist.current
        if path is None or self.mode == "empty":
            self.badge.set_visible(True)
            self.title.set_title(APP_NAME)
            self.title.set_subtitle("")
            return
        title = self.track_title
        artist = self.engine.tag("artist")
        detail = " — ".join(filter(None, (artist, self.engine.tag("album"))))
        self.badge.set_visible(False)
        self.title.set_title(title)
        self.title.set_subtitle(artist if self.mode == "music" else "")
        self.song.set_label(title)
        self.artist.set_label(detail)
        self.artist.set_visible(bool(detail))
        genre = self.engine.tag("genre")
        self.genre.set_label(genre)
        self.genre.set_visible(bool(genre) and not self.mini)

    def _show_tracks(self):
        menu = Gio.Menu()
        for name, kind, heading in (
            ("subtitle", "sub", "Subtitles"),
            ("audio", "audio", "Audio"),
        ):
            section = Gio.Menu()
            tracks = self.engine.tracks(kind)
            if kind == "sub":
                section.append("Off", "win.subtitle::no")
            for track in tracks:
                parts = (track.get("title"), (track.get("lang") or "").upper())
                label = " · ".join(filter(None, parts)) or f"Track {track['id']}"
                section.append(label, f"win.{name}::{track['id']}")
            if kind == "sub":
                section.append("Add Subtitle File…", "win.add-subtitle")
            selected = next((str(t["id"]) for t in tracks if t.get("selected")), "no")
            self._choices[name].set_state(GLib.Variant("s", selected))
            if (kind == "sub" and self.mode == "video") or len(tracks) > 1:
                menu.append_section(heading, section)
        speeds = Gio.Menu()
        for speed in SPEEDS:
            speeds.append("Normal" if speed == 1 else f"{speed:g}×", f"win.speed::{speed:g}")
        menu.append_section("Speed", speeds)
        self._choices["speed"].set_state(
            GLib.Variant("s", f"{self.engine.values['speed'] or 1:g}")
        )
        self.tracks_button.set_menu_model(menu)

    def _set_mode(self, mode):
        self.mode = mode
        if mode == "empty":
            self.browsing = False
            self.set_mini(False)
            if self.is_fullscreen():
                self.unfullscreen()
        elif self.mini:
            self._fit_mini()
        self._hide_preview()
        self._update_page()
        self._show_title()
        self._show_tracks()
        self._show_play_state()

    @property
    def page(self):
        """What the window shows: "library", "video" or "music"."""
        return "library" if self.browsing or self.mode == "empty" else self.mode

    def _update_page(self):
        video = self.page == "video"
        if self.page == "library" and self.pages.get_visible_child_name() != "library":
            self.library.refresh_unfinished()
        self.backdrop.set_visible(not video)
        if not video:
            self.pages.set_visible_child_name(self.page)
        if self.page == "music":
            self.backdrop.add_css_class("music")
        else:
            self.backdrop.remove_css_class("music")
        self._fit_pages()
        self._show_tone()
        self._move_bars_soon()
        # Otherwise the hidden search box would keep catching the shortcut keys.
        self.set_focus(None)
        self.library_button.set_active(self.page == "library")
        self.library_button.set_sensitive(self.mode != "empty")
        for bar in (self.header, self.controls):
            if video:
                bar.add_css_class("over-video")
            else:
                bar.remove_css_class("over-video")
        self._show_controls()

    def _fit_pages(self):
        """Keep the library and music screens between the two bars."""
        if self.page != "video":  # there the bars slide in and out
            self.pages.set_margin_top(self.view.get_top_bar_height())
            self.pages.set_margin_bottom(self.view.get_bottom_bar_height())
        return GLib.SOURCE_REMOVE

    def _show_tone(self):
        """Orange for videos, violet for music; what plays decides."""
        videos = self.library.tabs.get_visible_child_name() == "videos"
        if self.mode == "video" or (self.mode == "empty" and videos):
            self.add_css_class("warm")
        else:
            self.remove_css_class("warm")

    # The bars around the cover

    def _move_bars_soon(self):
        if not self._bars_timer:
            self._bars_timer = GLib.timeout_add(BARS_EVERY, self._move_bars)

    def _move_bars(self):
        seen = self.page == "music" and not self.mini and not self.is_suspended()
        playing = seen and self.engine.playing and animations_enabled()
        levels = self._spectrum.levels(self.engine.values["time-pos"]) if playing else None
        if seen and (self.cover_frame.move(levels) or playing):
            return GLib.SOURCE_CONTINUE
        self._bars_timer = 0
        return GLib.SOURCE_REMOVE

    def toggle_library(self):
        if self.mode == "empty":
            self.library_button.set_active(True)
            return
        self.browsing = not self.browsing
        if self.browsing:
            self._save_position()
            if self.mode == "video" and self.engine.playing:
                self.engine.toggle_pause()
            self.set_mini(False)
            if self.is_fullscreen():
                self.unfullscreen()
            self.library.refresh_unfinished()
        self._update_page()

    def search_library(self):
        if self.page != "library":
            self.toggle_library()
        self.library.start_search()

    # Mini player

    def toggle_mini(self):
        if self.mini or self.mode != "empty":
            self.set_mini(not self.mini)

    def set_mini(self, mini):
        if mini == self.mini:
            return
        self.mini = mini
        if mini:
            self.browsing = False
            self.split.set_show_sidebar(False)
            if self.is_fullscreen():
                self.unfullscreen()
            if self.is_maximized():
                self.unmaximize()
            self._size_before_mini = self.get_default_size()
            self.add_css_class("mini")
            self.set_size_request(280, 180)
            self._update_page()
        else:
            self.remove_css_class("mini")
        for widget in (
            self.library_button,
            self.open_button,
            self.menu_button,
            self.left_controls,
            self.shuffle_button,
            self.repeat_button,
            self.tracks_button,
            self.queue_button,
            self.fullscreen_button,
        ):
            widget.set_visible(not mini)
        self._fit_cover()
        self.cover_frame.shown = not mini
        self.cover_frame.set_margin_bottom(0 if mini else 20)
        self._show_title()
        self._move_bars_soon()
        self.music_box.set_orientation(
            Gtk.Orientation.HORIZONTAL if mini else Gtk.Orientation.VERTICAL
        )
        self.mini_button.set_tooltip_text("Full player (I)" if mini else "Mini player (I)")
        if mini:
            self._fit_mini()
            if not self.store.get("mini-tip-shown", 0):
                self.store.set("mini-tip-shown", 1)
                self.toast("Right-click the top bar for “Always on Top”", 4)
        else:
            self.set_size_request(420, 500)
            self._resize(tuple(self._size_before_mini))

    def _watch_height(self, *_):
        # The surface changes before the window does, so wait until it has.
        self.get_surface().connect(
            "notify::height", lambda *_: GLib.idle_add(self._fit_cover)
        )

    def _fit_cover(self):
        room = self.get_height() - AROUND_COVER
        size = min(LARGEST_COVER, max(SMALLEST_COVER, room))
        if self.mini:
            size = MINI_COVER_SIZE
        self.cover.set_size_request(size, size)
        self.cover_clamp.set_maximum_size(size)
        self.cover_icon.set_pixel_size(size // 2)
        return GLib.SOURCE_REMOVE

    def _fit_mini(self):
        if self.mode == "video":
            width, height = self.engine.video_size or (16, 9)
            # Tall phone videos would otherwise make a very tall window.
            shape = min(height / width, 1)
            size = (MINI_VIDEO_WIDTH, max(180, int(MINI_VIDEO_WIDTH * shape)))
        else:
            size = MINI_MUSIC_SIZE
        self._resize(size)

    def _resize(self, size):
        """Ask for a window size until it holds.

        GTK drops one that arrives together with other layout changes, such as
        hiding most of the buttons. In full screen, or while the window is hidden
        behind others, it has to wait until that is over.
        """
        self._wanted_size = size
        self._apply_size(10)

    def _apply_size(self, attempts):
        if self._wanted_size is None or self.is_fullscreen() or self.is_suspended():
            return GLib.SOURCE_REMOVE
        if not attempts or (self.get_width(), self.get_height()) == self._wanted_size:
            self._wanted_size = None
            return GLib.SOURCE_REMOVE
        self.set_default_size(*self._wanted_size)
        GLib.timeout_add(80, self._apply_size, attempts - 1)
        return GLib.SOURCE_REMOVE

    # Preview above the seek bar

    def _build_preview(self):
        self.preview_picture = Gtk.Picture(
            content_fit=Gtk.ContentFit.CONTAIN,
            width_request=PREVIEW_WIDTH,
            height_request=PREVIEW_HEIGHT,
        )
        self.preview_clamp = Adw.Clamp(
            child=self.preview_picture,
            maximum_size=PREVIEW_HEIGHT,
            orientation=Gtk.Orientation.VERTICAL,
            overflow=Gtk.Overflow.HIDDEN,
            css_classes=["picture"],
        )
        self.preview_time = Gtk.Label(
            halign=Gtk.Align.CENTER, css_classes=["numeric", "moment"]
        )
        self.preview = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            halign=Gtk.Align.START,
            valign=Gtk.Align.END,
            can_target=False,
            visible=False,
            css_classes=["seek-preview"],
        )
        self.preview.append(self.preview_clamp)
        self.preview.append(self.preview_time)
        return self.preview

    def _show_preview(self, x):
        duration = self.engine.values["duration"]
        if not duration or self.engine.idle or self.engine.live:
            return
        # The slider's middle marks the position, so the ends are half of it in.
        area = self.seek.get_range_rect()
        start, end = self.seek.get_slider_range()
        half = (end - start) / 2
        share = (x - area.x - half) / max(1, area.width - 2 * half)
        seconds = min(1, max(0, share)) * duration
        self.preview_time.set_label(files.format_time(seconds))

        path = self.playlist.current
        pictured = self.mode == "video" and not files.is_stream(path)
        self.preview_clamp.set_visible(pictured)
        if pictured:
            self.preview.add_css_class("pictured")
        else:
            self.preview.remove_css_class("pictured")
        self.preview.set_visible(True)
        if pictured:
            step = duration / PREVIEW_STEPS
            key = (path, round(seconds / step) * step)
            if key != self._preview_key:
                if self._preview_key is None or self._preview_key[0] != path:
                    self.preview_picture.set_paintable(None)
                self._preview_key = key
                self._previews.request(*key, self._on_preview)

        found, point = self.seek.compute_point(self.view, Graphene.Point().init(x, 0))
        width = self.preview.measure(Gtk.Orientation.HORIZONTAL, -1)[1]
        left = (point.x if found else x) - width / 2
        self.preview.set_margin_start(
            int(min(max(6, left), max(6, self.view.get_width() - width - 6)))
        )
        # The stage continues behind the controls.
        self.preview.set_margin_bottom(self.controls.get_height() + 6)

    def _on_preview(self, path, _seconds, texture):
        if self._preview_key is not None and self._preview_key[0] == path:
            self.preview_picture.set_paintable(texture)

    def _hide_preview(self):
        self.preview.set_visible(False)

    # Controls that hide themselves over a playing video

    def _show_controls(self):
        self._reveal(True)
        if self._hide_timer:
            GLib.source_remove(self._hide_timer)
        self._hide_timer = GLib.timeout_add(HIDE_CONTROLS_AFTER, self._hide_controls)

    def _hide_controls(self):
        self._hide_timer = 0
        if self.page != "video" or not self.engine.playing:
            return GLib.SOURCE_REMOVE
        # Keep them while one of the menus is open.
        if self.tracks_button.get_active() or self.menu_button.get_active():
            self._show_controls()
        else:
            self._reveal(False)
        return GLib.SOURCE_REMOVE

    def _reveal(self, shown):
        self.view.set_reveal_top_bars(shown)
        self.view.set_reveal_bottom_bars(shown)
        self.engine.set("sub-pos", SUBTITLES_RAISED if shown else SUBTITLES_LOW)
        if not shown:
            self._hide_preview()
        self.set_cursor(None if shown else Gdk.Cursor.new_from_name("none"))

    def _on_motion(self, _controller, x, y):
        # Compositors also report motion when the pointer has not moved.
        if (x, y) != self._pointer:
            self._pointer = (x, y)
            self._show_controls()

    # User input

    def _on_seek(self, _scale, _scroll, value):
        self.engine.seek(value, exact=False)
        return False

    def _on_volume(self, scale):
        if not self._updating:
            self.engine.set("volume", scale.get_value())
            self.engine.set("mute", False)

    def change_volume(self, amount):
        level = (self.engine.values["volume"] or 0) + amount
        self.engine.set("volume", min(100, max(0, level)))
        self.engine.set("mute", False)
        self._show_controls()

    def toggle_mute(self):
        self.engine.set("mute", not self.engine.values["mute"])

    def change_speed(self, step):
        current = self.engine.values["speed"] or 1
        nearest = min(range(len(SPEEDS)), key=lambda i: abs(SPEEDS[i] - current))
        speed = SPEEDS[min(len(SPEEDS) - 1, max(0, nearest + step))]
        self.engine.set("speed", speed)
        self.toast(f"Speed {speed:g}×", 1)

    def _on_choice(self, _action, value, prop):
        self.engine.set(prop, value.get_string())

    def set_shuffle(self, enabled):
        self.playlist.shuffle = enabled
        self.shuffle_button.set_active(enabled)
        self.media.sync()

    def cycle_repeat(self):
        self.set_repeat(self.playlist.next_repeat_mode())

    def set_repeat(self, mode):
        self.playlist.repeat = mode
        icon, tooltip = REPEAT_LOOK[mode]
        self.repeat_button.set_icon_name(icon)
        self.repeat_button.set_tooltip_text(tooltip)
        if mode == "off":
            self.repeat_button.add_css_class("dim-label")
            self.repeat_button.remove_css_class("accent")
        else:
            self.repeat_button.remove_css_class("dim-label")
            self.repeat_button.add_css_class("accent")
        self.media.sync()

    def toggle_fullscreen(self):
        if self.is_fullscreen():
            self.unfullscreen()
        elif self.page != "library":
            self.set_mini(False)
            self.split.set_show_sidebar(False)
            self.fullscreen()

    def _on_fullscreened(self, *_):
        name = "view-restore-symbolic" if self.is_fullscreen() else "view-fullscreen-symbolic"
        self.fullscreen_button.set_icon_name(name)
        self._apply_size(10)
        self._show_controls()

    def _toggle_queue(self):
        self.set_mini(False)
        self.split.set_show_sidebar(not self.split.get_show_sidebar())

    def _on_key(self, _controller, key, _code, modifiers):
        held = Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK
        if modifiers & held or self.get_visible_dialog() is not None:
            return False
        focus = self.get_focus()
        if focus is not None and (
            isinstance(focus, Gtk.Editable) or focus.get_ancestor(Gtk.Popover)
        ):
            return False  # typing in the search box, or using a menu
        in_queue = focus is not None and focus.is_ancestor(self.queue)
        if in_queue and key in (Gdk.KEY_Up, Gdk.KEY_Down):
            return False
        arrows = (Gdk.KEY_Up, Gdk.KEY_Down, Gdk.KEY_Left, Gdk.KEY_Right)
        if key in arrows and focus is not None and focus.is_ancestor(self.library):
            return False
        if key == Gdk.KEY_Escape and self.is_fullscreen():
            self.unfullscreen()
            return True
        actions = {
            Gdk.KEY_space: self.toggle_play,
            Gdk.KEY_Left: lambda: self.engine.skip(-5),
            Gdk.KEY_Right: lambda: self.engine.skip(5),
            Gdk.KEY_Up: lambda: self.change_volume(5),
            Gdk.KEY_Down: lambda: self.change_volume(-5),
            Gdk.KEY_m: self.toggle_mute,
            Gdk.KEY_n: self.next,
            Gdk.KEY_p: self.previous,
            Gdk.KEY_bracketleft: lambda: self.change_speed(-1),
            Gdk.KEY_bracketright: lambda: self.change_speed(1),
            Gdk.KEY_f: self.toggle_fullscreen,
            Gdk.KEY_F11: self.toggle_fullscreen,
            Gdk.KEY_l: self._toggle_queue,
            Gdk.KEY_b: self.toggle_library,
            Gdk.KEY_i: self.toggle_mini,
        }
        action = actions.get(Gdk.keyval_to_lower(key))
        if action is None:
            return False
        action()
        return True

    # Everything else

    def toast(self, text, seconds=3):
        self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(text), timeout=seconds))

    def _on_close(self, *_):
        self._save_position()
        self.store.set("volume", self.engine.values["volume"] or 0.0)
        GLib.source_remove(self._save_timer)
        if self._hide_timer:
            GLib.source_remove(self._hide_timer)
            self._hide_timer = 0
        if self._bars_timer:
            GLib.source_remove(self._bars_timer)
            self._bars_timer = 0
        self._spectrum.close()
        # GTK 4.18 can crash when a window closes while it keeps the screen awake.
        self._keep_awake(False)
        self.media.close()
        self.library.close()
        self._previews.close()
        self.video.release()
        self.engine.shutdown()
        self.store.close()
        self._clear_covers()
        return False
