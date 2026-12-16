"""Loads python-mpv, also inside a Snap.

python-mpv looks libmpv up with `ldconfig` or a compiler. Inside a Snap the
library is in neither place, although the system can load it by name.
"""

import ctypes.util

_find_library = ctypes.util.find_library


def _find(name):
    return _find_library(name) or ("libmpv.so.2" if name == "mpv" else None)


ctypes.util.find_library = _find
try:
    import mpv
finally:
    ctypes.util.find_library = _find_library

__all__ = ["mpv"]
