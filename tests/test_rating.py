from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from rate_my_books.rating import rate_pending
from rate_my_books.state import BookFile, RatingStore

T0 = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
FILES = [BookFile(f'/books/b{i}.mobi', f'/Books/B{i}.mobi', f'B{i}') for i in range(4)]


def _lookup(results: dict[str, tuple[float, int]], calls: list[str]) -> Callable[[str], tuple[float, int]]:
    def get_rating(name: str) -> tuple[float, int]:
        calls.append(name)
        return results.get(name, (4.0, 100))

    return get_rating


def _rate(store: RatingStore, get_rating: Callable[[str], tuple[float, int]], **kwargs: int) -> int:
    return rate_pending(store, FILES, get_rating, pause=0, clock=lambda: T0, **kwargs)


def test_ratings_are_stored_with_a_timestamp(tmp_path: Path) -> None:
    with RatingStore.open(tmp_path / 'state.sqlite') as store:
        assert _rate(store, _lookup({'B1': (0.0, 0)}, [])) == 4
        stored = store.extracted(FILES)
    assert [(r.name, r.rating, r.rating_extracted) for r in stored] == [
        ('B0', 4.0, T0),
        ('B1', 0.0, T0),  # not found on Goodreads still counts as extracted
        ('B2', 4.0, T0),
        ('B3', 4.0, T0),
    ]
    assert stored[0].path == '/Books/B0.mobi'


def test_books_with_a_timestamp_are_skipped_on_the_next_run(tmp_path: Path) -> None:
    path = tmp_path / 'state.sqlite'
    with RatingStore.open(path) as store:
        _rate(store, _lookup({}, []), limit=2)
    calls: list[str] = []
    with RatingStore.open(path) as store:
        assert _rate(store, _lookup({}, calls)) == 2
        assert len(store.extracted(FILES)) == 4
    assert calls == ['B2', 'B3']


def test_failed_requests_stay_pending_and_are_retried(tmp_path: Path) -> None:
    path = tmp_path / 'state.sqlite'
    with RatingStore.open(path) as store:
        assert _rate(store, _lookup({'B2': (-1.0, 0)}, [])) == 3
        assert [r.name for r in store.extracted(FILES)] == ['B0', 'B1', 'B3']
    calls: list[str] = []
    with RatingStore.open(path) as store:
        _rate(store, _lookup({}, calls))
        assert [r.name for r in store.extracted(FILES)] == ['B0', 'B1', 'B2', 'B3']
    assert calls == ['B2']


def test_stops_after_consecutive_failures(tmp_path: Path) -> None:
    calls: list[str] = []
    failing = _lookup({f.name: (-1.0, 0) for f in FILES}, calls)
    with RatingStore.open(tmp_path / 'state.sqlite') as store:
        assert _rate(store, failing, max_failures=2) == 0
        assert store.extracted(FILES) == []
    assert calls == ['B0', 'B1']


def test_interrupt_keeps_the_books_done_so_far(tmp_path: Path) -> None:
    def interrupted(name: str) -> tuple[float, int]:
        if name == 'B2':
            raise KeyboardInterrupt
        return 4.0, 100

    with RatingStore.open(tmp_path / 'state.sqlite') as store:
        assert _rate(store, interrupted) == 2
    with RatingStore.open(tmp_path / 'state.sqlite') as store:
        assert [f.name for f in store.pending(FILES)] == ['B2', 'B3']


def test_extracted_only_returns_the_requested_files(tmp_path: Path) -> None:
    with RatingStore.open(tmp_path / 'state.sqlite') as store:
        _rate(store, _lookup({}, []))
        assert [r.name for r in store.extracted(FILES[2:])] == ['B2', 'B3']


def test_state_file_is_created_with_its_directory(tmp_path: Path) -> None:
    path = tmp_path / '.cache' / 'state.sqlite'
    with RatingStore.open(path) as store:
        store.add(FILES)
    assert path.is_file()
