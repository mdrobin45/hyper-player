"""Still pictures from videos and songs, made by a second, silent mpv.

Both classes do their work on a thread of their own and hand the result to a
callback on the GTK main loop.
"""

import hashlib
import os
import queue
import threading
from collections import OrderedDict

from gi.repository import Gdk, GLib

from .engine import END_OF_FILE, ERROR
from .libmpv import mpv

WIDTH = 320
TIMEOUT = 8  # seconds
KEEP_IN_MEMORY = 200


class Grabber:
    """Opens a file and copies single frames from it."""

    def __init__(self):
        self._ready = threading.Event()
        self._failed = False
        self.mpv = mpv.MPV(
            vo="null",
            ao="null",
            aid="no",
            sid="no",
            pause=True,
            hwdec="no",
            hr_seek="no",
            keep_open="yes",
            image_display_duration="inf",
            audio_display="embedded-first",
            vf=f"scale=w={WIDTH}:h=-2",
            vd_lavc_threads=2,
            demuxer_max_bytes="16MiB",
            ytdl=False,
        )
        self.mpv.event_callback("playback-restart")(lambda _event: self._ready.set())
        self.mpv.event_callback("end-file")(self._on_end)

    def _on_end(self, event):
        if event.data.reason in (END_OF_FILE, ERROR):
            self._failed = True
            self._ready.set()

    def _run(self, *command):
        self._failed = False
        self._ready.clear()
        self.mpv.command(*command)
        return self._ready.wait(TIMEOUT) and not self._failed

    def open(self, path, start):
        self.mpv["start"] = str(start)
        return self._run("loadfile", path, "replace")

    def seek(self, seconds):
        return self._run("seek", seconds, "absolute+keyframes")

    def texture(self):
        frame = self.mpv.command("screenshot-raw", "video")
        return Gdk.MemoryTexture.new(
            frame["w"],
            frame["h"],
            Gdk.MemoryFormat.B8G8R8X8,
            GLib.Bytes.new(bytes(frame["data"])),
            frame["stride"],
        )

    def close(self):
        self.mpv.terminate()


class Thumbnails:
    """Pictures for the library, kept on disk between runs."""

    def __init__(self, folder, on_duration):
        """on_duration(path, seconds) is called for every file opened."""
        self._folder = folder
        self._on_duration = on_duration
        self._jobs = queue.LifoQueue()  # newest first: what is on screen now
        self._memory = OrderedDict()
        self._thread = None
        self._closed = False

    def request(self, paths, video, callback, reopen=False):
        """Call callback(texture) with the first picture found, or with None.

        `reopen` ignores pictures made earlier.
        """
        if paths[0] in self._memory and not reopen:
            self._memory.move_to_end(paths[0])
            callback(self._memory[paths[0]])
            return
        if self._thread is None:
            os.makedirs(self._folder, exist_ok=True)
            self._thread = threading.Thread(target=self._work, daemon=True)
            self._thread.start()
        self._jobs.put((paths, video, callback, reopen))

    def close(self):
        self._closed = True
        if self._thread is not None:
            self._jobs.put(None)
            self._thread.join(TIMEOUT)

    def _work(self):
        grabber = None
        while (job := self._jobs.get()) is not None and not self._closed:
            paths, video, callback, reopen = job
            texture, duration = None, 0
            for path in paths:
                try:
                    target = self._file(path)
                    if os.path.exists(target) and not reopen:
                        texture = Gdk.Texture.new_from_filename(target)
                        break
                    grabber = grabber or Grabber()
                    if grabber.open(path, "10%" if video else "none"):
                        duration = grabber.mpv.duration or 0
                        texture = grabber.texture()
                        texture.save_to_png(target)
                        break
                except (OSError, SystemError, GLib.Error):
                    continue  # no picture is not worth a message
            GLib.idle_add(self._deliver, paths[0], texture, duration, callback)
        if grabber is not None:
            grabber.close()

    def _file(self, path):
        stat = os.stat(path)
        key = f"{path}\0{stat.st_mtime}\0{stat.st_size}"
        return os.path.join(
            self._folder, hashlib.sha256(os.fsencode(key)).hexdigest() + ".png"
        )

    def _deliver(self, path, texture, duration, callback):
        if not self._closed:
            self._memory[path] = texture
            if len(self._memory) > KEEP_IN_MEMORY:
                self._memory.popitem(last=False)
            if duration:
                self._on_duration(path, duration)
            callback(texture)
        return GLib.SOURCE_REMOVE


class SeekPreview:
    """Frames of the playing video; only the newest request matters."""

    def __init__(self):
        self._changed = threading.Condition()
        self._wanted = None
        self._closed = False
        self._thread = None

    def request(self, path, seconds, callback):
        with self._changed:
            self._wanted = (path, seconds, callback)
            self._changed.notify()
        if self._thread is None:
            self._thread = threading.Thread(target=self._work, daemon=True)
            self._thread.start()

    def close(self):
        with self._changed:
            self._closed = True
            self._changed.notify()
        if self._thread is not None:
            self._thread.join(TIMEOUT)

    def _work(self):
        grabber = Grabber()
        opened = None
        while True:
            with self._changed:
                while self._wanted is None and not self._closed:
                    self._changed.wait()
                if self._closed:
                    break
                (path, seconds, callback), self._wanted = self._wanted, None
            try:
                if path == opened:
                    ready = grabber.seek(seconds)
                else:
                    ready = grabber.open(path, seconds)
                    opened = path if ready else None
                if ready:
                    GLib.idle_add(self._deliver, callback, path, seconds, grabber.texture())
            except (OSError, SystemError):
                opened = None
        grabber.close()

    def _deliver(self, callback, *result):
        if not self._closed:
            callback(*result)
        return GLib.SOURCE_REMOVE
