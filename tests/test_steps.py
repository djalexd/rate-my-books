import pytest

from rate_my_books.lookup import Found, LookupFailed, Match
from rate_my_books.openlibrary import OpenLibraryBook, OpenLibraryError
from rate_my_books.pipeline import BookRef, StepResult
from rate_my_books.steps import goodreads_step, googlebooks_step, openlibrary_step

DUNE = BookRef(1, 'Dune', 'Frank Herbert', None)


def work(subjects: list[str], rating: float | None = 4.2) -> OpenLibraryBook:
    return OpenLibraryBook('Dune', 'Frank Herbert', subjects, rating, 900 if rating else None, '/works/OL893415W')


def no_author_lookup(author: str) -> list[str]:
    raise AssertionError('the author lookup should not run')


def test_open_library_work_with_subjects() -> None:
    step = openlibrary_step(lambda t, a, i: work(['science fiction', 'ecology']), no_author_lookup)
    assert step.identifies
    assert step.run(DUNE) == StepResult(Found(4.2, 900), ('science fiction', 'ecology'), (), '/works/OL893415W')


def test_open_library_falls_back_to_the_authors_subjects() -> None:
    step = openlibrary_step(lambda t, a, i: None, lambda author: ['science fiction', 'dystopias'])
    assert step.run(DUNE) == StepResult(guessed_tags=('science fiction', 'dystopias'))


def test_open_library_work_without_subjects_or_rating() -> None:
    step = openlibrary_step(lambda t, a, i: work([], rating=None), lambda author: ['science fiction'])
    assert step.run(DUNE) == StepResult(None, (), ('science fiction',), '/works/OL893415W')


def test_open_library_without_author_has_no_fallback() -> None:
    step = openlibrary_step(lambda t, a, i: None, no_author_lookup)
    assert step.run(BookRef(1, 'Dune', None, None)) == StepResult()


def test_open_library_failure_is_a_lookup_failure() -> None:
    def down(title: str, author: str | None, isbn: str | None) -> OpenLibraryBook | None:
        raise OpenLibraryError('timeout')

    with pytest.raises(LookupFailed, match='timeout'):
        openlibrary_step(down, no_author_lookup).run(DUNE)


def test_goodreads_step() -> None:
    seen: list[tuple[str, str | None, str | None]] = []

    def lookup(title: str, author: str | None, isbn: str | None) -> Found | None:
        seen.append((title, author, isbn))
        return Found(4.27, 1_500_000)

    assert goodreads_step(lookup).run(BookRef(1, 'Dune', 'Frank Herbert', '9780441013593')) == StepResult(
        Found(4.27, 1_500_000)
    )
    assert seen == [('Dune', 'Frank Herbert', '9780441013593')]


def test_googlebooks_step() -> None:
    class FakeGoogleBooks:
        def lookup(self, title: str, author: str | None, isbn: str | None) -> Match:
            return Match(Found(4.5, 120), ('Fiction / Science Fiction',))

    step = googlebooks_step(FakeGoogleBooks())  # type: ignore[arg-type]
    assert step.run(DUNE) == StepResult(Found(4.5, 120), ('Fiction / Science Fiction',))
