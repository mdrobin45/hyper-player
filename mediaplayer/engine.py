"""Playback through libmpv.

mpv reports changes on its own thread. Everything is passed to the GTK main
loop before it is stored or announced, so the interface never needs locks.
"""

import ctypes
import locale

from gi.repository import GLib, GObject, Gtk

# GTK sets the user's locale, but mpv refuses to start unless numbers use "C".
locale.setlocale(locale.LC_NUMERIC, "C")

from .libmpv import mpv  # noqa: E402

OBSERVED = (
    "time-pos",
    "duration",
    "pause",
    "idle-active",
    "volume",
    "mute",
    "speed",
    "media-title",
    "metadata",
    "track-list",
    "seekable",
)
END_OF_FILE = 0
ERROR = 4


class Engine(GObject.Object):
    __gsignals__ = {
        # A value in `values` changed; the argument is its mpv name.
        "changed": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "loaded": (GObject.SignalFlags.RUN_FIRST, None, ()),
        # The file ended by itself; the argument is True if it failed to play.
        "finished": (GObject.SignalFlags.RUN_FIRST, None, (bool,)),
        # Playback jumped; the argument is the new position in seconds.
        "seeked": (GObject.SignalFlags.RUN_FIRST, None, (float,)),
    }

    def __init__(self, **options):
        super().__init__()
        self.values = dict.fromkeys(OBSERVED)
        self.mpv = mpv.MPV(
            **{
                "vo": "libmpv",
                "hwdec": "auto-safe",
                "audio_client_name": "Hyper Player",
                "audio_display": "embedded-first",
                "sub_auto": "fuzzy",
                "osd_level": 0,
                "ytdl": False,
                "network_timeout": 20,
                **options,
            }
        )
        for name in OBSERVED:
            self.mpv.observe_property(name, self._from_mpv_property)
        self.mpv.event_callback("file-loaded")(self._from_mpv_loaded)
        self.mpv.event_callback("end-file")(self._from_mpv_end)
        self.mpv.event_callback("playback-restart")(self._from_mpv_restart)

    # Called on mpv's thread.

    def _from_mpv_property(self, name, value):
        GLib.idle_add(self._property_changed, name, value)

    def _from_mpv_loaded(self, _event):
        GLib.idle_add(self._emit, "loaded")

    def _from_mpv_end(self, event):
        reason = event.data.reason
        if reason in (END_OF_FILE, ERROR):
            GLib.idle_add(self._emit, "finished", reason == ERROR)

    def _from_mpv_restart(self, _event):
        GLib.idle_add(self._restarted)

    # Called on the GTK thread.

    def _emit(self, *args):
        if self.mpv is not None:
            self.emit(*args)
        return GLib.SOURCE_REMOVE

    def _property_changed(self, name, value):
        self.values[name] = value
        return self._emit("changed", name)

    def _restarted(self):
        if self.mpv is not None and (position := self.mpv.time_pos) is not None:
            self.emit("seeked", position)
        return GLib.SOURCE_REMOVE

    @property
    def idle(self):
        return bool(self.values["idle-active"])

    @property
    def live(self):
        """A broadcast: there is no end, and nothing to skip to."""
        return not self.idle and self.values["seekable"] is False

    @property
    def playing(self):
        return not self.idle and not self.values["pause"]

    def tracks(self, kind):
        return [t for t in self.values["track-list"] or [] if t["type"] == kind]

    @property
    def has_video(self):
        return any(not t.get("albumart") for t in self.tracks("video"))

    @property
    def has_cover(self):
        return any(t.get("albumart") for t in self.tracks("video"))

    @property
    def video_size(self):
        """Width and height as shown, or None."""
        width, height = self.mpv.dwidth, self.mpv.dheight
        return (width, height) if width and height else None

    def tag(self, name):
        for key, value in (self.values["metadata"] or {}).items():
            if key.lower() == name:
                return value
        return ""

    def load(self, path, start=0):
        self.mpv["start"] = str(start) if start else "none"
        self.mpv["pause"] = False
        self.mpv.command("loadfile", path, "replace")

    def stop(self):
        self.mpv.command("stop")

    def set(self, name, value):
        self.mpv[name] = value

    def toggle_pause(self):
        self.mpv["pause"] = not self.mpv["pause"]

    def seek(self, position, exact=True):
        if not self.idle:
            self._seek(position, "absolute", exact)

    def skip(self, seconds):
        if not self.idle:
            self._seek(seconds, "relative", True)

    def _seek(self, amount, how, exact):
        try:
            self.mpv.command("seek", amount, f"{how}+{'exact' if exact else 'keyframes'}")
        except SystemError:
            pass  # still loading, or the stream cannot seek

    def add_subtitle(self, path):
        self.mpv.command("sub-add", path, "select")

    def save_cover(self, path):
        self.mpv.command("screenshot-to-file", path, "video")

    def shutdown(self):
        player, self.mpv = self.mpv, None
        if player is not None:
            player.terminate()


_egl = ctypes.CDLL("libEGL.so.1")
_egl.eglGetProcAddress.restype = ctypes.c_void_p
_egl.eglGetProcAddress.argtypes = [ctypes.c_char_p]

GL_DRAW_FRAMEBUFFER_BINDING = 0x8CA6


@mpv.MpvGlGetProcAddressFn
def _get_proc_address(_context, name):
    return _egl.eglGetProcAddress(name)


class VideoArea(Gtk.GLArea):
    """Shows mpv's video inside a GTK window."""

    def __init__(self, engine):
        super().__init__(hexpand=True, vexpand=True, auto_render=False)
        self._engine = engine
        self._context = None
        self._get_integer = None
        self.connect("realize", self._on_realize)
        self.connect("unrealize", lambda *_: self.release())
        self.connect("render", self._on_render)

    def _on_realize(self, *_):
        self.make_current()
        if (error := self.get_error()) is not None:
            print(f"Video output is unavailable: {error.message}")
            return
        self._get_integer = ctypes.CFUNCTYPE(
            None, ctypes.c_uint, ctypes.POINTER(ctypes.c_int)
        )(_egl.eglGetProcAddress(b"glGetIntegerv"))
        self._context = mpv.MpvRenderContext(
            self._engine.mpv,
            "opengl",
            opengl_init_params={"get_proc_address": _get_proc_address},
        )
        self._context.update_cb = lambda: GLib.idle_add(
            self._on_update, priority=GLib.PRIORITY_DEFAULT
        )

    def _on_update(self):
        if self._context is not None and self._context.update():
            self.queue_render()
        return GLib.SOURCE_REMOVE

    def _on_render(self, *_):
        if self._context is None:
            return False
        framebuffer = ctypes.c_int()
        self._get_integer(GL_DRAW_FRAMEBUFFER_BINDING, ctypes.byref(framebuffer))
        scale = self.get_scale_factor()
        self._context.render(
            flip_y=True,
            block_for_target_time=False,
            opengl_fbo={
                "fbo": framebuffer.value,
                "w": self.get_width() * scale,
                "h": self.get_height() * scale,
            },
        )
        return True

    def release(self):
        """Free the GL resources. Must happen before the engine shuts down."""
        if self._context is not None:
            self.make_current()
            context, self._context = self._context, None
            context.free()
