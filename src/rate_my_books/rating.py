"""Rate the books in a Dropbox folder with their Goodreads average rating.

Progress is kept per book in a SQLite state file (see `state.py`), so an interrupted run resumes where it stopped:
books that already have a `rating_extracted` timestamp are skipped.
"""

import json
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

import dropbox  # type: ignore[import-untyped,unused-ignore]

from rate_my_books.goodreads import get_best_rating
from rate_my_books.sources import list_dropbox_folder
from rate_my_books.state import BookFile, RatingStore

BOOK_EXTENSION = '.mobi'
MAX_CONSECUTIVE_FAILURES = 5


@dataclass(frozen=True)
class RatedBook:
    """`rating` 0 means not found on Goodreads."""

    name: str
    path: str
    rating: float
    ratings_count: int


def _now() -> datetime:
    return datetime.now(UTC)


def rate_pending(
    store: RatingStore,
    files: Sequence[BookFile],
    get_rating: Callable[[str], tuple[float, int]] = get_best_rating,
    limit: int | None = None,
    pause: float = 1.0,
    clock: Callable[[], datetime] = _now,
    max_failures: int = MAX_CONSECUTIVE_FAILURES,
) -> int:
    """Look up the files without a `rating_extracted` timestamp, saving each one as it is done.

    A failed request (rating < 0) leaves the book pending for the next run; after `max_failures` failures in a
    row (Goodreads is likely throttling) the run stops. Returns how many books got a rating.
    """
    store.add(files)
    pending = store.pending(files)
    print(f'{len(files)} books, {len(files) - len(pending)} already rated, {len(pending)} to rate')
    if limit and limit > 0 and len(pending) > limit:
        print(f'Limiting to {limit} of them')
        pending = pending[:limit]
    rated = failures = 0
    try:
        for i, book in enumerate(pending, 1):
            rating, count = get_rating(book.name)
            progress = f'[{i}/{len(pending)}] {book.name}'
            if rating < 0:
                store.record_failure(book.path_lower, clock())
                failures += 1
                print(f'{progress} - request failed, will retry on the next run')
                if failures >= max_failures:
                    print(f'Stopping after {failures} failed requests in a row; run again later', file=sys.stderr)
                    break
            else:
                store.record_rating(book.path_lower, rating, count, clock())
                rated += 1
                failures = 0
                print(f'{progress} - {rating if rating else "not found"}')
            if i < len(pending):
                time.sleep(pause)
    except KeyboardInterrupt:
        print('Interrupted; progress is saved, run again to resume', file=sys.stderr)
    return rated


def rate_library(access_token: str, folder: str, state_path: Path, limit: int | None = None) -> list[RatedBook]:
    """Rate the pending books of `folder`; returns every book of the folder that has a rating."""
    client = dropbox.Dropbox(access_token)
    files = [
        BookFile(e.path_lower, e.path_display, e.name.removesuffix(BOOK_EXTENSION))
        for e in list_dropbox_folder(client, folder)
        if e.name.endswith(BOOK_EXTENSION)
    ]
    with RatingStore.open(state_path) as store:
        rate_pending(store, files, limit=limit)
        return [RatedBook(r.name, r.path, r.rating, r.ratings_count) for r in store.extracted(files)]


def save_ratings(books: list[RatedBook], path: Path) -> None:
    path.write_text(json.dumps([asdict(b) for b in books]), encoding='utf-8')


def load_ratings(path: Path) -> list[RatedBook]:
    return [
        RatedBook(item['name'], item['path'], item['rating'], item['ratings_count'])
        for item in json.loads(path.read_text(encoding='utf-8'))
    ]
