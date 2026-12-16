"""The ten-band equalizer: presets, settings and the filter mpv runs."""

import json

BANDS = (31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000)  # Hz
LIMIT = 12  # dB, up or down
CUSTOM = "Custom"
PRESETS = {
    "Flat": (0, 0, 0, 0, 0, 0, 0, 0, 0, 0),
    "Bass Boost": (6, 5, 4, 2, 0, 0, 0, 0, 0, 0),
    "Treble Boost": (0, 0, 0, 0, 0, 1, 2, 4, 5, 6),
    "Rock": (4, 3, 2, 0, -1, -1, 1, 2, 3, 4),
    "Pop": (-1, 0, 1, 3, 4, 3, 1, 0, -1, -1),
    "Jazz": (3, 2, 1, 2, -1, -1, 0, 1, 2, 3),
    "Classical": (3, 2, 1, 1, 0, 0, 0, 1, 2, 3),
    "Voice": (-6, -4, -2, 0, 2, 4, 4, 3, 0, -2),
}


def filter_for(gains):
    """mpv's `af` value. Empty when there is nothing to change."""
    if not any(gains):
        return ""
    # Turn everything down by the largest boost first, so it cannot distort.
    parts = [f"volume={-max(0, *gains):g}dB"]
    parts += [
        f"equalizer=f={band}:t=o:w=1:g={gain:g}"
        for band, gain in zip(BANDS, gains)
        if gain
    ]
    return f"lavfi=[{','.join(parts)}]"


class Equalizer:
    def __init__(self, engine, store):
        self._engine = engine
        self._store = store
        self.enabled = False
        self.gains = list(PRESETS["Flat"])
        try:
            saved = json.loads(store.get("equalizer", "{}"))
            gains = [max(-LIMIT, min(LIMIT, float(g))) for g in saved["gains"]]
            if len(gains) == len(BANDS):
                self.gains = gains
                self.enabled = bool(saved["enabled"])
        except (ValueError, KeyError, TypeError):
            pass  # nothing saved yet
        self.apply()

    @property
    def preset(self):
        for name, gains in PRESETS.items():
            if list(gains) == self.gains:
                return name
        return CUSTOM

    def apply(self):
        self._engine.set("af", filter_for(self.gains) if self.enabled else "")

    def save(self):
        self._store.set(
            "equalizer", json.dumps({"enabled": self.enabled, "gains": self.gains})
        )
