"""The bars around the album cover, which follow the song that is playing.

A second, silent mpv writes the song to a small sound file, much faster than it
plays. The bars are calculated from the part of that file being heard.
"""

import cmath
import math
import os
import threading
from array import array

from gi.repository import Adw, Gdk, Graphene, Gsk, Gtk

from .engine import END_OF_FILE, ERROR
from .libmpv import mpv

RATE = 16000  # samples per second
SIZE = 512  # samples looked at together; a power of two
LONGEST = 20 * 60  # seconds; after that the bars rest
BARS = 26  # on each side
LOWEST, HIGHEST = 60, 7000  # Hz
QUIET, LOUD = -62, -18  # dB, the range the bars show
ARC = math.radians(122)  # how far the bars reach around the cover, each side
LONGEST_BAR = 46
FALL = 0.82  # how much of its length a bar keeps when the sound drops

WINDOW = [0.5 - 0.5 * math.cos(2 * math.pi * i / SIZE) for i in range(SIZE)]
TURNS = [cmath.exp(-2j * math.pi * i / SIZE) for i in range(SIZE // 2)]
EDGES = [LOWEST * (HIGHEST / LOWEST) ** (i / BARS) * SIZE / RATE for i in range(BARS + 1)]


def transform(samples):
    """The Fourier transform of a list whose length is a power of two."""
    count = len(samples)
    if count == 1:
        return samples
    even, odd = transform(samples[::2]), transform(samples[1::2])
    step = SIZE // count
    half = count // 2
    turned = [TURNS[i * step] * odd[i] for i in range(half)]
    return [even[i] + turned[i] for i in range(half)] + [
        even[i] - turned[i] for i in range(half)
    ]


def bars(samples):
    """How loud each band is, from 0 to 1, low notes first."""
    parts = transform([s * w / 32768 for s, w in zip(samples, WINDOW)])
    result = []
    for low, high in zip(EDGES, EDGES[1:]):
        first = int(low)
        power = max(abs(p) for p in parts[first : max(first + 1, int(high))]) / (SIZE / 4)
        level = 20 * math.log10(power + 1e-9)
        result.append(min(1, max(0, (level - QUIET) / (LOUD - QUIET))))
    return result


class Spectrum:
    def __init__(self, folder):
        self._folder = folder
        self._count = 0
        self._stop = None  # set to end the thread that is writing
        self._target = None
        self._file = None

    def open(self, path):
        self.close()
        self._count += 1
        os.makedirs(self._folder, exist_ok=True)
        self._target = os.path.join(self._folder, f"{os.getpid()}-{self._count}.pcm")
        self._stop = threading.Event()
        threading.Thread(
            target=self._write, args=(path, self._target, self._stop), daemon=True
        ).start()

    @staticmethod
    def _write(path, target, stop):
        """On its own thread; `stop` is also set when the whole song is written."""
        ended = threading.Event()
        try:
            player = mpv.MPV(
                ao="pcm",
                ao_pcm_file=target,
                ao_pcm_waveheader=False,
                audio_format="s16",
                audio_samplerate=RATE,
                audio_channels="mono",
                vid="no",
                sid="no",
                end=str(LONGEST),
                ytdl=False,
            )
        except (ValueError, AttributeError, SystemError, TypeError) as error:
            print(f"Spectrum: {error}")
            return

        @player.event_callback("end-file")
        def on_end(event):
            if event.data.reason in (END_OF_FILE, ERROR):
                ended.set()

        player.command("loadfile", path, "replace")
        while not stop.is_set() and not ended.wait(0.1):
            pass
        player.terminate()
        if stop.is_set() and os.path.exists(target):
            os.remove(target)

    def levels(self, seconds):
        """The bars at this moment, or None when they are not known."""
        if self._target is None or seconds is None:
            return None
        try:
            if self._file is None:
                self._file = open(self._target, "rb")
            self._file.seek(int(seconds * RATE) * 2)
            data = self._file.read(SIZE * 2)
        except OSError:
            return None  # nothing written yet
        return bars(array("h", data)) if len(data) == SIZE * 2 else None

    def close(self):
        if self._stop is not None:
            self._stop.set()
        if self._file is not None:
            self._file.close()
        if self._target is not None and os.path.exists(self._target):
            os.remove(self._target)
        self._stop = self._file = self._target = None


def _color(text):
    color = Gdk.RGBA()
    color.parse(text)
    return color


COLORS = [
    (0.0, _color("#8f5bff")),
    (0.45, _color("#b04bff")),
    (0.62, _color("#f04bc0")),
    (0.85, _color("#ff9a4b")),
    (1.0, _color("#ffb45e")),
]


class CoverFrame(Adw.Bin):
    """Draws the bars behind its child, also outside its own space."""

    def __init__(self, **properties):
        super().__init__(**properties)
        self.shown = True
        self._levels = [0.0] * BARS

    def move(self, levels):
        """Rise at once, fall slowly. Returns False when every bar rests."""
        wanted = levels or [0.0] * BARS
        self._levels = [max(new, old * FALL) for new, old in zip(wanted, self._levels)]
        self.queue_draw()
        return max(self._levels) > 0.01

    def do_snapshot(self, snapshot):
        if self.shown:
            self._draw_bars(snapshot)
        self.snapshot_child(self.get_child(), snapshot)

    def _draw_bars(self, snapshot):
        width, height = self.get_width(), self.get_height()
        x, y = width / 2, height / 2
        inner = width / 2 * 1.17
        builder = Gsk.PathBuilder.new()
        for side in (-1, 1):
            for number, level in enumerate(self._levels):
                angle = side * (number + 0.5) / BARS * ARC
                across, up = math.sin(angle), math.cos(angle)
                outer = inner + 5 + level * LONGEST_BAR
                builder.move_to(x + across * inner, y - up * inner)
                builder.line_to(x + across * outer, y - up * outer)
        stroke = Gsk.Stroke.new(4)
        stroke.set_line_cap(Gsk.LineCap.ROUND)
        reach = inner + LONGEST_BAR + 10
        area = Graphene.Rect().init(x - reach, y - reach, 2 * reach, 2 * reach)
        stops = []
        for offset, color in COLORS:
            stop = Gsk.ColorStop()
            stop.offset, stop.color = offset, color
            stops.append(stop)
        snapshot.push_stroke(builder.to_path(), stroke)
        snapshot.append_linear_gradient(
            area,
            Graphene.Point().init(x - reach, y),
            Graphene.Point().init(x + reach, y),
            stops,
        )
        snapshot.pop()


def animations_enabled():
    return Gtk.Settings.get_default().props.gtk_enable_animations
