import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from rate_my_books.state import ISBN, OL_WORK, FoundFile, LibraryStore, StateError

T0 = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
T1 = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)


def file(path: str, title: str, author: str | None = None) -> FoundFile:
    return FoundFile(path.lower(), path, title, author)


def rate_as(store: LibraryStore, book_id: int, rating: float, count: int) -> None:
    store.record_source_rating(book_id, 'goodreads', rating, count, T0)
    store.finish_rating(book_id, T0)


def book_of(store: LibraryStore, path_key: str) -> int:
    row = store._db.execute('SELECT book_id FROM locations WHERE path_key = ?', (path_key,)).fetchone()
    return int(row[0])


@pytest.fixture
def store(tmp_path: Path) -> Iterator[LibraryStore]:
    with LibraryStore.open(tmp_path / 'state.sqlite') as opened:
        yield opened


def test_dropbox_and_local_copies_are_one_book(store: LibraryStore) -> None:
    store.sync('dropbox', '/books', [file('/Books/Dune - Frank Herbert.mobi', 'Dune', 'Frank Herbert')], T0)
    store.sync('local', 'd:/books', [file('D:/Books/Dune_Herbert_Frank.epub', 'Dune', 'Frank Herbert')], T0)
    assert book_of(store, '/books/dune - frank herbert.mobi') == book_of(store, 'd:/books/dune_herbert_frank.epub')
    assert store.count_books() == 1


def test_a_close_title_with_unknown_author_is_the_same_book(store: LibraryStore) -> None:
    store.sync(
        'dropbox',
        '/books',
        [
            file(
                '/b/Concert de muzica de Bach - Hortensia.mobi',
                'Concert de muzica de Bach',
                'Hortensia Papadat-Bengescu',
            )
        ],
        T0,
    )
    store.sync('local', 'd:/b', [file('D:/b/Concert din muzica de Bach.epub', 'Concert din muzica de Bach')], T0)
    assert store.count_books() == 1


def test_different_volumes_or_authors_stay_apart(store: LibraryStore) -> None:
    files = [
        file('/b/Abatia 2 - Blestemul Abatiei - Dan Dobos.mobi', 'Abatia 2 - Blestemul Abatiei', 'Dan Dobos'),
        file('/b/Abatia 3 - Blestemul Abatiei - Dan Dobos.mobi', 'Abatia 3 - Blestemul Abatiei', 'Dan Dobos'),
        file('/b/Inferno - Dan Brown.mobi', 'Inferno', 'Dan Brown'),
        file('/b/Inferno - Dante Alighieri.mobi', 'Inferno', 'Dante Alighieri'),
    ]
    store.sync('dropbox', '/b', files, T0)
    assert store.count_books() == 4


def test_embedded_isbn_matches_books_with_different_names(store: LibraryStore) -> None:
    isbns = {'D:/a/Dune.epub': '9780441013593', 'D:/b/Dune Saga 1.epub': '9780441013593'}
    store.sync('local', 'd:/a', [file('D:/a/Dune.epub', 'Dune')], T0, isbn_of=lambda f: isbns[f.path])
    store.sync('local', 'd:/b', [file('D:/b/Dune Saga 1.epub', 'Dune Saga 1')], T0, isbn_of=lambda f: isbns[f.path])
    assert store.count_books() == 1
    assert store.identifiers(book_of(store, 'd:/a/dune.epub')) == {ISBN: '9780441013593'}


def test_isbn_is_only_read_for_new_files(store: LibraryStore) -> None:
    calls: list[str] = []

    def isbn_of(found: FoundFile) -> None:
        calls.append(found.path)

    store.sync('local', 'd:/a', [file('D:/a/Dune.epub', 'Dune')], T0, isbn_of=isbn_of)
    store.sync('local', 'd:/a', [file('D:/a/Dune.epub', 'Dune')], T1, isbn_of=isbn_of)
    assert calls == ['D:/a/Dune.epub']


def test_files_no_longer_listed_are_forgotten(store: LibraryStore) -> None:
    dune, emma = file('/b/Dune.mobi', 'Dune', 'Herbert'), file('/b/Emma.mobi', 'Emma', 'Austen')
    store.sync('dropbox', '/b', [dune, emma], T0)
    dune_id = book_of(store, dune.path_key)
    rate_as(store, dune_id, 4.3, 100)
    result = store.sync('dropbox', '/b', [emma], T1)
    assert (result.new, result.removed) == (0, 1)
    assert store.rated() == []  # the rating is kept, but a book without files is not listed
    store.sync('dropbox', '/b', [dune, emma], T1)
    assert [r.title for r in store.rated()] == ['Dune']


def test_pending_lists_books_some_step_has_not_answered_for(store: LibraryStore) -> None:
    store.sync('dropbox', '/b', [file('/b/Dune.mobi', 'Dune', 'Herbert'), file('/b/Emma.mobi', 'Emma')], T0)
    dune = book_of(store, '/b/dune.mobi')
    rate_as(store, dune, 4.3, 100)
    assert [b.title for b in store.pending(['goodreads'])] == ['Emma']
    pending = store.pending(['goodreads', 'openlibrary'])  # a step added later: rated books are pending again
    assert [(b.title, b.answered, b.rated) for b in pending] == [
        ('Dune', frozenset({'goodreads'}), True),
        ('Emma', frozenset(), False),
    ]


def test_same_work_merges_into_the_rated_book(store: LibraryStore) -> None:
    store.sync('dropbox', '/b', [file('/b/Dune.mobi', 'Dune', 'Frank Herbert')], T0)
    store.sync(
        'local', 'd:/b', [file('D:/b/Duna.epub', 'Duna', 'Frank Herbert')], T0, isbn_of=lambda _: '9780441013593'
    )
    dune, duna = book_of(store, '/b/dune.mobi'), book_of(store, 'd:/b/duna.epub')
    assert dune != duna
    rate_as(store, duna, 4.3, 100)
    assert store.record_identity(dune, '/works/OL893415W', T0) == dune
    assert store.record_identity(duna, '/works/OL893415W', T1) == duna
    assert book_of(store, '/b/dune.mobi') == duna
    assert store.identifiers(duna) == {ISBN: '9780441013593', OL_WORK: '/works/OL893415W'}
    assert store.count_books() == 1
    assert store.pending(['goodreads']) == []


def test_the_source_with_most_ratings_wins(store: LibraryStore) -> None:
    store.sync('dropbox', '/b', [file('/b/Dune.mobi', 'Dune', 'Herbert'), file('/b/Emma.mobi', 'Emma')], T0)
    dune, emma = book_of(store, '/b/dune.mobi'), book_of(store, '/b/emma.mobi')
    store.record_source_rating(dune, 'openlibrary', 4.1, 300, T0)
    store.record_source_rating(dune, 'goodreads', 4.27, 1_500_000, T0)
    store.record_source_rating(dune, 'googlebooks', None, None, T0)
    store.record_source_rating(emma, 'openlibrary', None, None, T0)
    assert store.answered(dune) == {'openlibrary', 'goodreads', 'googlebooks'}
    assert store.finish_rating(dune, T1).source == 'goodreads'
    assert store.finish_rating(emma, T1).source is None
    assert [(r.title, r.rating, r.ratings_count, r.rating_source) for r in store.rated()] == [
        ('Dune', 4.27, 1_500_000, 'goodreads'),
        ('Emma', 0.0, 0, None),
    ]


def test_ties_go_to_the_preferred_source(store: LibraryStore) -> None:
    store.sync('dropbox', '/b', [file('/b/Dune.mobi', 'Dune', 'Herbert')], T0)
    dune = book_of(store, '/b/dune.mobi')
    store.record_source_rating(dune, 'openlibrary', 4.0, 10, T0)
    store.record_source_rating(dune, 'googlebooks', 4.5, 10, T0)
    assert store.finish_rating(dune, T0, ('googlebooks', 'openlibrary')).rating == 4.5


def test_merging_keeps_both_books_source_ratings(store: LibraryStore) -> None:
    store.sync('dropbox', '/b', [file('/b/Dune.mobi', 'Dune', 'Frank Herbert')], T0)
    store.sync('local', 'd:/b', [file('D:/b/Duna.epub', 'Duna', 'Frank Herbert')], T0)
    dune, duna = book_of(store, '/b/dune.mobi'), book_of(store, 'd:/b/duna.epub')
    store.record_source_rating(dune, 'goodreads', 4.27, 100, T0)
    store.record_source_rating(duna, 'goodreads', 4.0, 5, T0)
    store.record_source_rating(duna, 'googlebooks', 4.1, 7, T0)
    store.record_identity(dune, '/works/OL1W', T0)
    assert store.record_identity(duna, '/works/OL1W', T0) == dune  # neither is rated: the older one stays
    assert store.answered(dune) == {'goodreads', 'googlebooks'}


_WITHOUT_LANGUAGES = ''.join(
    f'ALTER TABLE locations DROP COLUMN {c}; '
    for c in ('detected_language', 'detected_by', 'confirmed_language', 'confirmed_name')
)


def test_a_version_4_state_file_is_upgraded(tmp_path: Path) -> None:
    path = tmp_path / 'state.sqlite'
    with LibraryStore.open(path) as store:
        store.sync('local', 'd:/b', [file('D:/b/Dune.mobi', 'Dune', 'Herbert')], T0)
    with sqlite3.connect(path) as db:
        db.executescript(_WITHOUT_LANGUAGES + 'PRAGMA user_version = 4;')
    with LibraryStore.open(path) as store:
        [record] = store.files()
        assert (record.path, record.detected, record.confirmed, record.confirmed_name) == (
            'D:/b/Dune.mobi',
            None,
            None,
            None,
        )
        store.record_detected_language('local', 'd:/b/dune.mobi', 'ro', 'text')
        store.confirm_language('local', 'd:/b/dune.mobi', 'en')
        store.move_location('local', 'd:/b/dune.mobi', 'd:/b/herbert - dune [en].mobi', 'D:/b/Herbert - Dune [en].mobi')
        [moved] = store.files('local', 'd:/b')
        assert (moved.path, moved.detected, moved.detected_by, moved.confirmed) == (
            'D:/b/Herbert - Dune [en].mobi',
            'ro',
            'text',
            'en',
        )
        store.record_detected_language('local', 'd:/b/herbert - dune [en].mobi', None, 'text')
        assert (store.files()[0].detected, store.files()[0].detected_by) == ('', None)


def test_a_version_2_state_file_is_upgraded(tmp_path: Path) -> None:
    path = tmp_path / 'state.sqlite'
    with LibraryStore.open(path) as store:
        store.sync('dropbox', '/b', [file('/b/Dune.mobi', 'Dune', 'Herbert')], T0)
        store.record_identity(book_of(store, '/b/dune.mobi'), '/works/OL1W', T0)
    with sqlite3.connect(path) as db:  # turn it back into a version 2 file with a scraped rating
        db.executescript(
            'DROP TABLE ratings; DROP TABLE tags; ALTER TABLE books DROP COLUMN rating_source; '
            + _WITHOUT_LANGUAGES
            + "UPDATE books SET rating = 0, ratings_count = 0, rating_extracted = '2026-12-10T12:00:00+00:00'; "
            'PRAGMA user_version = 2;'
        )
    with LibraryStore.open(path) as store:
        assert store.rated() == []  # the scraped rating is dropped...
        pending = store.pending(['openlibrary'])
        assert [(b.title, b.rated) for b in pending] == [('Dune', False)]
        assert store.identifiers(pending[0].id) == {OL_WORK: '/works/OL1W'}  # ...files and identifiers are kept


def test_a_version_3_state_file_is_upgraded(tmp_path: Path) -> None:
    path = tmp_path / 'state.sqlite'
    with LibraryStore.open(path) as store:
        store.sync('dropbox', '/b', [file('/b/Dune.mobi', 'Dune', 'Herbert')], T0)
        dune = book_of(store, '/b/dune.mobi')
        store.record_source_rating(dune, 'openlibrary', 4.1, 300, T0)
        rate_as(store, dune, 4.27, 1000)
    with sqlite3.connect(path) as db:  # a version 3 file: no tags yet
        db.executescript('DROP TABLE tags; ' + _WITHOUT_LANGUAGES + 'PRAGMA user_version = 3;')
    with LibraryStore.open(path) as store:
        assert [(r.rating, r.rating_source) for r in store.rated()] == [(4.27, 'goodreads')]  # the rating is kept
        pending = store.pending(['openlibrary', 'goodreads'])
        assert [b.answered for b in pending] == [frozenset({'goodreads'})]  # Open Library runs again, for subjects
        assert store.tags() == {}


def test_tags_are_kept_per_step_and_replaced_with_its_next_answer(store: LibraryStore) -> None:
    store.sync('dropbox', '/b', [file('/b/Dune.mobi', 'Dune', 'Herbert')], T0)
    dune = book_of(store, '/b/dune.mobi')
    store.record_source_rating(dune, 'googlebooks', None, None, T0, {'googlebooks': ['Fiction / Science Fiction']})
    store.record_source_rating(
        dune, 'openlibrary', None, None, T0, {'openlibrary': ['Dune (Imaginary place)'], 'openlibrary:author': ['x']}
    )
    store.record_source_rating(dune, 'openlibrary', 4.1, 9, T1, {'openlibrary': ['Science Fiction']})
    assert store.book_tags(dune) == {'googlebooks': ['fiction / science fiction'], 'openlibrary': ['science fiction']}
    assert store.tags() == {dune: store.book_tags(dune)}


def test_merging_moves_tags(store: LibraryStore) -> None:
    store.sync('dropbox', '/b', [file('/b/Dune.mobi', 'Dune', 'Frank Herbert')], T0)
    store.sync('local', 'd:/b', [file('D:/b/Duna.epub', 'Duna', 'Frank Herbert')], T0)
    dune, duna = book_of(store, '/b/dune.mobi'), book_of(store, 'd:/b/duna.epub')
    store.record_source_rating(duna, 'googlebooks', None, None, T0, {'googlebooks': ['science fiction']})
    store.record_identity(dune, '/works/OL1W', T0)
    store.record_identity(duna, '/works/OL1W', T0)
    assert store.book_tags(dune) == {'googlebooks': ['science fiction']}


def test_an_older_state_file_is_refused(tmp_path: Path) -> None:
    path = tmp_path / 'state.sqlite'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE books (path_lower TEXT PRIMARY KEY)')
    with pytest.raises(StateError, match='older version'), LibraryStore.open(path):
        pass
