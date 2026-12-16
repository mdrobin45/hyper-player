"""The play queue. Plain Python with no GTK, so it is easy to test."""

import random

REPEAT_MODES = ("off", "all", "one")


class Playlist:
    def __init__(self, rng=None):
        self.items = []
        self.index = -1
        self.repeat = "off"
        self._shuffle = False
        self._order = []  # positions in `items`, in the order they will play
        self._rng = rng or random.Random()

    def __len__(self):
        return len(self.items)

    @property
    def current(self):
        return self.items[self.index] if 0 <= self.index < len(self.items) else None

    @property
    def shuffle(self):
        return self._shuffle

    @shuffle.setter
    def shuffle(self, enabled):
        self._shuffle = bool(enabled)
        self._rebuild_order()

    def add(self, paths):
        """Append paths and return the position of the first new one."""
        first = len(self.items)
        self.items.extend(paths)
        new = list(range(first, len(self.items)))
        if self._shuffle:
            self._rng.shuffle(new)
        self._order.extend(new)
        return first

    def remove(self, position):
        """Remove one item. Returns True if it was the current one."""
        was_current = position == self.index
        del self.items[position]
        if was_current:
            # Step back in play order, so next() goes to the item that followed.
            place = self._order.index(position)
            before = self._order[place - 1] if place > 0 else -1
            self.index = before
        self._order = [i - (i > position) for i in self._order if i != position]
        if self.index > position:
            self.index -= 1
        return was_current

    def clear(self):
        self.items.clear()
        self._order.clear()
        self.index = -1

    def select(self, position):
        if not 0 <= position < len(self.items):
            raise IndexError(position)
        self.index = position
        return self.current

    @property
    def has_next(self):
        """Whether next() would find something to play."""
        if not self.items:
            return False
        return self.repeat != "off" or self._place() + 1 < len(self._order)

    def next(self, automatic=False):
        """Move forward. `automatic` means the track ended by itself."""
        if not self.items:
            return None
        if automatic and self.repeat == "one" and self.current is not None:
            return self.current
        place = self._place() + 1
        if place >= len(self._order):
            if self.repeat == "off":
                return None
            if self._shuffle:
                self._rng.shuffle(self._order)
            place = 0
        return self.select(self._order[place])

    def previous(self):
        if not self.items:
            return None
        place = self._place() - 1
        if place < 0:
            if self.repeat == "off":
                return None
            place = len(self._order) - 1
        return self.select(self._order[place])

    def next_repeat_mode(self):
        step = REPEAT_MODES.index(self.repeat) + 1
        return REPEAT_MODES[step % len(REPEAT_MODES)]

    def _place(self):
        return self._order.index(self.index) if self.index >= 0 else -1

    def _rebuild_order(self):
        self._order = list(range(len(self.items)))
        if self._shuffle:
            self._rng.shuffle(self._order)
            if self.index >= 0:  # keep the current item first
                self._order.remove(self.index)
                self._order.insert(0, self.index)
