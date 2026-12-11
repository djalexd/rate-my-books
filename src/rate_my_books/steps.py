"""The ingestion steps `rate` runs for every book, each a plain function of the book (see `pipeline.py`).

- openlibrary: the Open Library work (identifies the book, so copies filed under different names are merged), its
  rating and subjects; for a book Open Library does not know, the subjects common across the author's works.
- goodreads: rating from the Goodreads autocomplete endpoint.
- googlebooks: rating and categories from Google Books (needs an API key).
"""

from collections.abc import Callable

from rate_my_books import goodreads
from rate_my_books.googlebooks import GoogleBooks
from rate_my_books.lookup import Found, LookupFailed
from rate_my_books.openlibrary import OpenLibraryBook, OpenLibraryError, author_subjects, find_work
from rate_my_books.pipeline import BookRef, Step, StepResult

OPENLIBRARY = 'openlibrary'
GOODREADS = 'goodreads'
GOOGLEBOOKS = 'googlebooks'
ALL_STEPS = (OPENLIBRARY, GOODREADS, GOOGLEBOOKS)  # also the order they run in: identify the book first
PREFERENCE = (GOODREADS, GOOGLEBOOKS, OPENLIBRARY)  # whose rating wins on equal rating counts


def openlibrary_step(
    find: Callable[[str, str | None, str | None], OpenLibraryBook | None] = find_work,
    by_author: Callable[[str], list[str]] = author_subjects,
) -> Step:
    def run(book: BookRef) -> StepResult:
        try:
            work = find(book.title, book.author, book.isbn)
            guessed = by_author(book.author) if book.author and not (work and work.subjects) else []
        except OpenLibraryError as e:
            raise LookupFailed(str(e)) from None
        if work is None:
            return StepResult(guessed_tags=tuple(guessed))
        rating = Found(work.rating, work.rating_count or 0) if work.rating is not None else None
        return StepResult(rating, tuple(work.subjects), tuple(guessed), work.work_key)

    return Step(OPENLIBRARY, run, identifies=True)


def goodreads_step(lookup: Callable[[str, str | None, str | None], Found | None] = goodreads.lookup) -> Step:
    def run(book: BookRef) -> StepResult:
        return StepResult(rating=lookup(book.title, book.author, book.isbn))

    return Step(GOODREADS, run)


def googlebooks_step(client: GoogleBooks) -> Step:
    def run(book: BookRef) -> StepResult:
        found = client.lookup(book.title, book.author, book.isbn)
        return StepResult(rating=found.found, tags=found.tags)

    return Step(GOOGLEBOOKS, run)
