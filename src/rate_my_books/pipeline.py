"""A small declared ingestion pipeline: every book goes through named steps, each a plain function.

    run_pipeline(store, [openlibrary_step(), goodreads_step(), googlebooks_step(client)])

A step takes a book (`BookRef`) and returns a `StepResult` (a rating, raw genre tags, an Open Library work id), or
raises `LookupFailed` to be asked again on a later run. Steps know nothing about the state file, pauses or failures:
`run_pipeline` saves each answer as it comes in (an interrupted run resumes where it stopped), asks a book only the
steps that have not answered for it yet, leaves out a step that keeps failing, merges copies of a book once a step
identifies it, and gives the book its rating when every step has answered. Steps stay small and testable alone, and a
durable-workflow engine could call the same functions if this ever outgrows a loop.
"""

import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from rate_my_books.genres import FALLBACK_SUFFIX
from rate_my_books.lookup import Found, LookupFailed
from rate_my_books.state import LibraryStore, PendingBook

MAX_CONSECUTIVE_FAILURES = 5


@dataclass(frozen=True)
class BookRef:
    id: int
    title: str
    author: str | None
    isbn: str | None


@dataclass(frozen=True)
class StepResult:
    rating: Found | None = None
    tags: tuple[str, ...] = ()  # raw genre tags about this book
    guessed_tags: tuple[str, ...] = ()  # tags guessed from elsewhere (the author's other works)
    work_key: str | None = None  # which book this is, for a step that `identifies`


@dataclass(frozen=True)
class Step:
    name: str
    run: Callable[[BookRef], StepResult]
    identifies: bool = False  # its `work_key` identifies the book: copies with the same one are merged


@dataclass(frozen=True)
class RunSummary:
    rated: int = 0  # books that got their first rating
    updated: int = 0  # books that had one and got new answers (e.g. a step added later)
    merged: int = 0
    failed: int = 0


def _now() -> datetime:
    return datetime.now(UTC)


def _label(book: PendingBook) -> str:
    return f'{book.title} - {book.author}' if book.author else book.title


class _Streaks:
    """Failures in a row per step; a step that keeps failing is left out for the rest of the run."""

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


def run_pipeline(
    store: LibraryStore,
    steps: Sequence[Step],
    *,
    limit: int | None = None,
    pause: float = 1.0,
    clock: Callable[[], datetime] = _now,
    max_failures: int = MAX_CONSECUTIVE_FAILURES,
    preference: Sequence[str] = (),
    genres_of: Callable[[Mapping[str, Sequence[str]]], Sequence[str]] | None = None,
) -> RunSummary:
    """Run the steps that have not answered yet for each book; see the module docstring.

    Once every step answered for a book, it takes the rating with the most ratings (ties go to the step listed first
    in `preference`). `genres_of` turns the book's raw tags into genres for the progress line.
    """
    names = [s.name for s in steps]
    pending = store.pending(names)
    print(f'{store.count_books()} books, {len(pending)} with steps to run ({", ".join(names) or "no steps"})')
    if limit and limit > 0 and len(pending) > limit:
        print(f'Limiting to {limit} of them')
        pending = pending[:limit]
    streaks = _Streaks(names, max_failures)
    rated = updated = merged = failed = 0
    try:
        for i, book in enumerate(pending, 1):
            if streaks.all_off():
                print('Every step keeps failing; stopping, run again later', file=sys.stderr)
                break
            progress = f'[{i}/{len(pending)}] {_label(book)}'
            ref = BookRef(book.id, book.title, book.author, book.isbn)
            book_id, answered = book.id, set(book.answered)
            for step in steps:
                if step.name in answered or streaks.off(step.name):
                    continue
                try:
                    result = step.run(ref)
                except LookupFailed as e:
                    print(f'{progress} - {step.name}: {e}', file=sys.stderr)
                    streaks.failed(step.name)
                    failed += 1
                    continue
                streaks.ok(step.name)
                if step.identifies:
                    survivor = store.record_identity(book_id, result.work_key, clock())
                    if survivor != book_id:
                        merged += 1
                        book_id = survivor
                        answered |= store.answered(survivor)
                        print(f'{progress} - same work as another book, merged')
                        if step.name in answered:
                            continue  # the book it merged into has this step's answer already
                rating, count = (result.rating.rating, result.rating.ratings_count) if result.rating else (None, None)
                tags = {step.name: result.tags, step.name + FALLBACK_SUFFIX: result.guessed_tags}
                store.record_source_rating(book_id, step.name, rating, count, clock(), tags)
                answered.add(step.name)
            if set(names) <= answered:
                already_rated = book.rated if book_id == book.id else store.is_rated(book_id)
                chosen = store.finish_rating(book_id, clock(), preference)
                if already_rated:
                    updated += 1
                else:
                    rated += 1
                detail = (
                    f'{chosen.rating:.2f} ({chosen.source}, {chosen.ratings_count} ratings)'
                    if chosen.source
                    else 'no rating found'
                )
                genres = genres_of(store.book_tags(book_id)) if genres_of else ()
                print(f'{progress} - {detail}' + (f'  [{", ".join(genres)}]' if genres else ''))
            else:
                store.record_failure(book_id, clock())
                print(f'{progress} - incomplete, the failed steps run again on the next run')
            if i < len(pending):
                time.sleep(pause)
    except KeyboardInterrupt:
        print('Interrupted; progress is saved, run again to resume', file=sys.stderr)
    return RunSummary(rated=rated, updated=updated, merged=merged, failed=failed)
