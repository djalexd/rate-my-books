"""Resumable library state in a SQLite file: books, their identifiers, and where their files are.

A *book* carries the rating and the `rating_extracted` timestamp. Each ingestion step's answer for a book is kept in
*ratings* (a rating, or NULL when the step found none; the row also marks the step as done for that book) and the raw
genre tags it found in *tags*; the book takes the rating with the most ratings. Its files are *locations* (a Dropbox
path or a local path), so a book that is both in Dropbox and on disk is rated once. A new file is matched to a book by
ISBN, then by normalized title and author, then by a close title (same numbers, compatible author). Open Library
work ids are recorded as *identifiers*; two books that turn out to share one are merged.

Languages belong to files, not books (one book may be there in English and in Romanian): a location keeps the
language detected from the file (a cache, filled in once per file) and the one the user confirmed with `check`.
"""

import re
import sqlite3
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from rapidfuzz import fuzz, process

from rate_my_books.text import normalize

DEFAULT_STATE_PATH = Path('.cache/state.sqlite')
SCHEMA_VERSION = 5
TITLE_MATCH = 90  # fuzz.ratio of normalized titles
AUTHOR_MATCH = 85  # fuzz.token_sort_ratio of normalized authors ("Brown Dan" == "Dan Brown")

ISBN = 'isbn'
OL_WORK = 'ol_work'

_RATINGS_SCHEMA = """
CREATE TABLE ratings (
    book_id       INTEGER NOT NULL REFERENCES books (id),
    source        TEXT NOT NULL,
    rating        REAL,                     -- NULL: the source does not know the book
    ratings_count INTEGER,
    extracted_at  TEXT NOT NULL,
    PRIMARY KEY (book_id, source)
);
"""

_TAGS_SCHEMA = """
CREATE TABLE tags (
    book_id INTEGER NOT NULL REFERENCES books (id),
    source  TEXT NOT NULL,                  -- the step, or 'step:detail' (e.g. 'openlibrary:author')
    tag     TEXT NOT NULL,                  -- as the source wrote it, lowercased; genres.py maps it to a genre
    PRIMARY KEY (book_id, source, tag)
);
"""

# v4 -> v5: the language of each file.
_UPGRADE_FROM_4 = """
ALTER TABLE locations ADD COLUMN detected_language TEXT;
ALTER TABLE locations ADD COLUMN detected_by TEXT;
ALTER TABLE locations ADD COLUMN confirmed_language TEXT;
ALTER TABLE locations ADD COLUMN confirmed_name TEXT;
"""

# v3 -> v4: genre tags. The Open Library step ran without keeping its subjects, so its answers are dropped and it
# runs again; the other sources' answers and every book's rating are kept.
_UPGRADE_FROM_3 = (
    _TAGS_SCHEMA
    + """
DELETE FROM ratings WHERE source = 'openlibrary';
"""
)

# v2 -> v3: per-source ratings. v2 ratings came from scraping the Goodreads search page, which Goodreads now
# answers with a bot challenge, so they are dropped and looked up again; files and identifiers are kept.
_UPGRADE_FROM_2 = (
    _RATINGS_SCHEMA
    + """
ALTER TABLE books ADD COLUMN rating_source TEXT;
UPDATE books SET rating = NULL, ratings_count = NULL, rating_extracted = NULL;
"""
)

_SCHEMA = (
    """
CREATE TABLE books (
    id               INTEGER PRIMARY KEY,
    title            TEXT NOT NULL,
    author           TEXT,
    match_key        TEXT NOT NULL UNIQUE,  -- normalized "title|author"
    rating           REAL,                  -- the chosen source's rating; 0 = no source found the book
    ratings_count    INTEGER,
    rating_source    TEXT,                  -- 'openlibrary', 'goodreads', 'googlebooks'
    rating_extracted TEXT,                  -- ISO timestamp; NULL until every source answered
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
    detected_language  TEXT,                -- ISO 639-1; NULL: not looked at yet, '': could not tell
    detected_by        TEXT,                -- 'text', 'metadata' or 'title'
    confirmed_language TEXT,                -- what the user said in `check`; wins over the others
    confirmed_name     TEXT,                -- a file name the user kept in `check`, though `normalize` differs
    PRIMARY KEY (source, path_key)
);
CREATE INDEX locations_book ON locations (book_id);
CREATE INDEX identifiers_book ON identifiers (book_id);
"""
    + _RATINGS_SCHEMA
    + _TAGS_SCHEMA
)


_UPGRADES = {2: _UPGRADE_FROM_2, 3: _UPGRADE_FROM_3, 4: _UPGRADE_FROM_4}  # from version n to n + 1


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
    answered: frozenset[str] = frozenset()  # steps that already answered for this book
    rated: bool = False  # has a `rating_extracted` timestamp


@dataclass(frozen=True)
class RatedEntry:
    book_id: int
    title: str
    author: str | None
    path: str  # one of the book's files
    rating: float
    ratings_count: int
    rating_source: str | None
    rating_extracted: datetime


@dataclass(frozen=True)
class Chosen:
    """The rating a book ended up with; `source` None and rating 0 when no source knew it."""

    source: str | None
    rating: float
    ratings_count: int


@dataclass(frozen=True)
class FileRecord:
    """What the state knows about one file: its book, its language, a name the user kept."""

    source: str
    path_key: str
    path: str
    book_id: int
    detected: str | None  # None: not looked at yet; '': could not tell
    detected_by: str | None
    confirmed: str | None
    confirmed_name: str | None = None


@dataclass(frozen=True)
class SyncResult:
    new: int
    removed: int


def match_key(title: str, author: str | None) -> str:
    return f'{normalize(title)}|{normalize(author or "")}'


_ROMAN = re.compile(r'(?=[ivxl])l?x{0,3}(ix|iv|v?i{0,3})')
_ROMAN_VALUES = {'i': 1, 'v': 5, 'x': 10, 'l': 50}
_VOLUME_WORDS = frozenset({'vol', 'volum', 'volumul', 'partea', 'cartea', 'tomul', 'part', 'book', 'volume'})


def _roman(token: str) -> int | None:
    if not _ROMAN.fullmatch(token):
        return None
    values = [_ROMAN_VALUES[c] for c in token]
    return sum(-v if i + 1 < len(values) and v < values[i + 1] else v for i, v in enumerate(values))


def _numbers(text: str) -> list[str]:
    """The numbers in a normalized title, Roman ones too ('winnetou vol ii' -> ['2']). A one-letter Roman numeral
    ('i', 'v', also a Romanian word) only counts after a word like 'vol' or at the end."""
    tokens = text.split()
    numbers = []
    for i, token in enumerate(tokens):
        if token.isdigit():
            numbers.append(str(int(token)))
        elif (value := _roman(token)) and (len(token) > 1 or i == len(tokens) - 1 or tokens[i - 1] in _VOLUME_WORDS):
            numbers.append(str(value))
    return numbers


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
            elif version in _UPGRADES:
                upgrade = ''.join(_UPGRADES[v] for v in range(version, SCHEMA_VERSION))
                connection.executescript('BEGIN;' + upgrade + f'PRAGMA user_version = {SCHEMA_VERSION}; COMMIT;')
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

    # --- files: languages and names -----------------------------------------------------------------------------------

    def files(self, source: str | None = None, folder_key: str | None = None) -> list[FileRecord]:
        """Every file (of a source, of a listed folder), ordered by path."""
        query = (
            'SELECT source, path_key, path, book_id, detected_language, detected_by, confirmed_language, '
            'confirmed_name '
            'FROM locations WHERE (? IS NULL OR source = ?) AND (? IS NULL OR folder_key = ?) ORDER BY path'
        )
        rows = self._db.execute(query, (source, source, folder_key, folder_key))
        return [FileRecord(r[0], r[1], r[2], int(r[3]), r[4], r[5], r[6], r[7]) for r in rows]

    def record_detected_language(self, source: str, path_key: str, language: str | None, by: str | None) -> None:
        """Cache what detection said about a file; `language` None means it could not tell."""
        self._db.execute(
            'UPDATE locations SET detected_language = ?, detected_by = ? WHERE source = ? AND path_key = ?',
            (language or '', by if language else None, source, path_key),
        )
        self._db.commit()

    def confirm_language(self, source: str, path_key: str, language: str) -> None:
        self._db.execute(
            'UPDATE locations SET confirmed_language = ? WHERE source = ? AND path_key = ?',
            (language, source, path_key),
        )
        self._db.commit()

    def confirm_name(self, source: str, path_key: str, name: str) -> None:
        self._db.execute(
            'UPDATE locations SET confirmed_name = ? WHERE source = ? AND path_key = ?', (name, source, path_key)
        )
        self._db.commit()

    def split_location(self, source: str, path_key: str, title: str, author: str | None) -> int:
        """The file is another book than the one it was matched to: give it its own (an existing book with the same
        title and author, else a new unrated one, which the next `rate` rates). Returns the book's id."""
        key = match_key(title, author)
        found = self._db.execute('SELECT id FROM books WHERE match_key = ?', (key,)).fetchone()
        if found:
            book_id = int(found[0])
        else:
            cursor = self._db.execute(
                'INSERT INTO books (title, author, match_key) VALUES (?, ?, ?)', (title, author, key)
            )
            book_id = int(cursor.lastrowid or 0)
        self._db.execute(
            'UPDATE locations SET book_id = ? WHERE source = ? AND path_key = ?', (book_id, source, path_key)
        )
        self._db.commit()
        return book_id

    def forget_location(self, source: str, path_key: str) -> None:
        """The file was moved out of its folder."""
        self._db.execute('DELETE FROM locations WHERE source = ? AND path_key = ?', (source, path_key))
        self._db.commit()

    def move_location(self, source: str, path_key: str, new_path_key: str, new_path: str) -> None:
        """A file was renamed: keep its book, detected and confirmed language under the new name."""
        self._db.execute(
            'UPDATE locations SET path_key = ?, path = ? WHERE source = ? AND path_key = ?',
            (new_path_key, new_path, source, path_key),
        )
        self._db.commit()

    # --- work to do -------------------------------------------------------------------------------------------

    def pending(self, steps: Sequence[str]) -> list[PendingBook]:
        """Books with a file for which some of `steps` has not answered yet, oldest first."""
        rows = self._db.execute(
            'SELECT b.id, b.title, b.author, b.rating_extracted IS NOT NULL, '
            "(SELECT MIN(value) FROM identifiers i WHERE i.book_id = b.id AND i.scheme = 'isbn') "
            'FROM books b WHERE EXISTS (SELECT 1 FROM locations l WHERE l.book_id = b.id) ORDER BY b.id'
        )
        books = []
        for r in rows.fetchall():
            answered = self.answered(int(r[0]))
            if not set(steps) <= answered:
                books.append(PendingBook(int(r[0]), r[1], r[2], r[4], answered=answered, rated=bool(r[3])))
        return books

    def answered(self, book_id: int) -> frozenset[str]:
        return frozenset(row[0] for row in self._db.execute('SELECT source FROM ratings WHERE book_id = ?', (book_id,)))

    def is_rated(self, book_id: int) -> bool:
        row = self._db.execute('SELECT rating_extracted IS NOT NULL FROM books WHERE id = ?', (book_id,)).fetchone()
        return bool(row and row[0])

    def count_books(self) -> int:
        row = self._db.execute('SELECT COUNT(DISTINCT book_id) FROM locations').fetchone()
        return int(row[0])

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
        self._db.execute('UPDATE OR IGNORE ratings SET book_id = ? WHERE book_id = ?', (keep, drop))
        self._db.execute('DELETE FROM ratings WHERE book_id = ?', (drop,))  # sources both books had
        self._db.execute('UPDATE OR IGNORE tags SET book_id = ? WHERE book_id = ?', (keep, drop))
        self._db.execute('DELETE FROM tags WHERE book_id = ?', (drop,))
        self._db.execute('DELETE FROM books WHERE id = ?', (drop,))
        return keep

    def record_source_rating(
        self,
        book_id: int,
        source: str,
        rating: float | None,
        ratings_count: int | None,
        at: datetime,
        tags: Mapping[str, Sequence[str]] | None = None,
    ) -> None:
        """One step's answer for the book: `rating` None means it does not know the book; `tags` are the raw genre
        tags it found, by label (the step's name, or 'step:detail'). Replaces the step's earlier answer and tags."""
        self._db.execute(
            'INSERT OR REPLACE INTO ratings (book_id, source, rating, ratings_count, extracted_at) '
            'VALUES (?, ?, ?, ?, ?)',
            (book_id, source, rating, ratings_count, _stamp(at)),
        )
        self._db.execute(
            "DELETE FROM tags WHERE book_id = ? AND (source = ? OR source LIKE ? || ':%')", (book_id, source, source)
        )
        self._db.executemany(
            'INSERT OR IGNORE INTO tags (book_id, source, tag) VALUES (?, ?, ?)',
            [(book_id, label, tag.lower()) for label, found in (tags or {}).items() for tag in found if tag.strip()],
        )
        self._db.execute('UPDATE books SET last_attempt = ? WHERE id = ?', (_stamp(at), book_id))
        self._db.commit()

    def finish_rating(self, book_id: int, at: datetime, preference: Sequence[str] = ()) -> 'Chosen':
        """Every source answered: the book takes the rating with the most ratings (ties go to the source listed
        first in `preference`), or 0 when none found it, and gets its `rating_extracted` timestamp."""
        order = {source: i for i, source in enumerate(preference)}
        found = [
            (r[0], float(r[1]), int(r[2] or 0))
            for r in self._db.execute(
                'SELECT source, rating, ratings_count FROM ratings WHERE book_id = ? AND rating IS NOT NULL', (book_id,)
            )
        ]
        best = min(found, key=lambda f: (-f[2], order.get(f[0], len(order))), default=None)
        source, rating, count = best if best else (None, 0.0, 0)
        stamp = _stamp(at)
        self._db.execute(
            'UPDATE books SET rating = ?, ratings_count = ?, rating_source = ?, rating_extracted = ?, last_attempt = ? '
            'WHERE id = ?',
            (rating, count, source, stamp, stamp, book_id),
        )
        self._db.commit()
        return Chosen(source, rating, count)

    def record_failure(self, book_id: int, at: datetime) -> None:
        self._db.execute('UPDATE books SET last_attempt = ? WHERE id = ?', (_stamp(at), book_id))
        self._db.commit()

    def rated(self) -> list[RatedEntry]:
        """Books with a `rating_extracted` timestamp and at least one file, oldest first."""
        rows = self._db.execute(
            'SELECT b.id, b.title, b.author, MIN(l.path), b.rating, b.ratings_count, b.rating_source, '
            'b.rating_extracted FROM books b JOIN locations l ON l.book_id = b.id '
            'WHERE b.rating_extracted IS NOT NULL GROUP BY b.id ORDER BY b.id'
        )
        return [RatedEntry(int(r[0]), r[1], r[2], r[3], r[4], r[5], r[6], datetime.fromisoformat(r[7])) for r in rows]

    def book_tags(self, book_id: int) -> dict[str, list[str]]:
        found: dict[str, list[str]] = {}
        for source, tag in self._db.execute(
            'SELECT source, tag FROM tags WHERE book_id = ? ORDER BY source, tag', (book_id,)
        ):
            found.setdefault(source, []).append(tag)
        return found

    def books_with_files(self) -> set[int]:
        return {int(row[0]) for row in self._db.execute('SELECT DISTINCT book_id FROM locations')}

    def tags(self) -> dict[int, dict[str, list[str]]]:
        """Raw genre tags of every book, by source label."""
        found: dict[int, dict[str, list[str]]] = {}
        for book_id, source, tag in self._db.execute(
            'SELECT book_id, source, tag FROM tags ORDER BY book_id, source, tag'
        ):
            found.setdefault(int(book_id), {}).setdefault(source, []).append(tag)
        return found

    def identifiers(self, book_id: int) -> dict[str, str]:
        rows = self._db.execute(
            'SELECT scheme, MIN(value) FROM identifiers WHERE book_id = ? GROUP BY scheme', (book_id,)
        )
        return {r[0]: r[1] for r in rows}
