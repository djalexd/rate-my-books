"""Resumable library state in a SQLite file: books, their identifiers, and where their files are.

A *book* carries the rating and the `rating_extracted` timestamp. Its files are *locations* (a Dropbox path or a
local path), so a book that is both in Dropbox and on disk is rated once. A new file is matched to a known book by
ISBN, then by normalized title and author, then by a close title (same numbers, compatible author). Open Library
work ids are recorded as *identifiers*; two books that turn out to share one are merged.
"""

import re
import sqlite3
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from rapidfuzz import fuzz, process

from rate_my_books.text import normalize

DEFAULT_STATE_PATH = Path('.cache/state.sqlite')
SCHEMA_VERSION = 2
TITLE_MATCH = 90  # fuzz.ratio of normalized titles
AUTHOR_MATCH = 85  # fuzz.token_sort_ratio of normalized authors ("Brown Dan" == "Dan Brown")

ISBN = 'isbn'
OL_WORK = 'ol_work'

_SCHEMA = """
CREATE TABLE books (
    id               INTEGER PRIMARY KEY,
    title            TEXT NOT NULL,
    author           TEXT,
    match_key        TEXT NOT NULL UNIQUE,  -- normalized "title|author"
    rating           REAL,                  -- 0 = not found on Goodreads
    ratings_count    INTEGER,
    rating_extracted TEXT,                  -- ISO timestamp; NULL until the rating was looked up
    identified_at    TEXT,                  -- ISO timestamp; NULL until Open Library was asked for the work
    last_attempt     TEXT                   -- ISO timestamp of the last lookup, successful or not
);
CREATE TABLE identifiers (
    scheme  TEXT NOT NULL,                  -- 'isbn' (ISBN-13) or 'ol_work' (/works/OL...W)
    value   TEXT NOT NULL,
    book_id INTEGER NOT NULL REFERENCES books (id),
    PRIMARY KEY (scheme, value)
);
CREATE TABLE locations (
    source     TEXT NOT NULL,               -- 'dropbox' or 'local'
    path_key   TEXT NOT NULL,               -- case-folded where the file system ignores case
    path       TEXT NOT NULL,
    folder_key TEXT NOT NULL,               -- the listed folder, to notice files that were removed
    book_id    INTEGER NOT NULL REFERENCES books (id),
    seen_at    TEXT NOT NULL,
    PRIMARY KEY (source, path_key)
);
CREATE INDEX locations_book ON locations (book_id);
CREATE INDEX identifiers_book ON identifiers (book_id);
"""


class StateError(Exception):
    """The state file cannot be used."""


@dataclass(frozen=True)
class FoundFile:
    """A book file found in a listed folder."""

    path_key: str
    path: str
    title: str
    author: str | None


@dataclass(frozen=True)
class PendingBook:
    id: int
    title: str
    author: str | None
    isbn: str | None
    needs_identity: bool
    needs_rating: bool


@dataclass(frozen=True)
class RatedEntry:
    title: str
    author: str | None
    path: str  # one of the book's files
    rating: float
    ratings_count: int
    rating_extracted: datetime


@dataclass(frozen=True)
class SyncResult:
    new: int
    removed: int


def match_key(title: str, author: str | None) -> str:
    return f'{normalize(title)}|{normalize(author or "")}'


def _numbers(text: str) -> list[str]:
    return re.findall(r'\d+', text)


def _stamp(at: datetime) -> str:
    return at.isoformat(timespec='seconds')


class LibraryStore:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._db = connection

    @classmethod
    @contextmanager
    def open(cls, path: Path) -> Iterator['LibraryStore']:
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(path)
        try:
            version = connection.execute('PRAGMA user_version').fetchone()[0]
            if version == 0:
                if connection.execute("SELECT 1 FROM sqlite_master WHERE name = 'books'").fetchone():
                    raise StateError(f'{path} was written by an older version; delete it to start over')
                connection.executescript(_SCHEMA + f'PRAGMA user_version = {SCHEMA_VERSION};')
            elif version != SCHEMA_VERSION:
                raise StateError(f'{path} has schema version {version}, expected {SCHEMA_VERSION}')
            yield cls(connection)
        finally:
            connection.close()

    # --- locations and matching -------------------------------------------------------------------------------

    def _book_by_identifier(self, scheme: str, value: str) -> int | None:
        row = self._db.execute('SELECT book_id FROM identifiers WHERE scheme = ? AND value = ?', (scheme, value))
        found = row.fetchone()
        return int(found[0]) if found else None

    def _match_index(self) -> dict[int, tuple[str, str]]:
        """Normalized (title, author) of every book, read back from `match_key`."""
        index = {}
        for book_id, key in self._db.execute('SELECT id, match_key FROM books'):
            title, _, author = key.partition('|')
            index[int(book_id)] = (title, author)
        return index

    @staticmethod
    def _similar_book(index: dict[int, tuple[str, str]], title: str, author: str | None) -> int | None:
        wanted_title, wanted_author = normalize(title), normalize(author or '')
        hits = process.extract(
            wanted_title,
            {book_id: t for book_id, (t, _) in index.items()},
            scorer=fuzz.ratio,
            score_cutoff=TITLE_MATCH,
            limit=None,
        )
        for _, _, book_id in sorted(hits, key=lambda hit: -hit[1]):
            known_title, known_author = index[book_id]
            if _numbers(known_title) != _numbers(wanted_title):
                continue  # "Abatia 2" is not "Abatia 3"
            if wanted_author and known_author and fuzz.token_sort_ratio(wanted_author, known_author) < AUTHOR_MATCH:
                continue
            return int(book_id)
        return None

    def _resolve(self, found: FoundFile, isbn: str | None, index: dict[int, tuple[str, str]]) -> int:
        key = match_key(found.title, found.author)
        book_id = self._book_by_identifier(ISBN, isbn) if isbn else None
        if book_id is None:
            exact = self._db.execute('SELECT id FROM books WHERE match_key = ?', (key,)).fetchone()
            book_id = int(exact[0]) if exact else self._similar_book(index, found.title, found.author)
        if book_id is None:
            cursor = self._db.execute(
                'INSERT INTO books (title, author, match_key) VALUES (?, ?, ?)', (found.title, found.author, key)
            )
            book_id = int(cursor.lastrowid or 0)
            title, _, author = key.partition('|')
            index[book_id] = (title, author)
        if isbn:
            self._db.execute(
                'INSERT OR IGNORE INTO identifiers (scheme, value, book_id) VALUES (?, ?, ?)', (ISBN, isbn, book_id)
            )
        return book_id

    def sync(
        self,
        source: str,
        folder_key: str,
        files: Sequence[FoundFile],
        at: datetime,
        isbn_of: Callable[[FoundFile], str | None] = lambda _: None,
    ) -> SyncResult:
        """Record the files listed in a folder: new ones are matched to a book (or create one), files that are no
        longer there are forgotten. `isbn_of` is only called for files not seen before."""
        stamp = _stamp(at)
        known = {
            row[0]
            for row in self._db.execute(
                'SELECT path_key FROM locations WHERE source = ? AND folder_key = ?', (source, folder_key)
            )
        }
        known_anywhere = {
            row[0] for row in self._db.execute('SELECT path_key FROM locations WHERE source = ?', (source,))
        }
        index = self._match_index()
        new = 0
        for found in files:
            if found.path_key in known_anywhere:
                self._db.execute(
                    'UPDATE locations SET path = ?, folder_key = ?, seen_at = ? WHERE source = ? AND path_key = ?',
                    (found.path, folder_key, stamp, source, found.path_key),
                )
                continue
            book_id = self._resolve(found, isbn_of(found), index)
            self._db.execute(
                'INSERT INTO locations (source, path_key, path, folder_key, book_id, seen_at) '
                'VALUES (?, ?, ?, ?, ?, ?)',
                (source, found.path_key, found.path, folder_key, book_id, stamp),
            )
            known_anywhere.add(found.path_key)
            new += 1
        gone = known - {f.path_key for f in files}
        self._db.executemany(
            'DELETE FROM locations WHERE source = ? AND path_key = ?', [(source, key) for key in sorted(gone)]
        )
        self._db.commit()
        return SyncResult(new=new, removed=len(gone))

    # --- work to do -------------------------------------------------------------------------------------------

    def pending(self) -> list[PendingBook]:
        """Books with a file that still need an Open Library work or a rating, oldest first."""
        rows = self._db.execute(
            'SELECT b.id, b.title, b.author, b.identified_at IS NULL, b.rating_extracted IS NULL, '
            "(SELECT MIN(value) FROM identifiers i WHERE i.book_id = b.id AND i.scheme = 'isbn') "
            'FROM books b WHERE (b.identified_at IS NULL OR b.rating_extracted IS NULL) '
            'AND EXISTS (SELECT 1 FROM locations l WHERE l.book_id = b.id) ORDER BY b.id'
        )
        return [
            PendingBook(int(r[0]), r[1], r[2], r[5], needs_identity=bool(r[3]), needs_rating=bool(r[4])) for r in rows
        ]

    def count_books(self) -> int:
        row = self._db.execute('SELECT COUNT(DISTINCT book_id) FROM locations').fetchone()
        return int(row[0])

    def needs_rating(self, book_id: int) -> bool:
        row = self._db.execute('SELECT rating_extracted IS NULL FROM books WHERE id = ?', (book_id,)).fetchone()
        return bool(row and row[0])

    # --- results ----------------------------------------------------------------------------------------------

    def record_identity(self, book_id: int, work_key: str | None, at: datetime) -> int:
        """Mark the book as looked up on Open Library; returns the id it lives on (another one when merged)."""
        self._db.execute('UPDATE books SET identified_at = ? WHERE id = ?', (_stamp(at), book_id))
        if work_key is None:
            self._db.commit()
            return book_id
        other = self._book_by_identifier(OL_WORK, work_key)
        if other is None:
            self._db.execute(
                'INSERT INTO identifiers (scheme, value, book_id) VALUES (?, ?, ?)', (OL_WORK, work_key, book_id)
            )
            self._db.commit()
            return book_id
        survivor = self._merge(book_id, other) if other != book_id else book_id
        self._db.commit()
        return survivor

    def _merge(self, a: int, b: int) -> int:
        """Fold one book into the other (the rated one, else the older one) and return the survivor."""
        rated = {
            int(row[0])
            for row in self._db.execute(
                'SELECT id FROM books WHERE id IN (?, ?) AND rating_extracted IS NOT NULL', (a, b)
            )
        }
        keep, drop = (a, b) if (a in rated) > (b in rated) or ((a in rated) == (b in rated) and a < b) else (b, a)
        # both books are identified by now (they share a work id), so only files and identifiers move over
        self._db.execute('UPDATE locations SET book_id = ? WHERE book_id = ?', (keep, drop))
        self._db.execute('UPDATE identifiers SET book_id = ? WHERE book_id = ?', (keep, drop))
        self._db.execute('DELETE FROM books WHERE id = ?', (drop,))
        return keep

    def record_rating(self, book_id: int, rating: float, ratings_count: int, at: datetime) -> None:
        stamp = _stamp(at)
        self._db.execute(
            'UPDATE books SET rating = ?, ratings_count = ?, rating_extracted = ?, last_attempt = ? WHERE id = ?',
            (rating, ratings_count, stamp, stamp, book_id),
        )
        self._db.commit()

    def record_failure(self, book_id: int, at: datetime) -> None:
        self._db.execute('UPDATE books SET last_attempt = ? WHERE id = ?', (_stamp(at), book_id))
        self._db.commit()

    def rated(self) -> list[RatedEntry]:
        """Books with a `rating_extracted` timestamp and at least one file, oldest first."""
        rows = self._db.execute(
            'SELECT b.title, b.author, MIN(l.path), b.rating, b.ratings_count, b.rating_extracted '
            'FROM books b JOIN locations l ON l.book_id = b.id '
            'WHERE b.rating_extracted IS NOT NULL GROUP BY b.id ORDER BY b.id'
        )
        return [RatedEntry(r[0], r[1], r[2], r[3], r[4], datetime.fromisoformat(r[5])) for r in rows]

    def identifiers(self, book_id: int) -> dict[str, str]:
        rows = self._db.execute(
            'SELECT scheme, MIN(value) FROM identifiers WHERE book_id = ? GROUP BY scheme', (book_id,)
        )
        return {r[0]: r[1] for r in rows}
