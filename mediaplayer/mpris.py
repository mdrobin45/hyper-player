"""Media keys and the desktop's own media controls, through MPRIS over D-Bus.

Specification: https://specifications.freedesktop.org/mpris-spec/latest/
"""

import os

from gi.repository import Gio, GLib

from . import APP_ID, APP_NAME

# The Snap's `mpris` slot allows exactly this name.
BUS_NAME = "org.mpris.MediaPlayer2.hyper-player"
OBJECT_PATH = "/org/mpris/MediaPlayer2"
ROOT = "org.mpris.MediaPlayer2"
PLAYER = "org.mpris.MediaPlayer2.Player"
TRACK_PATH = "/io/github/mdrobin45/HyperPlayer/track/"
NO_TRACK = "/org/mpris/MediaPlayer2/TrackList/NoTrack"
MICROSECONDS = 1_000_000
MIN_RATE, MAX_RATE = 0.5, 2.0
SYNC_DELAY = 50  # milliseconds; groups the many changes of a new track

LOOP_FROM_REPEAT = {"off": "None", "all": "Playlist", "one": "Track"}
REPEAT_FROM_LOOP = {loop: repeat for repeat, loop in LOOP_FROM_REPEAT.items()}

INTERFACES = """
<node>
  <interface name="org.mpris.MediaPlayer2">
    <method name="Raise"/>
    <method name="Quit"/>
    <property name="CanQuit" type="b" access="read"/>
    <property name="CanRaise" type="b" access="read"/>
    <property name="HasTrackList" type="b" access="read"/>
    <property name="Identity" type="s" access="read"/>
    <property name="DesktopEntry" type="s" access="read"/>
    <property name="SupportedUriSchemes" type="as" access="read"/>
    <property name="SupportedMimeTypes" type="as" access="read"/>
  </interface>
  <interface name="org.mpris.MediaPlayer2.Player">
    <method name="Next"/>
    <method name="Previous"/>
    <method name="Pause"/>
    <method name="PlayPause"/>
    <method name="Stop"/>
    <method name="Play"/>
    <method name="Seek"><arg name="Offset" type="x" direction="in"/></method>
    <method name="SetPosition">
      <arg name="TrackId" type="o" direction="in"/>
      <arg name="Position" type="x" direction="in"/>
    </method>
    <method name="OpenUri"><arg name="Uri" type="s" direction="in"/></method>
    <signal name="Seeked"><arg name="Position" type="x"/></signal>
    <property name="PlaybackStatus" type="s" access="read"/>
    <property name="LoopStatus" type="s" access="readwrite"/>
    <property name="Rate" type="d" access="readwrite"/>
    <property name="Shuffle" type="b" access="readwrite"/>
    <property name="Metadata" type="a{sv}" access="read"/>
    <property name="Volume" type="d" access="readwrite"/>
    <property name="Position" type="x" access="read">
      <annotation name="org.freedesktop.DBus.Property.EmitsChangedSignal" value="false"/>
    </property>
    <property name="MinimumRate" type="d" access="read"/>
    <property name="MaximumRate" type="d" access="read"/>
    <property name="CanGoNext" type="b" access="read"/>
    <property name="CanGoPrevious" type="b" access="read"/>
    <property name="CanPlay" type="b" access="read"/>
    <property name="CanPause" type="b" access="read"/>
    <property name="CanSeek" type="b" access="read"/>
    <property name="CanControl" type="b" access="read"/>
  </interface>
</node>
"""


def desktop_entry():
    """The installed .desktop file's name; snapd adds the Snap's name to it."""
    snap = os.environ.get("SNAP_INSTANCE_NAME")
    return f"{snap}_{APP_ID}" if snap else APP_ID


class MediaControls:
    def __init__(self, window, connection):
        self._window = window
        self._engine = window.engine
        self._connection = connection
        self._registered = []
        self._owner = 0
        self._sync_timer = 0
        self._track = 0
        self._sent = {}
        if connection is None:  # no session bus: the player still works
            return
        self._methods = {
            "Raise": window.present,
            "Quit": window.close,
            "Next": window.next,
            "Previous": window.previous,
            "Play": self._play,
            "Pause": self._pause,
            "PlayPause": self._play_pause,
            "Stop": window.stop,
            "Seek": self._seek,
            "SetPosition": self._set_position,
            "OpenUri": self._open_uri,
        }
        self._root = {
            "CanQuit": GLib.Variant("b", True),
            "CanRaise": GLib.Variant("b", True),
            "HasTrackList": GLib.Variant("b", False),
            "Identity": GLib.Variant("s", APP_NAME),
            "DesktopEntry": GLib.Variant("s", desktop_entry()),
            "SupportedUriSchemes": GLib.Variant("as", ["file"]),
            "SupportedMimeTypes": GLib.Variant("as", []),
        }
        self._sent = self._player_state()
        for interface in Gio.DBusNodeInfo.new_for_xml(INTERFACES).interfaces:
            self._registered.append(
                connection.register_object(
                    OBJECT_PATH, interface, self._on_call, self._on_get, self._on_set
                )
            )
        self._owner = Gio.bus_own_name_on_connection(
            connection, BUS_NAME, Gio.BusNameOwnerFlags.NONE, None, None
        )
        self._engine.connect("loaded", self._on_loaded)
        self._engine.connect("changed", self._on_changed)
        self._engine.connect("seeked", self._on_seeked)

    def close(self):
        if self._sync_timer:
            GLib.source_remove(self._sync_timer)
            self._sync_timer = 0
        for registration in self._registered:
            self._connection.unregister_object(registration)
        self._registered.clear()
        if self._owner:
            Gio.bus_unown_name(self._owner)
            self._owner = 0

    # What the desktop can read

    def _player_state(self):
        values, playlist = self._engine.values, self._window.playlist
        if self._engine.idle or playlist.current is None:
            status = "Stopped"
        else:
            status = "Paused" if values["pause"] else "Playing"
        active = status != "Stopped"
        return {
            "PlaybackStatus": GLib.Variant("s", status),
            "LoopStatus": GLib.Variant("s", LOOP_FROM_REPEAT[playlist.repeat]),
            "Rate": GLib.Variant("d", values["speed"] or 1.0),
            "Shuffle": GLib.Variant("b", playlist.shuffle),
            "Metadata": GLib.Variant("a{sv}", self._metadata(active)),
            "Volume": GLib.Variant("d", (values["volume"] or 0) / 100),
            "MinimumRate": GLib.Variant("d", MIN_RATE),
            "MaximumRate": GLib.Variant("d", MAX_RATE),
            "CanGoNext": GLib.Variant("b", playlist.has_next),
            "CanGoPrevious": GLib.Variant("b", active),
            "CanPlay": GLib.Variant("b", len(playlist) > 0),
            "CanPause": GLib.Variant("b", active),
            "CanSeek": GLib.Variant("b", active and not self._engine.live),
            "CanControl": GLib.Variant("b", True),
        }

    def _track_id(self):
        return f"{TRACK_PATH}{self._track}"

    def _metadata(self, active):
        if not active:
            return {"mpris:trackid": GLib.Variant("o", NO_TRACK)}
        engine, path = self._engine, self._window.playlist.current
        data = {
            "mpris:trackid": GLib.Variant("o", self._track_id()),
            "xesam:title": GLib.Variant("s", self._window.track_title),
            "xesam:url": GLib.Variant(
                "s", Gio.File.new_for_commandline_arg(path).get_uri()
            ),
        }
        if engine.values["duration"] and not engine.live:
            length = int(engine.values["duration"] * MICROSECONDS)
            data["mpris:length"] = GLib.Variant("x", length)
        if artist := engine.tag("artist"):
            data["xesam:artist"] = GLib.Variant("as", [artist])
        if album := engine.tag("album"):
            data["xesam:album"] = GLib.Variant("s", album)
        if cover := self._window.cover_path:
            data["mpris:artUrl"] = GLib.Variant("s", GLib.filename_to_uri(cover))
        return data

    def _position(self):
        return int((self._engine.values["time-pos"] or 0) * MICROSECONDS)

    # Telling the desktop about changes

    def sync(self):
        """Announce whatever changed since the last announcement, shortly."""
        if self._registered and not self._sync_timer:
            self._sync_timer = GLib.timeout_add(SYNC_DELAY, self._announce)

    def _announce(self):
        self._sync_timer = 0
        state = self._player_state()
        changed = {
            name: value
            for name, value in state.items()
            if not value.equal(self._sent[name])
        }
        self._sent = state
        if changed:
            self._emit(
                "org.freedesktop.DBus.Properties",
                "PropertiesChanged",
                GLib.Variant("(sa{sv}as)", (PLAYER, changed, [])),
            )
        return GLib.SOURCE_REMOVE

    def _emit(self, interface, signal, arguments):
        try:
            self._connection.emit_signal(None, OBJECT_PATH, interface, signal, arguments)
        except GLib.Error as error:
            print(f"Media controls: {error.message}")

    def _on_loaded(self, *_):
        self._track += 1
        self.sync()

    def _on_changed(self, _engine, name):
        if name != "time-pos":
            self.sync()

    def _on_seeked(self, _engine, position):
        if self._registered:
            self._emit(
                PLAYER, "Seeked", GLib.Variant("(x)", (int(position * MICROSECONDS),))
            )

    # What the desktop can ask for

    def _on_call(self, _conn, _sender, _path, _interface, method, arguments, call):
        # Reply first: Quit closes the connection's objects.
        call.return_value(None)
        self._methods[method](*arguments.unpack())

    def _on_get(self, _conn, _sender, _path, interface, name):
        if interface == ROOT:
            return self._root[name]
        if name == "Position":
            return GLib.Variant("x", self._position())
        return self._player_state()[name]

    def _on_set(self, _conn, _sender, _path, _interface, name, value):
        value = value.unpack()
        if name == "LoopStatus":
            if value not in REPEAT_FROM_LOOP:
                return False
            self._window.set_repeat(REPEAT_FROM_LOOP[value])
        elif name == "Shuffle":
            self._window.set_shuffle(value)
        elif name == "Volume":
            self._engine.set("volume", min(100.0, max(0.0, value * 100)))
        elif name == "Rate":
            if value <= 0:  # the specification says to treat this as a pause
                self._pause()
            else:
                self._engine.set("speed", min(MAX_RATE, max(MIN_RATE, value)))
        return True

    def _play(self):
        # An empty queue would open the file chooser, which no one asked for here.
        if len(self._window.playlist) and not self._engine.playing:
            self._window.toggle_play()

    def _pause(self):
        if self._engine.playing:
            self._window.toggle_play()

    def _play_pause(self):
        if len(self._window.playlist):
            self._window.toggle_play()

    def _seek(self, offset):
        target = self._position() + offset
        length = (self._engine.values["duration"] or 0) * MICROSECONDS
        if length and target > length:
            self._window.next()
        else:
            self._engine.seek(max(0, target) / MICROSECONDS)

    def _set_position(self, track, position):
        length = (self._engine.values["duration"] or 0) * MICROSECONDS
        # A request for an earlier track, or outside this one, is out of date.
        if track == self._track_id() and 0 <= position <= length:
            self._engine.seek(position / MICROSECONDS)

    def _open_uri(self, uri):
        path = Gio.File.new_for_uri(uri).get_path()
        if path is not None:
            self._window.open_paths([path])
