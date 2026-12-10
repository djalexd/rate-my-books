"""Resumable rating state in a SQLite file: one row per book file, keyed by its Dropbox location.

A book's `rating_extracted` timestamp is set once its Goodreads rating was looked up (found or not). A failed
request leaves it empty, so the book is tried again on the next `rate` run.
"""

import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

DEFAULT_STATE_PATH = Path('.cache/state.sqlite')

_SCHEMA = """
CREATE TABLE IF NOT EXISTS books (
    path_lower       TEXT PRIMARY KEY,  -- Dropbox paths are case-insensitive
    path             TEXT NOT NULL,     -- as Dropbox displays it
    name             TEXT NOT NULL,     -- file name without extension, used as the search query
    rating           REAL,              -- 0 = not found on Goodreads
    ratings_count    INTEGER,
    rating_extracted TEXT,              -- ISO timestamp; NULL until a rating was looked up
    last_attempt     TEXT               -- ISO timestamp of the last lookup, successful or not
)
"""


@dataclass(frozen=True)
class BookFile:
    path_lower: str
    path: str
    name: str


@dataclass(frozen=True)
class StoredRating:
    path: str
    name: str
    rating: float
    ratings_count: int
    rating_extracted: datetime


class RatingStore:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._db = connection

    @classmethod
    @contextmanager
    def open(cls, path: Path) -> Iterator['RatingStore']:
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(path)
        try:
            connection.execute(_SCHEMA)
            connection.commit()
            yield cls(connection)
        finally:
            connection.close()

    def add(self, files: Iterable[BookFile]) -> None:
        """Register book files; known ones keep their rating, but pick up a renamed display path."""
        self._db.executemany(
            'INSERT INTO books (path_lower, path, name) VALUES (?, ?, ?) '
            'ON CONFLICT (path_lower) DO UPDATE SET path = excluded.path, name = excluded.name',
            [(f.path_lower, f.path, f.name) for f in files],
        )
        self._db.commit()

    def pending(self, files: Iterable[BookFile]) -> list[BookFile]:
        """The files with no `rating_extracted` yet, in the given order."""
        missing = {row[0] for row in self._db.execute('SELECT path_lower FROM books WHERE rating_extracted IS NULL')}
        return [f for f in files if f.path_lower in missing]

    def record_rating(self, path_lower: str, rating: float, ratings_count: int, at: datetime) -> None:
        stamp = at.isoformat(timespec='seconds')
        self._db.execute(
            'UPDATE books SET rating = ?, ratings_count = ?, rating_extracted = ?, last_attempt = ? '
            'WHERE path_lower = ?',
            (rating, ratings_count, stamp, stamp, path_lower),
        )
        self._db.commit()

    def record_failure(self, path_lower: str, at: datetime) -> None:
        self._db.execute(
            'UPDATE books SET last_attempt = ? WHERE path_lower = ?', (at.isoformat(timespec='seconds'), path_lower)
        )
        self._db.commit()

    def extracted(self, files: Iterable[BookFile]) -> list[StoredRating]:
        """Ratings of the given files that have a `rating_extracted` timestamp, in the given order."""
        rows = {
            row[0]: row[1:]
            for row in self._db.execute(
                'SELECT path_lower, path, name, rating, ratings_count, rating_extracted FROM books '
                'WHERE rating_extracted IS NOT NULL'
            )
        }
        found = []
        for f in files:
            if f.path_lower in rows:
                path, name, rating, count, stamp = rows[f.path_lower]
                found.append(StoredRating(path, name, rating, count, datetime.fromisoformat(stamp)))
        return found
