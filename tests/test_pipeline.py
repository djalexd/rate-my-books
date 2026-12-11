from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest

from rate_my_books.genres import GenreMap
from rate_my_books.lookup import Found, LookupFailed
from rate_my_books.pipeline import BookRef, Step, StepResult, run_pipeline
from rate_my_books.state import FoundFile, LibraryStore

T0 = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
FILES = [FoundFile(f'/b/b{i}.mobi', f'/B/B{i}.mobi', f'B{i}', 'Author') for i in range(4)]
FOUR = StepResult(rating=Found(4.0, 100))
Answer = StepResult | BaseException


@pytest.fixture
def store(tmp_path: Path) -> Iterator[LibraryStore]:
    with LibraryStore.open(tmp_path / 'state.sqlite') as opened:
        opened.sync('dropbox', '/b', FILES, T0)
        yield opened


def step(
    name: str, answers: Mapping[str, Answer], calls: list[str], default: Answer = FOUR, identifies: bool = False
) -> Step:
    """A fake step answering by title; an exception answer is raised."""

    def run(book: BookRef) -> StepResult:
        calls.append(book.isbn or book.title)
        answer = answers.get(book.title, default)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    return Step(name, run, identifies)


def run(store: LibraryStore, steps: Sequence[Step], **kwargs: object) -> tuple[int, int, int, int]:
    summary = run_pipeline(store, steps, pause=0, clock=lambda: T0, **kwargs)  # type: ignore[arg-type]
    return summary.rated, summary.updated, summary.merged, summary.failed


def test_every_book_gets_its_rating_and_a_timestamp(store: LibraryStore) -> None:
    assert run(store, [step('goodreads', {'B1': StepResult()}, [])]) == (4, 0, 0, 0)
    assert [(r.title, r.rating, r.rating_source, r.rating_extracted) for r in store.rated()] == [
        ('B0', 4.0, 'goodreads', T0),
        ('B1', 0.0, None, T0),  # no step found it: still counts as done
        ('B2', 4.0, 'goodreads', T0),
        ('B3', 4.0, 'goodreads', T0),
    ]


def test_books_done_are_skipped_on_the_next_run(store: LibraryStore) -> None:
    run(store, [step('goodreads', {}, [])], limit=2)
    calls: list[str] = []
    assert run(store, [step('goodreads', {}, calls)]) == (2, 0, 0, 0)
    assert calls == ['B2', 'B3']


def test_the_step_with_most_ratings_wins_and_ties_follow_the_preference(store: LibraryStore) -> None:
    steps = [
        step('goodreads', {'B0': StepResult(Found(4.2, 30)), 'B1': StepResult(Found(4.0, 10))}, []),
        step('googlebooks', {'B0': StepResult(Found(3.0, 2))}, [], default=StepResult(Found(4.5, 10))),
    ]
    run(store, steps, limit=2, preference=('googlebooks', 'goodreads'))
    assert [(r.rating, r.rating_source) for r in store.rated()] == [(4.2, 'goodreads'), (4.5, 'googlebooks')]


def test_only_the_failed_step_runs_again(store: LibraryStore) -> None:
    good: list[str] = []
    google: list[str] = []
    steps = [step('goodreads', {}, good), step('googlebooks', {'B2': LookupFailed('HTTP 429')}, google)]
    assert run(store, steps) == (3, 0, 0, 1)
    good.clear()
    google.clear()
    assert run(store, [step('goodreads', {}, good), step('googlebooks', {}, google)]) == (1, 0, 0, 0)
    assert (good, google) == ([], ['B2'])


def test_a_failing_step_is_left_out_and_the_run_stops_when_all_are(store: LibraryStore) -> None:
    calls: list[str] = []
    assert run(store, [step('goodreads', {}, calls, default=LookupFailed('HTTP 202'))], max_failures=2) == (0, 0, 0, 2)
    assert calls == ['B0', 'B1']
    assert store.rated() == []


def test_a_failing_step_does_not_stop_the_others(store: LibraryStore) -> None:
    google: list[str] = []
    steps = [step('goodreads', {}, [], default=LookupFailed('HTTP 202')), step('googlebooks', {}, google)]
    assert run(store, steps, max_failures=2) == (0, 0, 0, 2)
    assert google == ['B0', 'B1', 'B2', 'B3']
    assert all(b.answered == {'googlebooks'} for b in store.pending(['goodreads', 'googlebooks']))


def test_interrupt_keeps_the_books_done_so_far(store: LibraryStore) -> None:
    assert run(store, [step('goodreads', {'B2': KeyboardInterrupt()}, [])]) == (2, 0, 0, 0)
    assert [b.title for b in store.pending(['goodreads'])] == ['B2', 'B3']


def test_a_step_added_later_runs_for_rated_books_without_asking_the_others_again(store: LibraryStore) -> None:
    run(store, [step('goodreads', {}, [])])
    good: list[str] = []
    tagged = StepResult(rating=Found(3.0, 5), tags=('science fiction',))
    assert run(store, [step('goodreads', {}, good), step('openlibrary', {}, [], default=tagged)]) == (0, 4, 0, 0)
    assert good == []
    assert [(r.rating, r.rating_source) for r in store.rated()][0] == (4.0, 'goodreads')  # still the most rated
    assert store.book_tags(store.rated()[0].book_id) == {'openlibrary': ['science fiction']}


def test_tags_and_guessed_tags_are_stored_by_step(store: LibraryStore) -> None:
    result = StepResult(tags=('Science Fiction',), guessed_tags=('dystopias',))
    run(store, [step('openlibrary', {}, [], default=result)], limit=1)
    assert store.book_tags(store.rated()[0].book_id) == {
        'openlibrary': ['science fiction'],
        'openlibrary:author': ['dystopias'],
    }


def test_an_identifying_step_merges_copies_of_a_book(store: LibraryStore) -> None:
    run(store, [step('goodreads', {}, [])], limit=1)  # B0 is rated from goodreads alone
    works: dict[str, Answer] = {
        'B0': StepResult(Found(4.4, 9000), work_key='/works/OL1W'),
        'B1': StepResult(Found(3.9, 5000), work_key='/works/OL1W'),  # the same work as B0
        'B2': StepResult(Found(4.6, 50_000), work_key='/works/OL2W'),
        'B3': LookupFailed('timeout'),
    }
    calls: list[str] = []
    steps = [step('openlibrary', works, [], identifies=True), step('goodreads', {}, calls)]
    # B0 updated, B1 merged into B0 (updated again), B2 rated, B3 failed
    assert run(store, steps) == (1, 2, 1, 1)
    assert calls == ['B2', 'B3']  # B1 became B0, which has a goodreads answer already
    assert {r.title: (r.rating, r.rating_source) for r in store.rated()} == {
        'B0': (4.4, 'openlibrary'),
        'B2': (4.6, 'openlibrary'),
    }
    assert [(b.title, b.answered) for b in store.pending(['openlibrary', 'goodreads'])] == [
        ('B3', frozenset({'goodreads'}))
    ]


def test_isbn_is_passed_to_the_steps(tmp_path: Path) -> None:
    with LibraryStore.open(tmp_path / 's.sqlite') as store:
        dune = FoundFile('d:/x/dune.epub', 'D:/x/Dune.epub', 'Dune', None)
        store.sync('local', 'd:/x', [dune], T0, lambda _: '9780441013593')
        calls: list[str] = []
        run(store, [step('goodreads', {}, calls)])
    assert calls == ['9780441013593']


def test_progress_lines_show_genres(store: LibraryStore, capsys: pytest.CaptureFixture[str]) -> None:
    result = StepResult(Found(4.3, 10), tags=('science fiction',))
    run(store, [step('openlibrary', {}, [], default=result)], limit=1, genres_of=GenreMap.build().classify)
    assert '[1/1] B0 - Author - 4.30 (openlibrary, 10 ratings)  [science fiction]' in capsys.readouterr().out
