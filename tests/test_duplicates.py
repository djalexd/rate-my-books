from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from rate_my_books import cli
from rate_my_books.duplicates import (
    DUPLICATES_FOLDER,
    Copy,
    DuplicateError,
    candidates,
    compare,
    keep_only,
    load_group,
    split,
)
from rate_my_books.metadata import BookInfo, _trailing_size
from rate_my_books.rating import LOCAL, local_files, local_folder_key
from rate_my_books.state import FileRecord, FoundFile, LibraryStore, _numbers

T0 = datetime(2026, 12, 1, tzinfo=UTC)
STORY = ' '.join(f'cuvant{i} si apoi ceva' for i in range(200))  # 800 words, every passage different
OTHER = ' '.join(f'altceva{i} cu totul nou' for i in range(200))


def _copy(text: str, name: str = 'x.mobi') -> Copy:
    record = FileRecord(LOCAL, name, name, 1, 'ro', 'text', None)
    return Copy(record, len(text), tuple(text.split()))


@pytest.fixture
def books(tmp_path: Path) -> Path:
    folder = tmp_path / 'books'
    folder.mkdir()
    return folder


@pytest.fixture
def store(tmp_path: Path) -> Iterator[LibraryStore]:
    with LibraryStore.open(tmp_path / 'state.sqlite') as s:
        yield s


def _write(folder: Path, texts: dict[str, str]) -> None:
    for name, text in texts.items():
        (folder / name).write_text(text, encoding='utf-8')


def _sync(store: LibraryStore, folder: Path) -> None:
    store.sync(LOCAL, local_folder_key(folder), local_files(folder), T0)


def _group(store: LibraryStore, folder: Path) -> list[list[FileRecord]]:
    return candidates(store, local_folder_key(folder))


def _read_text(path: Path) -> str:
    return path.read_text(encoding='utf-8')


def test_the_same_text_word_for_word() -> None:
    cmp = compare(_copy(STORY), _copy(STORY))
    assert cmp.verdict == 'the same text, word for word'
    assert cmp.same and not cmp.different
    assert (cmp.only_in_a, cmp.only_in_b) == ((), ())


def test_small_edits_are_still_the_same_text_and_shown() -> None:
    edited = STORY.replace('cuvant100 si apoi', 'cuvant100 si atunci')
    cmp = compare(_copy(STORY), _copy(edited))
    assert cmp.verdict.startswith('the same text with small edits (99%')
    assert cmp.only_in_a == ('apoi ceva cuvant100 si apoi ceva cuvant101 si apoi',)
    assert cmp.only_in_b == ('apoi ceva cuvant100 si atunci ceva cuvant101 si apoi',)


def test_a_cut_short_copy_is_part_of_the_other() -> None:
    half = ' '.join(STORY.split()[:400])
    assert compare(_copy(half), _copy(STORY)).verdict == 'the first is part of the second (100% of it is there)'
    assert compare(_copy(STORY), _copy(half)).verdict == 'the second is part of the first (100% of it is there)'


def test_different_books_and_unreadable_copies() -> None:
    assert compare(_copy(STORY), _copy(OTHER)).verdict == 'different books (almost nothing shared)'
    unreadable = compare(_copy(STORY), _copy(''))
    assert unreadable.verdict == 'cannot compare: no text read from one'
    assert not unreadable.same and not unreadable.different


def test_groups_are_files_of_one_book_in_one_language(store: LibraryStore, books: Path) -> None:
    _write(books, {'A - Carte [ro].mobi': STORY, 'A - Carte_ [ro].mobi': STORY, 'A - Carte [en].mobi': STORY})
    _sync(store, books)
    [group] = _group(store, books)
    assert sorted(Path(r.path).name for r in group) == ['A - Carte [ro].mobi', 'A - Carte_ [ro].mobi']


def test_split_gives_different_books_their_own(store: LibraryStore, books: Path) -> None:
    _write(books, {'Platon - Hippias maior [ro].mobi': STORY, 'Platon - Hippias minor [ro].mobi': OTHER})
    _sync(store, books)
    [records] = _group(store, books)
    group = load_group(records, read_text=_read_text, read_info=lambda _: BookInfo())
    assert [len(c) for c in group.clusters] == [1, 1]
    assert group.splittable
    assert split(store, group) == 1
    assert len({r.book_id for r in store.files()}) == 2
    assert _group(store, books) == []


def test_copies_of_one_text_are_not_split(store: LibraryStore, books: Path) -> None:
    _write(books, {'A - Carte [ro].mobi': STORY, 'A - Carte. [ro].mobi': STORY, 'A - Carte! [ro].mobi': OTHER})
    _sync(store, books)
    [records] = _group(store, books)
    group = load_group(records, read_text=_read_text, read_info=lambda _: BookInfo())
    assert sorted(len(c) for c in group.clusters) == [1, 2]
    assert group.splittable  # the third shares nothing with the two copies


def test_keep_only_moves_the_others_aside(store: LibraryStore, books: Path) -> None:
    _write(books, {'A - Carte [ro].mobi': STORY, 'A - Carte_ [ro].mobi': STORY})
    _sync(store, books)
    [records] = _group(store, books)
    keep, other = load_group(records, read_text=_read_text, read_info=lambda _: BookInfo()).copies
    assert keep_only(store, keep, [keep, other]) == [books / DUPLICATES_FOLDER / other.path.name]
    assert sorted(p.name for p in books.iterdir()) == ['A - Carte [ro].mobi', DUPLICATES_FOLDER]
    assert [Path(r.path).name for r in store.files()] == ['A - Carte [ro].mobi']


def test_keep_only_never_overwrites(store: LibraryStore, books: Path) -> None:
    _write(books, {'A - Carte [ro].mobi': STORY, 'A - Carte_ [ro].mobi': STORY})
    (books / DUPLICATES_FOLDER).mkdir()
    (books / DUPLICATES_FOLDER / 'A - Carte_ [ro].mobi').write_text('older')
    _sync(store, books)
    [records] = _group(store, books)
    keep, other = load_group(records, read_text=_read_text, read_info=lambda _: BookInfo()).copies
    with pytest.raises(DuplicateError, match='already exists'):
        keep_only(store, keep, [other])
    assert other.path.exists()


@pytest.mark.parametrize(
    ('title', 'numbers'),
    [
        ('winnetou vol i', ['1']),
        ('winnetou vol ii', ['2']),
        ('winnetou vol iii', ['3']),
        ('regii blestemati 6', ['6']),
        ('ludovic al xiv lea', ['14']),
        ('i a spus ce i a spus', []),  # 'i' is also a Romanian word
        ('henric al v', ['5']),
    ],
)
def test_numbers_include_roman_ones(title: str, numbers: list[str]) -> None:
    assert _numbers(title) == numbers


def test_volumes_with_roman_numbers_are_different_books(store: LibraryStore) -> None:
    names = ('Winnetou - vol I', 'Winnetou - vol II')
    store.sync(LOCAL, 'd:/b', [FoundFile(f'd:/b/{n}', f'D:/b/{n}', n, 'Karl May') for n in names], T0)
    assert len({r.book_id for r in store.files()}) == 2


def test_trailing_entries_are_cut_off_text_records() -> None:
    assert _trailing_size(b'hello' + b'XY\x83', 0b10) == 3  # one entry of 3 bytes, its size in its last byte
    assert _trailing_size(b'hello' + b'\x01', 0b1) == 2  # multibyte: (last byte & 3) + 1
    assert _trailing_size(b'hello' + b'\x00' + b'Z\x82', 0b11) == 3  # the entry, then one multibyte byte
    assert _trailing_size(b'hello', 0) == 0


def test_cli_duplicates_report(
    tmp_path: Path, books: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(books, {'A - Carte [ro].mobi': STORY, 'A - Carte_ [ro].mobi': STORY})
    monkeypatch.setattr('rate_my_books.duplicates.read_full_text', _read_text)
    monkeypatch.setattr('rate_my_books.duplicates.read_book_info', lambda _: BookInfo(producer='calibre (0.7.40) [x]'))
    monkeypatch.setattr('rate_my_books.rating.read_book_info', lambda _: BookInfo(text=''))
    args = ['duplicates', '--local-path', str(books), '--state', str(tmp_path / 's.sqlite'), '--report']
    assert cli.main(args) == 0
    out = capsys.readouterr().out
    assert '2 files held as one book, in [ro]' in out
    assert '800 words, calibre (0.7.40)' in out
    assert 'A-B: the same text, word for word' in out
    assert '1 books with more than one file in one language: 0 split off, 0 moved aside' in out
