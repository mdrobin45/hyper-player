"""The index of songs and videos in the user's folders. No GTK in here.

It lives in its own database, apart from positions and settings: it can always
be rebuilt by scanning again, and a long scan never blocks the other one.
"""

import os
import sqlite3
from dataclasses import dataclass, field

from . import files

try:
    import mutagen
except ImportError:  # songs are then listed by file name
    mutagen = None

BATCH = 50
COLUMNS = (
    "path, mtime, size, kind, title, artist, album, album_artist, disc, track, duration"
)


@dataclass
class Media:
    path: str
    mtime: float
    size: int
    kind: str  # "song" or "video"
    title: str
    artist: str = ""
    album: str = ""
    album_artist: str = ""
    disc: int = 0
    track: int = 0
    duration: float = 0


@dataclass
class Album:
    title: str
    artist: str
    songs: list = field(default_factory=list)


def _number(text):
    """'3/12' -> 3"""
    digits = text.split("/")[0].strip()
    return int(digits) if digits.isdecimal() else 0


def read_media(path, stat):
    video = not files.is_audio(path)
    media = Media(
        path,
        stat.st_mtime,
        stat.st_size,
        "video" if video else "song",
        files.display_name(path),
    )
    if mutagen is None:
        return media
    try:
        details = mutagen.File(path, easy=True)
    except Exception:  # damaged files raise many different errors
        return media
    if details is None:
        return media
    media.duration = getattr(details.info, "length", 0) or 0
    if video or not details.tags:
        return media

    def tag(name):
        try:
            value = details.tags.get(name)
        except (KeyError, ValueError):
            return ""
        value = value[0] if isinstance(value, list) and value else value
        return str(value).strip() if value else ""

    media.title = tag("title") or media.title
    media.artist = tag("artist")
    media.album = tag("album")
    media.album_artist = tag("albumartist")
    media.disc = _number(tag("discnumber"))
    media.track = _number(tag("tracknumber"))
    return media


def without_nested(folders):
    """Resolve links and drop folders that are inside another one."""
    kept = []
    for folder in sorted({os.path.realpath(f) for f in folders}):
        if not any(folder.startswith(parent.rstrip("/") + "/") for parent in kept):
            kept.append(folder)
    return kept


class Library:
    def __init__(self, path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self._path = path
        self._db = self._connect()

    def _connect(self):
        db = sqlite3.connect(self._path)
        with db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS media (path TEXT PRIMARY KEY, mtime REAL,"
                " size INTEGER, kind TEXT, title TEXT, artist TEXT, album TEXT,"
                " album_artist TEXT, disc INTEGER, track INTEGER, duration REAL)"
            )
        return db

    def close(self):
        self._db.close()

    def scan(self, folders, stopped=lambda: False):
        """Bring the index up to date. Safe to run on another thread.

        Returns whether anything changed.
        """
        folders = without_nested(folders)
        db = self._connect()
        try:
            known = {
                path: (mtime, size)
                for path, mtime, size in db.execute("SELECT path, mtime, size FROM media")
            }
            seen, batch, changed = set(), [], False
            for path in files.expand([f for f in folders if os.path.isdir(f)]):
                if stopped():
                    return changed
                try:
                    stat = os.stat(path)
                except OSError:  # removed meanwhile, or a broken link
                    continue
                seen.add(path)
                if known.get(path) != (stat.st_mtime, stat.st_size):
                    batch.append(read_media(path, stat))
                if len(batch) >= BATCH:
                    changed = self._save(db, batch) or changed
            changed = self._save(db, batch) or changed

            # A chosen folder that is missing is probably an unplugged drive, so
            # keep its entries for when it comes back.
            offline = tuple(f.rstrip("/") + "/" for f in folders if not os.path.isdir(f))
            gone = [
                (path,)
                for path in known
                if path not in seen and not (offline and path.startswith(offline))
            ]
            if gone:
                with db:
                    db.executemany("DELETE FROM media WHERE path = ?", gone)
            return changed or bool(gone)
        finally:
            db.close()

    def _save(self, db, batch):
        if not batch:
            return False
        marks = ", ".join("?" * len(COLUMNS.split(",")))
        with db:
            db.executemany(
                f"INSERT OR REPLACE INTO media ({COLUMNS}) VALUES ({marks})",
                [
                    tuple(getattr(m, c.strip()) for c in COLUMNS.split(","))
                    for m in batch
                ],
            )
        batch.clear()
        return True

    def set_duration(self, path, duration):
        with self._db:
            self._db.execute(
                "UPDATE media SET duration = ? WHERE path = ?", (duration, path)
            )

    def _all(self, kind):
        rows = self._db.execute(f"SELECT {COLUMNS} FROM media WHERE kind = ?", (kind,))
        return sorted(
            (Media(*row) for row in rows), key=lambda m: files.natural_key(m.title)
        )

    def songs(self):
        return self._all("song")

    def videos(self):
        return self._all("video")


def album_order(song):
    # Songs without a number go last.
    number = song.track or float("inf")
    return (song.disc, number, files.natural_key(os.path.basename(song.path)))


def albums(songs):
    """Group songs into albums.

    Without an album artist, songs belong together if they share a folder, so
    two different albums called "Greatest Hits" stay apart.
    """
    groups = {}
    for song in songs:
        if song.album:
            owner = song.album_artist or os.path.dirname(song.path)
            groups.setdefault((song.album.casefold(), owner.casefold()), []).append(song)
    result = []
    for group in groups.values():
        group.sort(key=album_order)
        artists = {s.album_artist or s.artist for s in group} - {""}
        artist = artists.pop() if len(artists) == 1 else "Various Artists" if artists else ""
        result.append(Album(group[0].album, artist, group))
    return sorted(result, key=lambda a: files.natural_key(a.title))


def artists(songs):
    """Artist name -> songs, in album order."""
    groups = {}
    for song in songs:
        if song.artist:
            groups.setdefault(song.artist.casefold(), []).append(song)
    for group in groups.values():
        group.sort(key=lambda s: (files.natural_key(s.album), album_order(s)))
    ordered = sorted(groups.values(), key=lambda g: files.natural_key(g[0].artist))
    return {group[0].artist: group for group in ordered}


def matches(query, *texts):
    """Every word of the query has to appear somewhere."""
    text = " ".join(texts).casefold()
    return all(word in text for word in query.casefold().split())
