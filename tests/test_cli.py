import importlib
from datetime import date
from pathlib import Path
from typing import NoReturn

import pytest

from rate_my_books import cli
from rate_my_books.catalog import Book
from rate_my_books.model import Mode, Pick
from rate_my_books.rating import RatedBook, load_ratings, save_ratings
from rate_my_books.readlist import load_readlist
from rate_my_books.service import Recommendations
from rate_my_books.viewer import ranked


@pytest.mark.parametrize('module', ['rating', 'viewer', 'cli', 'sources'])
def test_modules_import_without_side_effects(module: str) -> None:
    importlib.import_module(f'rate_my_books.{module}')


def test_ratings_round_trip(tmp_path: Path) -> None:
    books = [
        RatedBook('Dune - Herbert', '/books/dune.mobi', 4.3, 1000, 'goodreads'),
        RatedBook('Nope - X', '/books/n.mobi', 0.0, 0),
    ]
    save_ratings(books, tmp_path / 'r.json')
    assert load_ratings(tmp_path / 'r.json') == books


def test_ratings_without_a_source_still_load(tmp_path: Path) -> None:
    (tmp_path / 'r.json').write_text('[{"name": "Dune", "path": "p", "rating": 4.3, "ratings_count": 10}]')
    assert load_ratings(tmp_path / 'r.json') == [RatedBook('Dune', 'p', 4.3, 10)]


def test_ranked_drops_unrated_and_shrinks_thin_ratings() -> None:
    thin = RatedBook('thin', 'p', 4.8, 12)
    solid = RatedBook('solid', 'p', 4.3, 50_000)
    unrated = RatedBook('unrated', 'p', 0.0, 0)
    assert [r.book for r in ranked([thin, unrated, solid], prior_mean=3.9)] == [solid, thin]


def test_popularity_no_longer_beats_a_better_rating() -> None:
    # was 3.94 vs 3.79 with 0.7 * rating + 0.3 * log10(count)
    coelho = RatedBook('Al cincilea munte - Paulo Coelho', 'p', 3.63, 47_265)
    ojog = RatedBook('Al cincilea as - Rodica Ojog-Brasoveanu', 'p', 4.18, 731)
    result = ranked([coelho, ojog], prior_mean=3.9)
    assert [r.book for r in result] == [ojog, coelho]
    assert [round(r.score, 2) for r in result] == [4.15, 3.63]


def test_scores_stay_on_the_rating_scale() -> None:
    books = [RatedBook('a', 'p', 5.0, 10_000_000), RatedBook('b', 'p', 1.0, 3)]
    assert all(1.0 <= r.score <= 5.0 for r in ranked(books))


def test_prior_weight_controls_the_pull_toward_the_mean() -> None:
    thin = RatedBook('thin', 'p', 4.8, 12)
    solid = RatedBook('solid', 'p', 4.3, 50_000)
    assert ranked([thin, solid], prior_weight=1, prior_mean=3.9)[0].book == thin


def test_view_prints_score_rating_count_and_source(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    save_ratings(
        [RatedBook('Dune - Herbert', 'p', 4.27, 1_500_000, 'goodreads'), RatedBook('Old', 'p', 3.0, 0)],
        Path('ratings.json'),
    )
    assert cli.main(['view']) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == '  1. 4.27  Dune - Herbert  (4.27 from 1500000, goodreads)'
    assert lines[1].startswith('  2. ')


def test_view_shows_and_filters_genres(capsys: pytest.CaptureFixture[str]) -> None:
    save_ratings(
        [
            RatedBook('Dune - Herbert', 'p', 4.27, 1_500_000, 'goodreads', ('science fiction', 'adventure')),
            RatedBook('Emma - Austen', 'p', 4.0, 900_000, 'goodreads', ('romance', 'classics')),
            RatedBook('Old', 'p', 3.0, 10),
        ],
        Path('ratings.json'),
    )
    assert cli.main(['view', '--genre', 'Science']) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines == ['  1. 4.27  Dune - Herbert  (4.27 from 1500000, goodreads)  [science fiction, adventure]']


def test_genres_command_counts_books_and_lists_unmapped_tags(capsys: pytest.CaptureFixture[str]) -> None:
    from datetime import UTC, datetime

    from rate_my_books.state import FoundFile, LibraryStore

    t0 = datetime(2026, 12, 10, tzinfo=UTC)
    with LibraryStore.open(Path('.cache/state.sqlite')) as store:
        files = [FoundFile(f'/b/{n}.mobi', f'/b/{n}.mobi', n, None) for n in ('dune', 'emma', 'x')]
        store.sync('dropbox', '/b', files, t0)
        ids = [b.id for b in store.pending(['openlibrary'])]
        store.record_source_rating(ids[0], 'openlibrary', None, None, t0, {'openlibrary': ['science fiction']})
        store.record_source_rating(ids[1], 'openlibrary', None, None, t0, {'openlibrary': ['romanian literature']})
    assert cli.main(['genres']) == 0
    out = capsys.readouterr().out
    assert '3 books, 2 with tags' in out
    assert '    1  science fiction' in out
    assert '    2  (no genre)' in out
    assert '    1  romanian literature' in out.split('map to no genre')[1]


def test_genres_command_needs_a_state_file(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(['genres']) == 1
    assert 'run `rate` first' in capsys.readouterr().err


def test_add_writes_a_note_and_is_idempotent(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    argv = ['add', '--readlist-dir', str(tmp_path), '--title', 'The Aleph', '--author', 'Borges', '--rating', '5']
    assert cli.main([*argv, '--date', '2026-10-01']) == 0
    assert cli.main(argv) == 0
    (entry,) = load_readlist(tmp_path)
    assert (entry.title, entry.rating, entry.read_date) == ('The Aleph', 5.0, date(2026, 10, 1))
    assert 'Read-list entry' in capsys.readouterr().out


def test_missing_readlist_dir_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv('READLIST_DIR', raising=False)
    assert cli.main(['taste']) == 1
    assert 'READLIST_DIR' in capsys.readouterr().err
    assert cli.main(['taste', '--readlist-dir', str(tmp_path / 'missing')]) == 1


def test_recommend_command_passes_options_and_prints_picks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: dict[str, object] = {}

    def fake_recommend(**kwargs: object) -> Recommendations:
        seen.update(kwargs)
        pick = Pick(Book('Solaris', 'Lem', 4.2, 100), 0.9, ['matches science fiction'])
        return Recommendations([pick], [], reads=3, library_size=10, library_without_subjects=2)

    monkeypatch.setattr(cli, 'recommend_books', fake_recommend)
    code = cli.main(['next', '--readlist-dir', str(tmp_path), '--library-picks', '1', '--half-life', '30'])
    out = capsys.readouterr().out
    assert code == 0
    assert seen['mode'] is Mode.NEXT and seen['library_picks'] == 1
    assert 'Solaris (Lem)' in out and 'matches science fiction' in out and '(none)' in out


def test_rate_requires_dropbox_token(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.delenv('ACCESS_TOKEN', raising=False)
    assert cli.main(['rate', '--path', '/books']) == 1
    assert 'ACCESS_TOKEN' in capsys.readouterr().err


def test_rate_reads_token_from_env_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv('ACCESS_TOKEN', raising=False)
    (tmp_path / '.env').write_text('ACCESS_TOKEN=from-file\n')
    seen: dict[str, str] = {}

    def fake_rate(
        token: str | None,
        path: str | None,
        local: Path | None,
        state: Path,
        limit: int | None,
        sources: tuple[str, ...],
        google_key: str | None,
        **kwargs: object,
    ) -> list[RatedBook]:
        seen['token'] = str(token)
        seen['state'] = str(state)
        return []

    monkeypatch.setattr(cli, 'rate_library', fake_rate)
    assert cli.main(['rate', '--path', '/books']) == 0
    assert seen['token'] == 'from-file'
    assert seen['state'] == str(Path('.cache/state.sqlite'))


def test_rate_local_folder_needs_no_token(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv('ACCESS_TOKEN', raising=False)
    (tmp_path / 'books').mkdir()
    seen: dict[str, object] = {}

    def fake_rate(
        token: str | None,
        path: str | None,
        local: Path | None,
        state: Path,
        limit: int | None,
        sources: tuple[str, ...],
        google_key: str | None,
        **kwargs: object,
    ) -> list[RatedBook]:
        seen.update(token=token, path=path, local=local, sources=sources, google_key=google_key)
        return [RatedBook('Dune - Frank Herbert', str(local), 4.3, 100)]

    monkeypatch.setattr(cli, 'rate_library', fake_rate)
    assert cli.main(['rate', '--local-path', 'books', '--sources', 'goodreads, openlibrary']) == 0
    assert seen == {
        'token': None,
        'path': None,
        'local': Path('books'),
        'sources': ('goodreads', 'openlibrary'),
        'google_key': None,  # not read: googlebooks is not among the sources
    }
    assert len(load_ratings(Path('ratings.json'))) == 1


def test_rate_reads_the_google_books_key(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv('GOOGLE_BOOKS_API_KEY', raising=False)
    (tmp_path / '.env').write_text('GOOGLE_BOOKS_API_KEY=from-file\n')
    (tmp_path / 'books').mkdir()
    seen: dict[str, object] = {}

    def fake_rate(*args: object, **kwargs: object) -> list[RatedBook]:
        seen['sources'], seen['google_key'] = args[5], args[6]
        return []

    monkeypatch.setattr(cli, 'rate_library', fake_rate)
    assert cli.main(['rate', '--local-path', 'books']) == 0
    assert seen == {'sources': ('openlibrary', 'goodreads', 'googlebooks'), 'google_key': 'from-file'}


def test_rate_rejects_unknown_sources(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        cli.main(['rate', '--local-path', '.', '--sources', 'amazon'])
    assert 'choose from' in capsys.readouterr().err


def test_rate_needs_a_folder(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(['rate']) == 1
    assert '--local-path' in capsys.readouterr().err


def test_view_never_touches_1password(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / '.env').write_text('ACCESS_TOKEN=op://Private/Dropbox/token\n')
    save_ratings([], tmp_path / 'ratings.json')

    def boom(*args: object, **kwargs: object) -> NoReturn:
        raise AssertionError('op was called')

    monkeypatch.setattr('rate_my_books.settings.subprocess.run', boom)
    assert cli.main(['view']) == 0


def test_missing_env_file_is_reported(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(['--env-file', 'nope.env', 'view']) == 1
    assert 'nope.env' in capsys.readouterr().err


def test_missing_1password_cli_is_reported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv('ACCESS_TOKEN', raising=False)
    (tmp_path / '.env').write_text('ACCESS_TOKEN=op://Private/Dropbox/token\n')

    def not_installed(*args: object, **kwargs: object) -> NoReturn:
        raise FileNotFoundError('op')

    monkeypatch.setattr('rate_my_books.settings.subprocess.run', not_installed)
    assert cli.main(['rate', '--path', '/books']) == 1
    assert '1Password CLI' in capsys.readouterr().err
