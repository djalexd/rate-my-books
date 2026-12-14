from datetime import UTC, datetime
from pathlib import Path

import pytest

from rate_my_books import cli
from rate_my_books.importer import ImportedBook, parse_book_file
from rate_my_books.language import detect_language, guess_title_language, language_code
from rate_my_books.lookup import Hit, LookupFailed
from rate_my_books.metadata import BookInfo, palmdoc_decompress
from rate_my_books.naming import (
    Rename,
    Search,
    apply_renames,
    clean_author,
    clean_title,
    corrected_title,
    plan_renames,
)
from rate_my_books.rating import LOCAL, local_files, local_folder_key
from rate_my_books.state import LibraryStore

ROMANIAN = 'Si atunci el s-a dus acasa, pentru ca nu mai era nimic de facut si era foarte tarziu. ' * 5
ENGLISH = 'And then he went home, because there was nothing that he could do with the night. ' * 5


def _plan(
    folder: Path, info: BookInfo, default_language: str | None = None, search: Search | None = None
) -> list[Rename]:
    return list(
        plan_renames(
            folder, default_language=default_language, search=search, read_info=lambda _: info, sleep=lambda _: None
        )
    )


def _touch(folder: Path, *names: str) -> None:
    for name in names:
        (folder / name).write_bytes(b'')


@pytest.mark.parametrize(
    ('text', 'expected'),
    [(ROMANIAN, 'ro'), (ENGLISH, 'en'), ('Dune', None), (ROMANIAN + ENGLISH, None)],
)
def test_detect_language(text: str, expected: str | None) -> None:
    assert detect_language(text) == expected


@pytest.mark.parametrize(
    ('title', 'expected'),
    [
        ('Grădina din Rama', 'ro'),
        ('Cine l-a ucis pe Palomino Molero', 'ro'),
        ('The Ocean at the End of the Lane', 'en'),
        ('Dune', None),
    ],
)
def test_guess_title_language(title: str, expected: str | None) -> None:
    assert guess_title_language(title) == expected


@pytest.mark.parametrize(
    ('raw', 'expected'),
    [('en', 'en'), ('en-US', 'en'), ('rum', 'ro'), ('ron', 'ro'), ('Romanian', 'ro'), ('und', None), (None, None)],
)
def test_language_code(raw: str | None, expected: str | None) -> None:
    assert language_code(raw) == expected


@pytest.mark.parametrize(
    ('raw', 'expected'),
    [
        ('Lumea Fluviului 2- Vasul_Miraculos', 'Lumea Fluviului 2 - Vasul Miraculos'),
        ('EL SIRVIENTE DE LOS HUESOS', 'El sirviente de los huesos'),
        ('Sapiens: A Brief History', 'Sapiens - A Brief History'),
        ('Incredibila si trista_. (povestiri)', 'Incredibila si trista. (povestiri)'),
        ('Ce?  Unde*', 'Ce Unde'),
        ('Ojog-Brasoveanu', 'Ojog-Brasoveanu'),
        ('IT', 'IT'),
    ],
)
def test_clean_title(raw: str, expected: str) -> None:
    assert clean_title(raw) == expected


def test_clean_author_joins_and_flips() -> None:
    assert clean_author(['Arthur C. Clarke;Gentry Lee']) == 'Arthur C. Clarke & Gentry Lee'
    assert clean_author(['Herbert, Frank'], flip=True) == 'Frank Herbert'
    assert clean_author(['Herbert, Frank']) == 'Herbert, Frank'
    assert clean_author(['A', 'a', 'B']) == 'A & B'
    assert clean_author([]) is None


@pytest.mark.parametrize(
    ('name', 'title', 'author', 'language'),
    [
        ('Frank Herbert - Dune [en].mobi', 'Dune', 'Frank Herbert', 'en'),
        ('Dan Dobos - Abatia 2 - Blestemul Abatiei [ro].mobi', 'Abatia 2 - Blestemul Abatiei', 'Dan Dobos', 'ro'),
        ('Only A Title [en].epub', 'Only A Title', None, 'en'),
        ('Dune - Frank Herbert.mobi', 'Dune', 'Frank Herbert', None),  # not normalized: title first
    ],
)
def test_parse_book_file_reads_normalized_names(name: str, title: str, author: str | None, language: str) -> None:
    assert parse_book_file(name) == ImportedBook(title, author, name, language)


def test_plan_puts_the_author_first_and_tags_the_language(tmp_path: Path) -> None:
    _touch(tmp_path, 'Garadina din Rama - Arthur C. Clarke;Gentry Lee.mobi', 'cover.jpg')
    [rename] = _plan(tmp_path, BookInfo(text=ROMANIAN))
    assert rename.target == tmp_path / 'Arthur C. Clarke & Gentry Lee - Garadina din Rama [ro].mobi'
    assert rename.notes == ()


def test_plan_takes_the_full_title_of_a_cut_off_name(tmp_path: Path) -> None:
    _touch(tmp_path, 'Uimitoarele peripetii ale jupanului Anti - Jules Verne.mobi')
    info = BookInfo(title='Uimitoarele peripetii ale jupanului Antifer', authors=('Jules Verne',), text=ROMANIAN)
    [rename] = _plan(tmp_path, info)
    assert rename.target is not None
    assert rename.target.name == 'Jules Verne - Uimitoarele peripetii ale jupanului Antifer [ro].mobi'
    assert 'cut off' in rename.notes[0]


def test_plan_takes_accents_from_the_metadata_but_not_another_title(tmp_path: Path) -> None:
    _touch(tmp_path, 'Legion de Tormenta - Stan Nicholls.mobi', 'Dune - Frank Herbert.mobi')
    accents = _plan(tmp_path, BookInfo(title='Legión de Tormenta', text=ROMANIAN))
    assert [r.target.name for r in accents if r.target] == [
        'Frank Herbert - Dune [ro].mobi',
        'Stan Nicholls - Legión de Tormenta [ro].mobi',
    ]
    other = _plan(tmp_path, BookInfo(title='Something Else Entirely', text=ENGLISH))
    assert other[0].target == tmp_path / 'Frank Herbert - Dune [en].mobi'
    assert other[0].notes == ('embedded title: Something Else Entirely',)


def test_plan_takes_title_and_author_from_metadata_when_the_name_has_no_author(tmp_path: Path) -> None:
    _touch(tmp_path, 'pg2356.mobi')
    [rename] = _plan(tmp_path, BookInfo(title='Tommy and Co.', authors=('Jerome, Jerome K.',), text=ENGLISH))
    assert rename.target == tmp_path / 'Jerome K. Jerome - Tommy and Co. [en].mobi'


def test_plan_language_falls_back_to_metadata_title_then_default(tmp_path: Path) -> None:
    _touch(tmp_path, 'Dune - Frank Herbert.pdf')
    [from_metadata] = _plan(tmp_path, BookInfo(language='eng'))
    assert from_metadata.target == tmp_path / 'Frank Herbert - Dune [en].pdf'
    assert from_metadata.notes == ('language from metadata',)
    [unknown] = _plan(tmp_path, BookInfo())
    assert unknown.target is None
    assert 'language unknown' in unknown.notes[-1]
    [default] = _plan(tmp_path, BookInfo(), default_language='ro')
    assert default.target == tmp_path / 'Frank Herbert - Dune [ro].pdf'


def test_plan_leaves_normalized_names_alone_without_reading_them(tmp_path: Path) -> None:
    _touch(tmp_path, 'Frank Herbert - Dune [en].mobi')

    def unreadable(_: Path) -> BookInfo:
        raise AssertionError('should not be read')

    [rename] = plan_renames(tmp_path, read_info=unreadable)
    assert rename.target == rename.source
    assert not rename.changes


def test_plan_does_not_take_a_name_twice(tmp_path: Path) -> None:
    _touch(tmp_path, 'Dune - Frank Herbert.mobi', 'Dune - Frank  Herbert.mobi', 'Frank Herbert - Dune [ro].epub')
    renames = _plan(tmp_path, BookInfo(text=ROMANIAN))
    assert [r.target.name if r.target else None for r in renames] == [
        'Frank Herbert - Dune [ro].mobi',
        None,
        'Frank Herbert - Dune [ro].epub',
    ]
    assert 'already exists' in renames[1].notes[-1]


def test_plan_does_not_take_the_name_of_an_existing_file(tmp_path: Path) -> None:
    _touch(tmp_path, 'Dune - Frank Herbert.mobi', 'Frank Herbert - Dune [ro].mobi')
    renames = _plan(tmp_path, BookInfo(text=ROMANIAN))
    assert [r.target for r in renames] == [None, tmp_path / 'Frank Herbert - Dune [ro].mobi']


def _search(*hits: Hit) -> Search:
    def search(query: str) -> list[Hit]:
        return list(hits)

    return search


def test_corrected_title_fixes_a_misspelling_by_the_same_author() -> None:
    hit = Hit('Grădina din Rama (Rama, #3)', 'Arthur C. Clarke', 4.0, 10)
    assert corrected_title('Garadina din Rama', 'Arthur C. Clarke & Gentry Lee', _search(hit)) == 'Grădina din Rama'


@pytest.mark.parametrize(
    ('title', 'hit'),
    [
        ('Gradina din Rama', Hit('Gradina din Rama', 'Arthur C. Clarke', None, 0)),  # already right
        ('Garadina din Rama', Hit('Grădina din Rama', 'Someone Else', None, 0)),  # another author
        ('Apocalipsul 2', Hit('Apocalipsul 3', 'Arthur C. Clarke', None, 0)),  # another volume
        ('Rama', Hit('Rendezvous with Rama', 'Arthur C. Clarke', None, 0)),  # another book
        ('Gradina din Rama', Hit('GRADINA DIN RAMA', 'Arthur C. Clarke', None, 0)),  # only the case differs
    ],
)
def test_corrected_title_keeps_ours(title: str, hit: Hit) -> None:
    assert corrected_title(title, 'Arthur C. Clarke', _search(hit)) is None


def test_plan_notes_a_failed_lookup_and_keeps_the_title(tmp_path: Path) -> None:
    _touch(tmp_path, 'Dune - Frank Herbert.mobi')

    def failing(query: str) -> list[Hit]:
        raise LookupFailed('Goodreads answered HTTP 503')

    [rename] = _plan(tmp_path, BookInfo(text=ENGLISH), search=failing)
    assert rename.target == tmp_path / 'Frank Herbert - Dune [en].mobi'
    assert rename.notes == ('Goodreads answered HTTP 503',)


def test_apply_renames_and_never_overwrites(tmp_path: Path) -> None:
    _touch(tmp_path, 'a.mobi', 'b.mobi', 'taken.mobi')
    failed = apply_renames(
        [
            Rename(tmp_path / 'a.mobi', tmp_path / 'X - A [en].mobi'),
            Rename(tmp_path / 'b.mobi', tmp_path / 'taken.mobi'),
            Rename(tmp_path / 'taken.mobi', None),
        ]
    )
    assert sorted(p.name for p in tmp_path.iterdir()) == ['X - A [en].mobi', 'b.mobi', 'taken.mobi']
    assert [(r.source.name, why) for r, why in failed] == [('b.mobi', 'taken.mobi already exists')]


def test_palmdoc_decompress() -> None:
    # literal 'abc', a back-reference of 3 bytes 3 back ('abc'), 0xC0|('d'^0x80) -> ' d', 2 raw bytes
    assert palmdoc_decompress(b'abc' + bytes([0x80, 0x18]) + bytes([0xE4]) + b'\x02\xff\xfe') == b'abcabc d\xff\xfe'


def test_cli_normalize_prints_the_plan_and_renames_only_with_apply(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    books = tmp_path / 'books'
    books.mkdir()
    _touch(books, 'Dune - Frank Herbert.mobi', 'Mystery.pdf')
    monkeypatch.setattr(
        'rate_my_books.naming.read_book_info',
        lambda path: BookInfo(text=ENGLISH if path.suffix == '.mobi' else ''),
    )

    assert cli.main(['normalize', '--local-path', str(books)]) == 0
    out = capsys.readouterr().out
    assert '-> Frank Herbert - Dune [en].mobi' in out
    assert '!  Mystery.pdf  (language unknown: pass --default-language)' in out
    assert '1 to rename, 0 already named so, 1 left alone' in out
    assert (books / 'Dune - Frank Herbert.mobi').exists()

    assert cli.main(['normalize', '--local-path', str(books), '--apply', '--default-language', 'ro']) == 0
    assert sorted(p.name for p in books.iterdir()) == ['Frank Herbert - Dune [en].mobi', 'Mystery [ro].pdf']
    assert 'Renamed 2 files' in capsys.readouterr().out


def test_rate_finds_the_same_books_after_renaming(tmp_path: Path) -> None:
    books = tmp_path / 'books'
    books.mkdir()
    _touch(books, 'Garadina din Rama - Arthur C. Clarke;Gentry Lee.mobi', 'Clientul - John Grisham.mobi')
    with LibraryStore.open(tmp_path / 'state.sqlite') as store:
        store.sync(LOCAL, local_folder_key(books), local_files(books), datetime(2026, 1, 1, tzinfo=UTC))
        before = store.books_with_files()
        assert apply_renames(_plan(books, BookInfo(text=ROMANIAN))) == []
        synced = store.sync(LOCAL, local_folder_key(books), local_files(books), datetime(2026, 1, 2, tzinfo=UTC))
        assert (synced.new, synced.removed) == (2, 2)
        assert store.books_with_files() == before
