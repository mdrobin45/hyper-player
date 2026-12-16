"""Remembers resume positions and settings between runs."""

import os
import sqlite3
import time

MIN_POSITION = 30  # seconds: too early to be worth resuming
END_FRACTION = 0.95  # past this, count the file as finished
MAX_POSITIONS = 1000


class Store:
    def __init__(self, path):
        if path != ":memory:":
            os.makedirs(os.path.dirname(path), exist_ok=True)
        self._db = sqlite3.connect(path)
        with self._db:
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS positions"
                " (path TEXT PRIMARY KEY, position REAL NOT NULL, saved REAL NOT NULL)"
            )
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS settings"
                " (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            columns = self._db.execute("PRAGMA table_info(positions)").fetchall()
            if "duration" not in (column[1] for column in columns):
                self._db.execute("ALTER TABLE positions ADD COLUMN duration REAL")

    def save_position(self, path, position, duration):
        if not duration or position is None:
            return
        with self._db:
            if position < MIN_POSITION or position > duration * END_FRACTION:
                self._db.execute("DELETE FROM positions WHERE path = ?", (path,))
                return
            self._db.execute(
                "INSERT OR REPLACE INTO positions (path, position, saved, duration)"
                " VALUES (?, ?, ?, ?)",
                (path, position, time.time(), duration),
            )
            self._db.execute(
                "DELETE FROM positions WHERE path NOT IN"
                " (SELECT path FROM positions ORDER BY saved DESC LIMIT ?)",
                (MAX_POSITIONS,),
            )

    def position(self, path):
        row = self._db.execute(
            "SELECT position FROM positions WHERE path = ?", (path,)
        ).fetchone()
        return row[0] if row else 0

    def unfinished(self, limit):
        """(path, position, duration) of what was watched last, newest first."""
        return self._db.execute(
            "SELECT path, position, duration FROM positions"
            " WHERE duration IS NOT NULL ORDER BY saved DESC LIMIT ?",
            (limit,),
        ).fetchall()

    def forget_position(self, path):
        with self._db:
            self._db.execute("DELETE FROM positions WHERE path = ?", (path,))

    def get(self, key, default):
        row = self._db.execute(
            "SELECT value FROM settings WHERE key = ?", (key,)
        ).fetchone()
        return type(default)(row[0]) if row else default

    def set(self, key, value):
        with self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, str(value))
            )

    def close(self):
        self._db.close()
