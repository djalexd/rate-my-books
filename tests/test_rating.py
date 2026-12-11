from datetime import UTC, datetime
from pathlib import Path

from rate_my_books.genres import GenreMap
from rate_my_books.rating import RatedBook, build_steps, load_ratings, local_files, rated_books, save_ratings
from rate_my_books.state import FoundFile, LibraryStore

T0 = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


def test_rated_books_carry_source_and_genres(tmp_path: Path) -> None:
    with LibraryStore.open(tmp_path / 's.sqlite') as store:
        store.sync('dropbox', '/b', [FoundFile('/b/dune.mobi', '/B/Dune.mobi', 'Dune', 'Frank Herbert')], T0)
        book_id = store.pending(['goodreads'])[0].id
        store.record_source_rating(book_id, 'goodreads', 4.27, 1000, T0)
        store.record_source_rating(
            book_id, 'openlibrary', None, None, T0, {'openlibrary': ['science fiction', 'ecology', 'fiction']}
        )
        store.finish_rating(book_id, T0)
        books = rated_books(store, GenreMap.build())
    assert books == [RatedBook('Dune - Frank Herbert', '/B/Dune.mobi', 4.27, 1000, 'goodreads', ('science fiction',))]
    save_ratings(books, tmp_path / 'ratings.json')
    assert load_ratings(tmp_path / 'ratings.json') == books


def test_build_steps_in_order_and_google_books_needs_a_key() -> None:
    assert [s.name for s in build_steps(('goodreads', 'openlibrary', 'googlebooks'), None)] == [
        'openlibrary',
        'goodreads',
    ]
    assert [s.name for s in build_steps(('googlebooks',), 'key')] == ['googlebooks']


def test_local_files_parse_names_and_skip_other_files(tmp_path: Path) -> None:
    (tmp_path / 'Dune - Frank Herbert.epub').write_bytes(b'')
    (tmp_path / 'Inferno_Brown_Dan.mobi').write_bytes(b'')
    (tmp_path / 'notes.txt').write_bytes(b'')
    (tmp_path / 'sub.epub').mkdir()
    found = local_files(tmp_path)
    assert [(f.title, f.author) for f in found] == [('Dune', 'Frank Herbert'), ('Inferno', 'Dan Brown')]
    assert Path(found[0].path).is_absolute()
