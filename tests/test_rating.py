from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from rate_my_books.openlibrary import OpenLibraryBook, OpenLibraryError
from rate_my_books.rating import local_files, rate_books, rated_books
from rate_my_books.state import FoundFile, LibraryStore

T0 = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
FILES = [FoundFile(f'/b/b{i}.mobi', f'/B/B{i}.mobi', f'B{i}', 'Author') for i in range(4)]

Rating = Callable[[str], tuple[float, int]]


@pytest.fixture
def state(tmp_path: Path) -> Path:
    return tmp_path / 'state.sqlite'


@pytest.fixture
def store(state: Path) -> Iterator[LibraryStore]:
    with LibraryStore.open(state) as opened:
        opened.sync('dropbox', '/b', FILES, T0)
        yield opened


def lookup(results: dict[str, tuple[float, int]], calls: list[str]) -> Rating:
    def get_rating(query: str) -> tuple[float, int]:
        calls.append(query)
        return results.get(query, (4.0, 100))

    return get_rating


def rate(store: LibraryStore, get_rating: Rating, **kwargs: object) -> tuple[int, int]:
    summary = rate_books(store, get_rating, lookup_work=None, pause=0, clock=lambda: T0, **kwargs)  # type: ignore[arg-type]
    return summary.rated, summary.failed


def test_ratings_are_stored_with_a_timestamp(store: LibraryStore) -> None:
    assert rate(store, lookup({'B1 Author': (0.0, 0)}, [])) == (4, 0)
    rated = store.rated()
    assert [(r.title, r.rating, r.rating_extracted) for r in rated] == [
        ('B0', 4.0, T0),
        ('B1', 0.0, T0),  # not found on Goodreads still counts as extracted
        ('B2', 4.0, T0),
        ('B3', 4.0, T0),
    ]
    assert rated_books(store)[0].name == 'B0 - Author'
    assert rated_books(store)[0].path == '/B/B0.mobi'


def test_books_with_a_timestamp_are_skipped_on_the_next_run(store: LibraryStore) -> None:
    rate(store, lookup({}, []), limit=2)
    calls: list[str] = []
    assert rate(store, lookup({}, calls)) == (2, 0)
    assert calls == ['B2 Author', 'B3 Author']


def test_failed_requests_stay_pending_and_are_retried(store: LibraryStore) -> None:
    assert rate(store, lookup({'B2 Author': (-1.0, 0)}, [])) == (3, 1)
    calls: list[str] = []
    rate(store, lookup({}, calls))
    assert calls == ['B2 Author']
    assert len(store.rated()) == 4


def test_stops_after_consecutive_failures(store: LibraryStore) -> None:
    calls: list[str] = []
    assert rate(store, lookup({f'B{i} Author': (-1.0, 0) for i in range(4)}, calls), max_failures=2) == (0, 2)
    assert calls == ['B0 Author', 'B1 Author']


def test_interrupt_keeps_the_books_done_so_far(store: LibraryStore) -> None:
    def interrupted(query: str) -> tuple[float, int]:
        if query == 'B2 Author':
            raise KeyboardInterrupt
        return 4.0, 100

    assert rate(store, interrupted) == (2, 0)
    assert [b.title for b in store.pending() if b.needs_rating] == ['B2', 'B3']


def test_isbn_is_searched_first_then_title(tmp_path: Path) -> None:
    with LibraryStore.open(tmp_path / 's.sqlite') as store:
        isbns = {'D:/x/Dune.epub': '9780441013593', 'D:/x/Emma.epub': '9780141439587'}
        files = [FoundFile(p.lower(), p, Path(p).stem, None) for p in isbns]
        store.sync('local', 'd:/x', files, T0, isbn_of=lambda f: isbns[f.path])
        calls: list[str] = []
        rate(store, lookup({'9780141439587': (0.0, 0)}, calls))
    assert calls == ['9780441013593', '9780141439587', 'Emma']


def test_a_book_merged_into_a_rated_one_is_not_rated_again(store: LibraryStore) -> None:
    rate(store, lookup({}, []), limit=1)  # B0 is rated
    works = {'B0': '/works/OL1W', 'B1': '/works/OL1W', 'B2': None}

    def lookup_work(title: str, author: str | None, isbn: str | None) -> OpenLibraryBook | None:
        if title == 'B3':
            raise OpenLibraryError('timeout')
        key = works[title]
        return OpenLibraryBook(title, author, [], None, None, key) if key else None

    calls: list[str] = []
    summary = rate_books(store, lookup({}, calls), lookup_work, pause=0, clock=lambda: T0)
    assert (summary.identified, summary.merged, summary.failed) == (3, 1, 1)
    assert calls == ['B2 Author', 'B3 Author']  # B1 became B0, which already has a rating
    assert [b.title for b in store.pending()] == ['B3']  # its work lookup failed: retried next run


def test_local_files_parse_names_and_skip_other_files(tmp_path: Path) -> None:
    (tmp_path / 'Dune - Frank Herbert.epub').write_bytes(b'')
    (tmp_path / 'Inferno_Brown_Dan.mobi').write_bytes(b'')
    (tmp_path / 'notes.txt').write_bytes(b'')
    (tmp_path / 'sub.epub').mkdir()
    found = local_files(tmp_path)
    assert [(f.title, f.author) for f in found] == [('Dune', 'Frank Herbert'), ('Inferno', 'Dan Brown')]
    assert Path(found[0].path).is_absolute()
