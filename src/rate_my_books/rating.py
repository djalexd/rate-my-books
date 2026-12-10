"""Rate the books in a Dropbox and/or local folder from several rating sources.

Everything is kept per book in a SQLite state file (see `state.py`), so an interrupted run resumes where it stopped:
books that already have a `rating_extracted` timestamp are skipped, each source's answer is saved as it comes in
(so only the sources that failed are asked again), and a book that is both in Dropbox and on disk is rated once.

Sources: Open Library (its work lookup also finds copies of one book filed under different names), Goodreads (the
autocomplete endpoint) and Google Books (needs an API key). A book takes the rating with the most ratings.
"""

import json
import os
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

import dropbox  # type: ignore[import-untyped,unused-ignore]

from rate_my_books import goodreads
from rate_my_books.googlebooks import GoogleBooks
from rate_my_books.importer import parse_book_file
from rate_my_books.lookup import Found, LookupFailed
from rate_my_books.metadata import read_embedded_isbn
from rate_my_books.openlibrary import OpenLibraryBook, OpenLibraryError, find_work
from rate_my_books.sources import list_dropbox_folder
from rate_my_books.state import FoundFile, LibraryStore, PendingBook

MAX_CONSECUTIVE_FAILURES = 5
DROPBOX = 'dropbox'
LOCAL = 'local'

OPENLIBRARY = 'openlibrary'
GOODREADS = 'goodreads'
GOOGLEBOOKS = 'googlebooks'
ALL_SOURCES = (OPENLIBRARY, GOODREADS, GOOGLEBOOKS)
PREFERENCE = (GOODREADS, GOOGLEBOOKS, OPENLIBRARY)  # on equal rating counts

Lookup = Callable[[str, str | None, str | None], Found | None]
WorkLookup = Callable[[str, str | None, str | None], OpenLibraryBook | None]


@dataclass(frozen=True)
class RatedBook:
    """`rating` 0 means no source found the book. `name` is "Title - Author" (or just the title)."""

    name: str
    path: str
    rating: float
    ratings_count: int
    source: str | None = None  # where the rating comes from ('goodreads', ...); older files have none


@dataclass(frozen=True)
class RunSummary:
    rated: int = 0
    identified: int = 0
    merged: int = 0
    failed: int = 0


def _now() -> datetime:
    return datetime.now(UTC)


def dropbox_files(client: dropbox.Dropbox, folder: str) -> list[FoundFile]:
    found = []
    for entry in list_dropbox_folder(client, folder):
        book = parse_book_file(entry.path_display)
        if book is not None:
            found.append(FoundFile(entry.path_lower, entry.path_display, book.title, book.author))
    return found


def dropbox_folder_key(folder: str) -> str:
    return '/' + folder.strip('/').lower()


def local_files(folder: Path) -> list[FoundFile]:
    found = []
    for path in sorted(p for p in folder.iterdir() if p.is_file()):
        book = parse_book_file(path.name)
        if book is not None:
            resolved = str(path.resolve())
            found.append(FoundFile(os.path.normcase(resolved), resolved, book.title, book.author))
    return found


def local_folder_key(folder: Path) -> str:
    return os.path.normcase(str(folder.resolve()))


def _label(book: PendingBook) -> str:
    return f'{book.title} - {book.author}' if book.author else book.title


class _Streaks:
    """Failures in a row per source; a source that keeps failing is left out for the rest of the run."""

    def __init__(self, names: Sequence[str], limit: int) -> None:
        self._count = dict.fromkeys(names, 0)
        self._limit = limit

    def off(self, name: str) -> bool:
        return self._count[name] >= self._limit

    def all_off(self) -> bool:
        return all(self.off(name) for name in self._count)

    def ok(self, name: str) -> None:
        self._count[name] = 0

    def failed(self, name: str) -> None:
        self._count[name] += 1
        if self.off(name):
            print(
                f'{name} failed {self._limit} times in a row; leaving it out for the rest of this run', file=sys.stderr
            )


def rate_books(
    store: LibraryStore,
    sources: Mapping[str, Lookup],
    lookup_work: WorkLookup | None = find_work,
    limit: int | None = None,
    pause: float = 1.0,
    clock: Callable[[], datetime] = _now,
    max_failures: int = MAX_CONSECUTIVE_FAILURES,
) -> RunSummary:
    """Work through the pending books, saving every answer as it comes in.

    With `lookup_work`, each book is looked up on Open Library once: the work id merges copies of one book, and its
    rating counts as the `openlibrary` source. Then every source in `sources` that has not answered for the book yet
    is asked. Once all have answered (found or not), the book takes the rating with the most ratings and gets its
    `rating_extracted` timestamp; if one failed, the book stays pending and only that source is asked next run.
    """
    names = [*([OPENLIBRARY] if lookup_work else []), *sources]
    pending = [b for b in store.pending() if b.needs_rating or (lookup_work and b.needs_identity)]
    print(f'{store.count_books()} books, {len(pending)} to look up ({", ".join(names) or "no sources"})')
    if limit and limit > 0 and len(pending) > limit:
        print(f'Limiting to {limit} of them')
        pending = pending[:limit]
    streaks = _Streaks(names, max_failures)
    rated = identified = merged = failed = 0
    try:
        for i, book in enumerate(pending, 1):
            if streaks.all_off():
                print('Every source keeps failing; stopping, run again later', file=sys.stderr)
                break
            progress = f'[{i}/{len(pending)}] {_label(book)}'
            book_id, needs_rating, answered = book.id, book.needs_rating, set(book.answered)
            complete = True

            ask_open_library = book.needs_identity or (needs_rating and OPENLIBRARY not in answered)
            if lookup_work is not None and ask_open_library:
                if streaks.off(OPENLIBRARY):
                    complete = False
                else:
                    try:
                        work = lookup_work(book.title, book.author, book.isbn)
                    except OpenLibraryError as e:
                        print(f'{progress} - {e}', file=sys.stderr)
                        streaks.failed(OPENLIBRARY)
                        failed += 1
                        complete = False
                    else:
                        streaks.ok(OPENLIBRARY)
                        if book.needs_identity:
                            identified += 1
                            survivor = store.record_identity(book_id, work.work_key if work else None, clock())
                            if survivor != book_id:
                                merged += 1
                                book_id, needs_rating = survivor, store.needs_rating(survivor)
                                answered = set(store.answered(survivor))
                                print(f'{progress} - same work as another book, merged')
                        if needs_rating and OPENLIBRARY not in answered:
                            rating = work.rating if work else None
                            count = work.rating_count if work and rating is not None else None
                            store.record_source_rating(book_id, OPENLIBRARY, rating, count, clock())
                            answered.add(OPENLIBRARY)

            if needs_rating:
                for name, lookup in sources.items():
                    if name in answered:
                        continue
                    if streaks.off(name):
                        complete = False
                        continue
                    try:
                        found = lookup(book.title, book.author, book.isbn)
                    except LookupFailed as e:
                        print(f'{progress} - {e}', file=sys.stderr)
                        streaks.failed(name)
                        failed += 1
                        complete = False
                        continue
                    streaks.ok(name)
                    rating, count = (found.rating, found.ratings_count) if found else (None, None)
                    store.record_source_rating(book_id, name, rating, count, clock())
                    answered.add(name)
                if complete:
                    chosen = store.finish_rating(book_id, clock(), PREFERENCE)
                    rated += 1
                    detail = (
                        f'{chosen.rating:.2f} ({chosen.source}, {chosen.ratings_count} ratings)'
                        if chosen.source
                        else 'not found'
                    )
                    print(f'{progress} - {detail}')
                else:
                    store.record_failure(book_id, clock())
                    print(f'{progress} - incomplete, the failed sources are asked again on the next run')
            if i < len(pending):
                time.sleep(pause)
    except KeyboardInterrupt:
        print('Interrupted; progress is saved, run again to resume', file=sys.stderr)
    return RunSummary(rated=rated, identified=identified, merged=merged, failed=failed)


def rated_books(store: LibraryStore) -> list[RatedBook]:
    return [
        RatedBook(
            f'{r.title} - {r.author}' if r.author else r.title, r.path, r.rating, r.ratings_count, r.rating_source
        )
        for r in store.rated()
    ]


def rate_library(
    access_token: str | None,
    dropbox_folder: str | None,
    local_folder: Path | None,
    state_path: Path,
    limit: int | None = None,
    sources: Sequence[str] = ALL_SOURCES,
    google_api_key: str | None = None,
) -> list[RatedBook]:
    """Sync the given folders into the state file, rate what is pending; returns every rated book."""
    lookups: dict[str, Lookup] = {}
    if GOODREADS in sources:
        lookups[GOODREADS] = goodreads.lookup
    if GOOGLEBOOKS in sources:
        if google_api_key:
            lookups[GOOGLEBOOKS] = GoogleBooks(google_api_key).lookup
        else:
            print('Leaving out Google Books: set GOOGLE_BOOKS_API_KEY to use it', file=sys.stderr)
    with LibraryStore.open(state_path) as store:
        now = _now()
        if dropbox_folder is not None:
            files = dropbox_files(dropbox.Dropbox(access_token), dropbox_folder)
            synced = store.sync(DROPBOX, dropbox_folder_key(dropbox_folder), files, now)
            print(f'Dropbox {dropbox_folder}: {len(files)} book files, {synced.new} new, {synced.removed} gone')
        if local_folder is not None:
            files = local_files(local_folder)
            synced = store.sync(
                LOCAL, local_folder_key(local_folder), files, now, isbn_of=lambda f: read_embedded_isbn(Path(f.path))
            )
            print(f'{local_folder}: {len(files)} book files, {synced.new} new, {synced.removed} gone')
        summary = rate_books(store, lookups, lookup_work=find_work if OPENLIBRARY in sources else None, limit=limit)
        print(
            f'Rated {summary.rated}, identified {summary.identified}, merged {summary.merged}, '
            f'{summary.failed} failed requests'
        )
        return rated_books(store)


def save_ratings(books: list[RatedBook], path: Path) -> None:
    path.write_text(json.dumps([asdict(b) for b in books]), encoding='utf-8')


def load_ratings(path: Path) -> list[RatedBook]:
    return [
        RatedBook(item['name'], item['path'], item['rating'], item['ratings_count'], item.get('source'))
        for item in json.loads(path.read_text(encoding='utf-8'))
    ]
