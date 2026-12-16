"""Finding and describing media files."""

import os
import re
from urllib.parse import unquote, urlsplit

VIDEO_EXTENSIONS = frozenset(
    "3gp avi flv m2ts m4v mkv mov mp4 mpeg mpg mts ogv ts vob webm wmv".split()
)
AUDIO_EXTENSIONS = frozenset(
    "aac ac3 aiff alac ape flac m4a m4b mka mp3 oga ogg opus wav wma wv".split()
)
SUBTITLE_EXTENSIONS = frozenset("ass srt ssa sub vtt".split())
# Camera and TV recordings, but also the endings of TypeScript code files.
AMBIGUOUS_EXTENSIONS = frozenset("m2ts mts ts".split())
# Installed program packages; any media in there is not the user's own.
SKIPPED_FOLDERS = frozenset(["node_modules"])
STREAM_SCHEMES = ("http", "https", "rtsp", "rtmp")


def is_stream(path):
    """Whether this is a network address rather than a file."""
    try:
        parts = urlsplit(path)
        return parts.scheme.lower() in STREAM_SCHEMES and bool(parts.hostname)
    except ValueError:
        return False


def extension(path):
    if is_stream(path):
        path = urlsplit(path).path
    return os.path.splitext(path)[1].lstrip(".").lower()


def is_media(path):
    return extension(path) in VIDEO_EXTENSIONS | AUDIO_EXTENSIONS


def is_recording(path):
    """Whether the content is an MPEG transport stream.

    Those consist of equally long packets that all start with the same byte.
    """
    packets = 5
    try:
        with open(path, "rb") as file:
            start = file.read(204 * (packets + 1))
    except OSError:
        return False
    return any(
        start[offset : offset + length * packets : length] == b"\x47" * packets
        for length in (188, 192, 204)
        for offset in range(length)
    )


def belongs_in_library(path):
    if extension(path) in AMBIGUOUS_EXTENSIONS:
        return is_recording(path)
    return is_media(path)


def is_audio(path):
    return extension(path) in AUDIO_EXTENSIONS


def is_subtitle(path):
    return extension(path) in SUBTITLE_EXTENSIONS


def natural_key(text):
    """Sort 'Track 2' before 'Track 10'."""
    return [
        (0, int(part), "") if part.isdecimal() else (1, 0, part.casefold())
        for part in re.split(r"(\d+)", text)
        if part
    ]


def expand(paths):
    """Turn files and folders into a flat list of files to play.

    A file that was picked by hand is kept whatever its extension; inside a
    folder only known media files are used.
    """
    found = []
    for path in paths:
        if not os.path.isdir(path):
            found.append(path)
            continue
        for folder, subfolders, names in os.walk(path):
            subfolders[:] = sorted(
                (
                    s
                    for s in subfolders
                    if not s.startswith(".") and s not in SKIPPED_FOLDERS
                ),
                key=natural_key,
            )
            found.extend(
                path
                for name in sorted(names, key=natural_key)
                if not name.startswith(".")
                and belongs_in_library(path := os.path.join(folder, name))
            )
    return found


def display_name(path):
    if is_stream(path):
        parts = urlsplit(path)
        return unquote(os.path.basename(parts.path)) or parts.hostname
    return os.path.splitext(os.path.basename(path))[0]


def format_time(seconds):
    total = max(0, int(seconds or 0))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02}:{secs:02}"
    return f"{minutes}:{secs:02}"
