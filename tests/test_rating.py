from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from rate_my_books.lookup import Found, LookupFailed
from rate_my_books.openlibrary import OpenLibraryBook, OpenLibraryError
from rate_my_books.rating import local_files, rate_books, rated_books
from rate_my_books.state import FoundFile, LibraryStore

T0 = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
FILES = [FoundFile(f'/b/b{i}.mobi', f'/B/B{i}.mobi', f'B{i}', 'Author') for i in range(4)]

Lookup = Callable[[str, str | None, str | None], Found | None]
Answer = Found | None | BaseException
FOUR = Found(4.0, 100)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[LibraryStore]:
    with LibraryStore.open(tmp_path / 'state.sqlite') as opened:
        opened.sync('dropbox', '/b', FILES, T0)
        yield opened


def source(answers: dict[str, Answer], calls: list[str], default: Answer = FOUR) -> Lookup:
    """A fake source answering by title; an exception answer is raised."""

    def lookup(title: str, author: str | None, isbn: str | None) -> Found | None:
        calls.append(isbn or title)
        answer = answers.get(title, default)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    return lookup


def run(store: LibraryStore, sources: dict[str, Lookup], **kwargs: object) -> tuple[int, int]:
    summary = rate_books(store, sources, lookup_work=None, pause=0, clock=lambda: T0, **kwargs)  # type: ignore[arg-type]
    return summary.rated, summary.failed


def test_ratings_are_stored_with_a_timestamp(store: LibraryStore) -> None:
    assert run(store, {'goodreads': source({'B1': None}, [])}) == (4, 0)
    assert [(r.title, r.rating, r.rating_source, r.rating_extracted) for r in store.rated()] == [
        ('B0', 4.0, 'goodreads', T0),
        ('B1', 0.0, None, T0),  # no source found it: still counts as extracted
        ('B2', 4.0, 'goodreads', T0),
        ('B3', 4.0, 'goodreads', T0),
    ]
    assert rated_books(store)[0].name == 'B0 - Author'
    assert rated_books(store)[0].path == '/B/B0.mobi'


def test_books_with_a_timestamp_are_skipped_on_the_next_run(store: LibraryStore) -> None:
    run(store, {'goodreads': source({}, [])}, limit=2)
    calls: list[str] = []
    assert run(store, {'goodreads': source({}, calls)}) == (2, 0)
    assert calls == ['B2', 'B3']


def test_the_source_with_most_ratings_wins(store: LibraryStore) -> None:
    sources = {
        'goodreads': source({'B0': Found(4.2, 30)}, []),
        'googlebooks': source({'B0': Found(3.0, 2)}, [], default=Found(4.5, 900)),
    }
    run(store, sources, limit=2)
    assert [(r.rating, r.rating_source) for r in store.rated()] == [(4.2, 'goodreads'), (4.5, 'googlebooks')]


def test_only_the_failed_source_is_asked_again(store: LibraryStore) -> None:
    good: list[str] = []
    google: list[str] = []
    failing = {'goodreads': source({}, good), 'googlebooks': source({'B2': LookupFailed('HTTP 429')}, google)}
    assert run(store, failing) == (3, 1)
    assert [r.title for r in store.rated()] == ['B0', 'B1', 'B3']
    good.clear()
    google.clear()
    assert run(store, {'goodreads': source({}, good), 'googlebooks': source({}, google)}) == (1, 0)
    assert (good, google) == ([], ['B2'])


def test_a_failing_source_is_left_out_and_the_run_stops_when_all_are(store: LibraryStore) -> None:
    calls: list[str] = []
    down = LookupFailed('HTTP 202')
    assert run(store, {'goodreads': source({}, calls, default=down)}, max_failures=2) == (0, 2)
    assert calls == ['B0', 'B1']
    assert store.rated() == []


def test_a_failing_source_does_not_stop_the_others(store: LibraryStore) -> None:
    down = LookupFailed('HTTP 202')
    google: list[str] = []
    sources = {'goodreads': source({}, [], default=down), 'googlebooks': source({}, google)}
    assert run(store, sources, max_failures=2) == (0, 2)
    assert google == ['B0', 'B1', 'B2', 'B3']  # asked for every book; they stay pending for goodreads
    assert all(b.answered == {'googlebooks'} for b in store.pending())


def test_interrupt_keeps_the_books_done_so_far(store: LibraryStore) -> None:
    assert run(store, {'goodreads': source({'B2': KeyboardInterrupt()}, [])}) == (2, 0)
    assert [b.title for b in store.pending() if b.needs_rating] == ['B2', 'B3']


def test_isbn_is_passed_to_the_sources(tmp_path: Path) -> None:
    with LibraryStore.open(tmp_path / 's.sqlite') as store:
        store.sync(
            'local',
            'd:/x',
            [FoundFile('d:/x/dune.epub', 'D:/x/Dune.epub', 'Dune', None)],
            T0,
            lambda _: '9780441013593',
        )
        calls: list[str] = []
        run(store, {'goodreads': source({}, calls)})
    assert calls == ['9780441013593']


def test_open_library_gives_the_work_and_a_rating(store: LibraryStore) -> None:
    run(store, {'goodreads': source({}, [])}, limit=1)  # B0 is rated from goodreads alone
    works: dict[str, OpenLibraryBook | Exception] = {
        'B0': OpenLibraryBook('B0', 'Author', [], 4.4, 9000, '/works/OL1W'),
        'B1': OpenLibraryBook('B1', 'Author', [], 3.9, 5000, '/works/OL1W'),  # the same work as B0
        'B2': OpenLibraryBook('B2', 'Author', [], 4.6, 50_000, '/works/OL2W'),
        'B3': OpenLibraryError('timeout'),
    }

    def lookup_work(title: str, author: str | None, isbn: str | None) -> OpenLibraryBook | None:
        work = works[title]
        if isinstance(work, Exception):
            raise work
        return work

    calls: list[str] = []
    summary = rate_books(store, {'goodreads': source({}, calls)}, lookup_work, pause=0, clock=lambda: T0)
    assert (summary.identified, summary.merged, summary.rated, summary.failed) == (
        3,
        1,
        1,
        1,
    )  # B0 was rated before, B1 merged into it, B3 failed
    assert calls == ['B2', 'B3']  # B1 became B0, which already has a rating
    rated = {r.title: (r.rating, r.rating_source) for r in store.rated()}
    assert rated == {'B0': (4.0, 'goodreads'), 'B2': (4.6, 'openlibrary')}
    assert [(b.title, b.answered) for b in store.pending()] == [
        ('B3', frozenset({'goodreads'}))
    ]  # Open Library asked again


def test_local_files_parse_names_and_skip_other_files(tmp_path: Path) -> None:
    (tmp_path / 'Dune - Frank Herbert.epub').write_bytes(b'')
    (tmp_path / 'Inferno_Brown_Dan.mobi').write_bytes(b'')
    (tmp_path / 'notes.txt').write_bytes(b'')
    (tmp_path / 'sub.epub').mkdir()
    found = local_files(tmp_path)
    assert [(f.title, f.author) for f in found] == [('Dune', 'Frank Herbert'), ('Inferno', 'Dan Brown')]
    assert Path(found[0].path).is_absolute()
