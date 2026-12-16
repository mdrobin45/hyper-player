"""The library screen: videos, albums, artists and songs."""

import json
import os
import random
import threading

from gi.repository import Adw, Gdk, Gio, GLib, GObject, Graphene, Gtk, Pango

from . import files, library
from .thumbnails import Thumbnails
from .widgets import icon_button

CONTINUE_LIMIT = 8
COVER_ATTEMPTS = 3  # songs of an album to look at for a cover
# The queue shows every entry, so a huge list is cut down around the chosen song.
QUEUE_BEFORE, QUEUE_AFTER = 100, 400


class Item(GObject.Object):
    """One entry of a grid or list."""

    def __init__(self, title, subtitle, data, pictures=(), video=False):
        super().__init__()
        self.title = title
        self.subtitle = subtitle
        self.data = data
        self.pictures = pictures
        self.video = video


class Thumbnail(Adw.Bin):
    """A picture cropped to a fixed size, with an icon until it arrives."""

    def __init__(self, width, height, icon):
        super().__init__(
            child=Gtk.Image(icon_name=icon, pixel_size=min(width, height) // 3),
            width_request=width,
            height_request=height,
            halign=Gtk.Align.START,
            valign=Gtk.Align.CENTER,
            overflow=Gtk.Overflow.HIDDEN,
            css_classes=["thumbnail"],
        )
        self._texture = None
        self._wanted = None

    def do_snapshot(self, snapshot):
        if self._texture is None:
            self.snapshot_child(self.get_child(), snapshot)
            return
        width, height = self.get_width(), self.get_height()
        scale = max(
            width / self._texture.get_width(), height / self._texture.get_height()
        )
        shown_w = self._texture.get_width() * scale
        shown_h = self._texture.get_height() * scale
        area = Graphene.Rect().init(
            (width - shown_w) / 2, (height - shown_h) / 2, shown_w, shown_h
        )
        snapshot.append_texture(self._texture, area)

    def load(self, thumbnails, item, then=None):
        """Fetch the item's picture. A later call replaces an earlier one."""
        self._wanted = item
        self._set(None)

        def arrived(texture):
            if self._wanted is item:
                self._set(texture)
                if then:
                    then()

        if item.pictures:
            # Opening the file again also finds a length that is still unknown.
            unknown = item.video and item.data is not None and not item.data.duration
            thumbnails.request(item.pictures, item.video, arrived, reopen=unknown)

    def _set(self, texture):
        self._texture = texture
        self.queue_draw()


def text(value="", *styles, **properties):
    return Gtk.Label(
        label=value,
        ellipsize=Pango.EllipsizeMode.END,
        xalign=0,
        css_classes=list(styles),
        **properties,
    )


def count(number, noun):
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


class LibraryPage(Adw.Bin):
    def __init__(self, window):
        super().__init__()
        self._window = window
        self._store = window.store
        data = os.path.join(GLib.get_user_data_dir(), "hyper-player")
        cache = os.path.join(GLib.get_user_cache_dir(), "hyper-player")
        self._library = library.Library(os.path.join(data, "library.db"))
        self._thumbnails = Thumbnails(
            os.path.join(cache, "thumbnails"), self._learn_duration
        )
        self._scan_thread = None
        self._scan_again = False
        self._closed = False
        self._songs = []
        self._videos = []
        self._albums = []
        self._artists = {}
        self.titles = {}
        self.lengths = {}  # in seconds, by path

        self._stack = Gtk.Stack()
        self._stack.add_named(self._build_empty(), "empty")
        self._stack.add_named(self._build_content(), "content")
        self.set_child(self._stack)
        self._reload()
        self.scan()

    # Building

    def _build_empty(self):
        buttons = Adw.WrapBox(child_spacing=12, line_spacing=12, align=0.5)
        for label, action, style in (
            ("Open Files", "win.open", "suggested-action"),
            ("Open Folder", "win.open-folder", None),
            ("Library Folders", "win.library-folders", None),
        ):
            button = Gtk.Button(label=label, action_name=action)
            button.add_css_class("pill")
            if style:
                button.add_css_class(style)
            buttons.append(button)
        return Adw.StatusPage(
            icon_name="folder-videos-symbolic",
            title="Play Something",
            description="Drop videos or music here, or choose them from your computer",
            child=buttons,
        )

    def _build_content(self):
        self._pages = self.tabs = Gtk.Stack(vexpand=True)
        self._stores = {}
        self._pages.add_titled(self._build_videos(), "videos", "Videos")
        self._pages.add_titled(
            self._grid("albums", 160, 160, "media-optical-symbolic", self._open_album),
            "albums",
            "Albums",
        )
        self._pages.add_titled(self._build_artists(), "artists", "Artists")
        self._stores["songs"] = Gio.ListStore.new(Item)
        self._pages.add_titled(
            self._song_list(self._stores["songs"], numbered=False), "songs", "Songs"
        )

        self.search = Gtk.SearchEntry(
            placeholder_text="Search", width_request=240, css_classes=["library-search"]
        )
        self.search.connect("search-changed", lambda *_: self._fill())
        self.search.connect("stop-search", self._on_stop_search)
        self._spinner = Gtk.Spinner(tooltip_text="Looking for new files")
        self._nothing = Adw.StatusPage(
            icon_name="system-search-symbolic", title="Nothing Found"
        )
        # The search box moves to a second line in a narrow window.
        tools = Adw.WrapBox(
            css_classes=["library-tools"], child_spacing=12, line_spacing=8, align=0.5
        )
        tabs = Gtk.StackSwitcher(stack=self._pages, css_classes=["tabs"])
        for child in (tabs, self.search, self._spinner):
            tools.append(child)
        self._results = Gtk.Stack()
        self._results.add_named(self._pages, "pages")
        self._results.add_named(self._nothing, "nothing")
        self._pages.connect("notify::visible-child-name", lambda *_: self._show_results())
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.append(tools)
        box.append(self._results)
        self._navigation = Adw.NavigationView()
        self._navigation.add(Adw.NavigationPage(title="Library", tag="root", child=box))
        return self._navigation

    def _build_videos(self):
        self._continue_row = Gtk.Box(
            spacing=14, margin_start=16, margin_end=16, margin_top=2, margin_bottom=8
        )
        self._continue = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        heading = Gtk.Box(spacing=8, margin_start=16)
        heading.append(
            Gtk.Image(icon_name="media-playback-start-symbolic", css_classes=["section-icon"])
        )
        heading.append(text("Continue Watching", "section-title"))
        self._continue.append(heading)
        self._continue.append(
            Gtk.ScrolledWindow(
                child=self._continue_row,
                vscrollbar_policy=Gtk.PolicyType.NEVER,
                propagate_natural_height=True,
            )
        )
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.append(self._continue)
        box.append(
            self._grid(
                "videos",
                208,
                117,
                "video-x-generic-symbolic",
                lambda item: self._window.play_video(item.data.path),
            )
        )
        return box

    def _grid(self, name, width, height, icon, activated):
        store = self._stores[name] = Gio.ListStore.new(Item)
        factory = Gtk.SignalListItemFactory()

        def setup(_factory, cell):
            card = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL, spacing=4, css_classes=["card-item"]
            )
            card.picture = Thumbnail(width, height, icon)
            card.title = text("", "title", max_width_chars=1)
            card.subtitle = text("", "dim-label", "caption", max_width_chars=1)
            for child in (card.picture, card.title, card.subtitle):
                card.append(child)
            cell.set_child(card)

        def bind(_factory, cell):
            card, item = cell.get_child(), cell.get_item()
            card.title.set_label(item.title)
            card.title.set_tooltip_text(item.title)
            card.subtitle.set_label(item.subtitle)

            def show_length():  # making the picture also finds out the length
                card.subtitle.set_label(self._video_subtitle(item.data))

            card.picture.load(self._thumbnails, item, show_length if item.video else None)

        factory.connect("setup", setup)
        factory.connect("bind", bind)
        grid = Gtk.GridView(
            model=Gtk.NoSelection(model=store),
            factory=factory,
            single_click_activate=True,
            max_columns=12,
            css_classes=["library-grid"],
        )
        grid.connect("activate", lambda _g, position: activated(store.get_item(position)))
        return Gtk.ScrolledWindow(child=grid, vexpand=True)

    def _list(self, store, setup, bind, activated):
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", setup)
        factory.connect("bind", bind)
        view = Gtk.ListView(
            model=Gtk.NoSelection(model=store),
            factory=factory,
            single_click_activate=True,
            css_classes=["library-list"],
        )
        view.connect("activate", lambda _v, position: activated(position))
        return Gtk.ScrolledWindow(child=view, vexpand=True)

    def _build_artists(self):
        store = self._stores["artists"] = Gio.ListStore.new(Item)

        def setup(_factory, cell):
            row = Gtk.Box(spacing=12)
            row.append(Gtk.Image(icon_name="avatar-default-symbolic"))
            row.title = text("", hexpand=True)
            row.subtitle = text("", "dim-label", "caption")
            row.append(row.title)
            row.append(row.subtitle)
            cell.set_child(row)

        def bind(_factory, cell):
            row, item = cell.get_child(), cell.get_item()
            row.title.set_label(item.title)
            row.subtitle.set_label(item.subtitle)

        def activated(position):
            item = store.get_item(position)
            self._open_songs(item.title, item.subtitle, item.data)

        return self._list(store, setup, bind, activated)

    def _song_list(self, store, numbered):
        def setup(_factory, cell):
            row = Gtk.Box(spacing=12)
            row.number = Gtk.Label(
                width_chars=3, css_classes=["dim-label", "numeric"], visible=numbered
            )
            names = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
            row.title = text()
            row.subtitle = text("", "dim-label", "caption")
            names.append(row.title)
            names.append(row.subtitle)
            row.length = Gtk.Label(css_classes=["dim-label", "numeric"])
            for child in (row.number, names, row.length):
                row.append(child)
            cell.set_child(row)

        def bind(_factory, cell):
            row, item = cell.get_child(), cell.get_item()
            song = item.data
            row.number.set_label(str(song.track) if song.track else "")
            row.title.set_label(item.title)
            row.subtitle.set_label(item.subtitle)
            row.subtitle.set_visible(bool(item.subtitle))
            row.length.set_label(files.format_time(song.duration) if song.duration else "")

        return self._list(
            store,
            setup,
            bind,
            lambda position: self._play([item.data for item in store], position),
        )

    # Detail screens

    def _open_album(self, item):
        self._open_songs(
            item.title, item.data.artist, item.data.songs, item.pictures, numbered=True
        )

    def _open_songs(self, title, subtitle, songs, pictures=(), numbered=False):
        header = Gtk.Box(spacing=14, css_classes=["library-tools"])
        header.append(
            icon_button("go-previous-symbolic", "Back", lambda: self._navigation.pop())
        )
        if pictures:
            cover = Thumbnail(84, 84, "media-optical-symbolic")
            cover.load(self._thumbnails, Item(title, "", None, pictures))
            header.append(cover)
        names = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, hexpand=True, valign=Gtk.Align.CENTER
        )
        names.append(text(title, "title-2"))
        names.append(text(subtitle, "dim-label"))
        header.append(names)
        play = Gtk.Button(
            label="Play", valign=Gtk.Align.CENTER, css_classes=["suggested-action"]
        )
        play.connect("clicked", lambda *_: self._play(songs, 0))
        shuffle = Gtk.Button(label="Shuffle", valign=Gtk.Align.CENTER)
        shuffle.connect("clicked", lambda *_: self._play(songs, None))
        header.append(play)
        header.append(shuffle)

        store = Gio.ListStore.new(Item)
        for song in songs:
            detail = (song.artist,) if numbered else (song.album,)
            store.append(Item(song.title, " · ".join(filter(None, detail)), song))
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.append(header)
        box.append(self._song_list(store, numbered))
        self._navigation.push(Adw.NavigationPage(title=title or "Songs", child=box))

    def _play(self, songs, position):
        """Play from `position` on, or shuffled when it is None."""
        shuffled = position is None
        if shuffled:
            position = random.randrange(len(songs))
        first = max(0, position - QUEUE_BEFORE)
        part = songs[first : position + QUEUE_AFTER]
        self._window.play_songs([s.path for s in part], position - first, shuffled)

    def _learn_duration(self, path, duration):
        for video in self._videos:
            if video.path == path and video.duration != duration:
                video.duration = duration
                self._library.set_duration(path, duration)

    # Contents

    def _reload(self):
        self._songs = self._library.songs()
        self._videos = self._library.videos()
        self._albums = library.albums(self._songs)
        self._artists = library.artists(self._songs)
        self.titles = {song.path: song.title for song in self._songs}
        self.lengths = {m.path: m.duration for m in (*self._songs, *self._videos)}
        filled = bool(self._songs or self._videos)
        self._stack.set_visible_child_name("content" if filled else "empty")
        if filled and not self._videos:
            self._pages.set_visible_child_name("albums" if self._albums else "songs")
        self._fill()
        self.refresh_unfinished()

    @staticmethod
    def _video_subtitle(video):
        folder = os.path.basename(os.path.dirname(video.path))
        length = files.format_time(video.duration) if video.duration else ""
        return " · ".join(filter(None, (length, folder)))

    def _fill(self):
        query = self.search.get_text()

        def found(*texts):
            return library.matches(query, *texts)

        contents = {
            "videos": [
                Item(v.title, self._video_subtitle(v), v, [v.path], True)
                for v in self._videos
                if found(v.title)
            ],
            "albums": [
                Item(
                    a.title,
                    a.artist,
                    a,
                    [s.path for s in a.songs[:COVER_ATTEMPTS]],
                )
                for a in self._albums
                if found(a.title, a.artist)
            ],
            "artists": [
                Item(name, count(len(songs), "song"), songs)
                for name, songs in self._artists.items()
                if found(name)
            ],
            "songs": [
                Item(s.title, " · ".join(filter(None, (s.artist, s.album))), s)
                for s in self._songs
                if found(s.title, s.artist, s.album)
            ],
        }
        for name, items in contents.items():
            store = self._stores[name]
            store.splice(0, store.get_n_items(), items)
        self._show_results()
        self._show_unfinished()

    def _show_results(self):
        name = self._pages.get_visible_child_name()
        if name is None:
            return
        # Someone searching for a song should not have to guess the right tab.
        if self.search.get_text() and not self._stores[name].get_n_items():
            others = [n for n, store in self._stores.items() if store.get_n_items()]
            self._nothing.set_title("Nothing Found" if not others else f"No {name.title()} Found")
            self._nothing.set_description(
                f"There are matches in {', '.join(n.title() for n in others)}"
                if others
                else "Try other words"
            )
            self._results.set_visible_child_name("nothing")
        else:
            self._results.set_visible_child_name("pages")

    def refresh_unfinished(self):
        """Show what was left halfway. Positions change while playing."""
        while (child := self._continue_row.get_first_child()) is not None:
            self._continue_row.remove(child)
        for path, position, duration in self._store.unfinished(CONTINUE_LIMIT):
            if os.path.exists(path):
                self._continue_row.append(self._unfinished_card(path, position, duration))
        self._show_unfinished()

    def _show_unfinished(self):
        self._continue.set_visible(
            self._continue_row.get_first_child() is not None and not self.search.get_text()
        )

    def _unfinished_card(self, path, position, duration):
        title = files.display_name(path)
        picture = Thumbnail(112, 63, "video-x-generic-symbolic")
        picture.load(self._thumbnails, Item(title, "", None, [path], True))
        names = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=4, valign=Gtk.Align.CENTER
        )
        names.append(text(title, "heading", width_chars=16, max_width_chars=16))
        names.append(
            text(f"{files.format_time(duration - position)} left", "dim-label", "caption")
        )
        names.append(Gtk.ProgressBar(fraction=position / duration))
        content = Gtk.Box(spacing=10)
        content.append(picture)
        content.append(names)
        button = Gtk.Button(child=content, tooltip_text=title, css_classes=["flat"])
        button.connect("clicked", lambda *_: self._window.play_video(path))

        def forget():
            self._store.forget_position(path)
            self.refresh_unfinished()

        card = Gtk.Box(css_classes=["unfinished"])
        card.append(button)
        card.append(
            icon_button("window-close-symbolic", "Remove from Continue Watching", forget)
        )
        return card

    # Folders and scanning

    @property
    def folders(self):
        saved = self._store.get("folders", "")
        if saved:
            return json.loads(saved)
        usual = (GLib.UserDirectory.DIRECTORY_MUSIC, GLib.UserDirectory.DIRECTORY_VIDEOS)
        home = os.path.realpath(os.path.expanduser("~"))
        found = [GLib.get_user_special_dir(kind) for kind in usual]
        # Without its own Music folder, the system answers with the home folder.
        return [f for f in found if f and os.path.realpath(f) != home]

    def set_folders(self, folders):
        self._store.set("folders", json.dumps(folders))
        self.scan()

    def scan(self):
        if self._scan_thread is not None:
            self._scan_again = True
            return
        folders = self.folders
        self._scan_again = False
        self._spinner.start()

        def work():
            try:
                changed = self._library.scan(folders, lambda: self._closed)
            except Exception as error:
                print(f"Library: {error}")
                changed = False
            GLib.idle_add(self._scanned, changed)

        self._scan_thread = threading.Thread(target=work, daemon=True)
        self._scan_thread.start()

    def _scanned(self, changed):
        if self._closed:
            return GLib.SOURCE_REMOVE
        self._scan_thread = None
        self._spinner.stop()
        if changed:
            self._reload()
        if self._scan_again:
            self.scan()
        return GLib.SOURCE_REMOVE

    # Window events

    def start_search(self):
        if self._stack.get_visible_child_name() == "content":
            self._navigation.pop_to_tag("root")
            self.search.grab_focus()

    def _on_stop_search(self, *_):
        self.search.set_text("")
        self._pages.child_focus(Gtk.DirectionType.TAB_FORWARD)

    def close(self):
        self._closed = True
        if self._scan_thread is not None:
            self._scan_thread.join(5)
        self._thumbnails.close()
        self._library.close()
