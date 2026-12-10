"""Rate the books in a Dropbox and/or local folder with their Goodreads average rating.

Everything is kept per book in a SQLite state file (see `state.py`), so an interrupted run resumes where it stopped:
books that already have a `rating_extracted` timestamp are skipped, and a book that is both in Dropbox and on disk
is rated once.
"""

import json
import os
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

import dropbox  # type: ignore[import-untyped,unused-ignore]

from rate_my_books.goodreads import get_best_rating
from rate_my_books.importer import parse_book_file
from rate_my_books.metadata import read_embedded_isbn
from rate_my_books.openlibrary import OpenLibraryBook, OpenLibraryError, find_work
from rate_my_books.sources import list_dropbox_folder
from rate_my_books.state import FoundFile, LibraryStore, PendingBook

MAX_CONSECUTIVE_FAILURES = 5
DROPBOX = 'dropbox'
LOCAL = 'local'


@dataclass(frozen=True)
class RatedBook:
    """`rating` 0 means not found on Goodreads. `name` is "Title - Author" (or just the title)."""

    name: str
    path: str
    rating: float
    ratings_count: int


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


def _query(book: PendingBook) -> str:
    return f'{book.title} {book.author}' if book.author else book.title


def _rate(book: PendingBook, get_rating: Callable[[str], tuple[float, int]]) -> tuple[float, int]:
    """By ISBN first (an exact edition), then by title and author."""
    if book.isbn:
        rating, count = get_rating(book.isbn)
        if rating != 0:
            return rating, count
    return get_rating(_query(book))


def rate_books(
    store: LibraryStore,
    get_rating: Callable[[str], tuple[float, int]] = get_best_rating,
    lookup_work: Callable[[str, str | None, str | None], OpenLibraryBook | None] | None = find_work,
    limit: int | None = None,
    pause: float = 1.0,
    clock: Callable[[], datetime] = _now,
    max_failures: int = MAX_CONSECUTIVE_FAILURES,
) -> RunSummary:
    """Work through the pending books, saving each step as it is done.

    Each book is first looked up on Open Library (unless `lookup_work` is None) to learn its work id, which merges
    copies of one book that were filed under different names; then its rating is looked up, unless it already has
    one. A failed request leaves that step pending for the next run; after `max_failures` failures in a row the run
    stops (the site is likely throttling).
    """
    pending = store.pending()
    if lookup_work is None:
        pending = [b for b in pending if b.needs_rating]
    print(f'{store.count_books()} books, {len(pending)} to look up')
    if limit and limit > 0 and len(pending) > limit:
        print(f'Limiting to {limit} of them')
        pending = pending[:limit]
    rated = identified = merged = failed = streak = 0
    try:
        for i, book in enumerate(pending, 1):
            progress = f'[{i}/{len(pending)}] {_query(book)}'
            book_id, needs_rating = book.id, book.needs_rating
            if lookup_work is not None and book.needs_identity:
                try:
                    work = lookup_work(book.title, book.author, book.isbn)
                except OpenLibraryError as e:
                    print(f'{progress} - Open Library failed ({e}), will retry on the next run', file=sys.stderr)
                    failed += 1
                    streak += 1
                else:
                    streak = 0
                    identified += 1
                    book_id = store.record_identity(book.id, work.work_key if work else None, clock())
                    if book_id != book.id:
                        merged += 1
                        needs_rating = store.needs_rating(book_id)
                        print(f'{progress} - same work as another book, merged')
            if needs_rating and streak < max_failures:
                rating, count = _rate(book, get_rating)
                if rating < 0:
                    store.record_failure(book_id, clock())
                    failed += 1
                    streak += 1
                    print(f'{progress} - request failed, will retry on the next run')
                else:
                    store.record_rating(book_id, rating, count, clock())
                    rated += 1
                    streak = 0
                    print(f'{progress} - {rating if rating else "not found"}')
            if streak >= max_failures:
                print(f'Stopping after {streak} failed requests in a row; run again later', file=sys.stderr)
                break
            if i < len(pending):
                time.sleep(pause)
    except KeyboardInterrupt:
        print('Interrupted; progress is saved, run again to resume', file=sys.stderr)
    return RunSummary(rated=rated, identified=identified, merged=merged, failed=failed)


def rated_books(store: LibraryStore) -> list[RatedBook]:
    return [
        RatedBook(f'{r.title} - {r.author}' if r.author else r.title, r.path, r.rating, r.ratings_count)
        for r in store.rated()
    ]


def rate_library(
    access_token: str | None,
    dropbox_folder: str | None,
    local_folder: Path | None,
    state_path: Path,
    limit: int | None = None,
    identify: bool = True,
) -> list[RatedBook]:
    """Sync the given folders into the state file, rate what is pending; returns every rated book."""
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
        summary = rate_books(store, lookup_work=find_work if identify else None, limit=limit)
        print(
            f'Rated {summary.rated}, identified {summary.identified}, merged {summary.merged}, '
            f'{summary.failed} failed requests'
        )
        return rated_books(store)


def save_ratings(books: list[RatedBook], path: Path) -> None:
    path.write_text(json.dumps([asdict(b) for b in books]), encoding='utf-8')


def load_ratings(path: Path) -> list[RatedBook]:
    return [
        RatedBook(item['name'], item['path'], item['rating'], item['ratings_count'])
        for item in json.loads(path.read_text(encoding='utf-8'))
    ]
