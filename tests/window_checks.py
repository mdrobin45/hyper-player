"""Opens the real player and uses it. Started by run_window_tests.py.

Usage: window_checks.py <app folder> <media folder> <stream address> first|second
The second start checks what the player remembered from the first one.
"""

import os
import sys
import traceback

APP, MEDIA, STREAM, START = sys.argv[1:]
sys.path.insert(0, APP)

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gio, GLib  # noqa: E402

from mediaplayer import APP_ID, APP_NAME, engine, mpris  # noqa: E402
from mediaplayer.__main__ import App  # noqa: E402

TIME_LIMIT = 90  # seconds
VIDEO = os.path.join(MEDIA, "Videos", "Clip.mkv")
SONGS = [os.path.join(MEDIA, "Music", f"{n}.mp3") for n in (1, 2, 3)]
failed = []


def check(label, passed, details=""):
    print("PASS" if passed else "FAIL", label, "" if passed else details, flush=True)
    if not passed:
        failed.append(label)


def silence():
    """Play without sound."""
    start = engine.Engine.__init__
    engine.Engine.__init__ = lambda self, **options: start(self, ao="null", **options)


def bus_call(method, name):
    return bus.call_sync(
        "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
        method, GLib.Variant("(s)", (name,)), None, 0, 2000, None,
    ).unpack()[0]  # fmt: skip


def press(method, arguments=None):
    """What the desktop does when a media key is pressed."""

    def done(_bus, result):
        try:
            bus.call_finish(result)
        except GLib.Error as error:
            print("  ", error.message)

    bus.call(
        mpris.BUS_NAME, mpris.OBJECT_PATH, mpris.PLAYER,
        method, arguments, None, 0, 2000, None, done,
    )  # fmt: skip


def size(window):
    return window.get_width(), window.get_height()


def first_start(window):
    """Each yield waits that many milliseconds."""
    library, player, queue = window.library, window.engine, window.playlist
    now = player.values

    def position():
        return now["time-pos"] or 0

    def shown():
        return {name: s.get_n_items() for name, s in library._stores.items()}

    library.set_folders([MEDIA])
    yield 3000
    # Videos/code.ts is program code, and must not be in here.
    everything = {"videos": 2, "albums": 1, "artists": 1, "songs": 3}
    check("library finds only real media", shown() == everything, shown())
    check("video lengths", all(v.duration for v in library._videos))
    pictures = library._thumbnails._memory
    check("video thumbnails", all(pictures.get(v.path) for v in library._videos))
    library._pages.set_visible_child_name("albums")
    yield 1500
    check("album cover", pictures.get(SONGS[0]) is not None)
    library.search.set_text("blue 2")
    yield 600
    check("search", shown()["songs"] == 1 and shown()["videos"] == 0, shown())
    library.search.set_text("")
    yield 600
    check("search cleared", shown() == everything, shown())

    check("window title", window.get_title() == APP_NAME, window.get_title())
    check("app ID on the bus", bus_call("NameHasOwner", APP_ID))
    check("media controls on the bus", bus_call("NameHasOwner", mpris.BUS_NAME))

    window.open_paths(SONGS)
    yield 1500
    check("song plays", window.page == "music" and player.playing, window.page)
    check("song title", window.track_title == "Blue 1", window.track_title)
    check("cover next to the song", window.cover_path is not None)
    check("bars follow the sound", max(window.cover_frame._levels) > 0.3)
    check("violet for music", not window.has_css_class("warm"))
    row = window.queue.get_row_at_index(1)
    check("queue lengths", row.length.get_label() == "0:40", row.length.get_label())
    check("queue", len(queue) == 3 and window.split.get_show_sidebar(), len(queue))
    window.next()
    yield 1000
    check("next song", window.track_title == "Blue 2", window.track_title)
    window.previous()
    yield 1000
    check("previous song", window.track_title == "Blue 1", window.track_title)
    window.toggle_play()
    yield 300
    check("pause", not player.playing)
    window.toggle_play()
    player.seek(20)
    yield 800
    check("seek", player.playing and 20 <= position() < 23, position())

    press("Pause")
    yield 500
    check("media key: pause", not player.playing)
    press("PlayPause")
    yield 500
    check("media key: play", player.playing)
    press("Next")
    yield 1000
    check("media key: next", window.track_title == "Blue 2", window.track_title)

    window.set_repeat("one")
    player.seek(39)
    yield 2500
    check("repeat one", window.track_title == "Blue 2" and position() < 5, position())
    window.set_repeat("off")
    window.change_speed(1)
    yield 300
    check("speed", now["speed"] > 1, now["speed"])
    player.set("speed", 1)

    window.equalizer.enabled = True
    window.equalizer.gains = [4, 3, 2, 0, -1, -1, 1, 2, 3, 4]
    window.equalizer.apply()
    window.equalizer.save()
    before = position()
    yield 1200
    check("equalizer", bool(player.mpv.af) and position() > before)

    window.play_video(VIDEO)
    yield 1500
    check("video plays", window.page == "video" and player.playing, window.page)
    check("orange for videos", window.has_css_class("warm"))
    track = window.seek.get_range_rect()
    window._show_preview(track.x + track.width / 2)
    yield 1200
    check("seek bar preview", window.preview_picture.get_paintable() is not None)
    window._hide_preview()

    window.split.set_show_sidebar(False)
    full = size(window)
    window.set_mini(True)
    yield 1800
    if window.is_suspended():
        print("SKIP mini player: the window is hidden behind others")
        window.set_mini(False)
    else:
        check("mini player", size(window) == (420, 236), size(window))
        window.set_mini(False)
        yield 1500
        check("full size again", size(window) == full, size(window))

    window.open_paths([STREAM])
    yield 3000
    check("network stream", player.playing and position() > 0.5, position())

    window.open_paths([os.path.join(MEDIA, "missing.mp3")])
    yield 1500
    check("missing file does no harm", not player.playing)

    window.play_video(VIDEO)
    yield 1000
    player.seek(45)
    player.set("volume", 35)
    yield 800


def second_start(window):
    yield 3000
    volume = window.engine.values["volume"]
    check("volume remembered", round(volume or 0) == 35, volume)
    check("equalizer remembered", window.equalizer.enabled and window.equalizer.gains[0] == 4)
    check("library remembered", len(window.library._songs) == 3, len(window.library._songs))
    check("continue watching", window.library._continue.get_visible())
    window.play_video(VIDEO)
    yield 2000
    position = window.engine.values["time-pos"] or 0
    check("video resumes", 45 <= position < 50, position)


def run(steps):
    try:
        GLib.timeout_add(next(steps), run, steps)
    except StopIteration:
        app.get_windows()[0].close()
    except Exception:
        traceback.print_exc()
        os._exit(2)
    return GLib.SOURCE_REMOVE


def started(_app):
    window = app.get_windows()[0]
    steps = first_start(window) if START == "first" else second_start(window)
    GLib.idle_add(run, steps)


def time_is_up():
    print("FAIL took too long", flush=True)
    os._exit(3)


bus = Gio.bus_get_sync(Gio.BusType.SESSION)
if bus_call("NameHasOwner", APP_ID) or bus_call("NameHasOwner", mpris.BUS_NAME):
    sys.exit(f"{APP_NAME} is already open. Close it first.")
silence()
app = App()
app.connect_after("activate", started)
GLib.timeout_add_seconds(TIME_LIMIT, time_is_up)
app.run([])
sys.exit(bool(failed))
