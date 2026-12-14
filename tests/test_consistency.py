from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from rate_my_books import cli
from rate_my_books.consistency import (
    LANGUAGE,
    NAME,
    QUIT,
    SKIP,
    CheckSummary,
    Issue,
    check_files,
    language_issue,
    name_issue,
)
from rate_my_books.metadata import BookInfo
from rate_my_books.rating import (
    LOCAL,
    RatedBook,
    book_languages,
    detect_languages,
    file_language,
    local_files,
    local_folder_key,
)
from rate_my_books.state import FileRecord, LibraryStore
from rate_my_books.viewer import ranked

T0 = datetime(2026, 12, 1, tzinfo=UTC)
ROMANIAN = 'Si atunci el s-a dus acasa, pentru ca nu mai era nimic de facut si era foarte tarziu. ' * 5
ENGLISH = 'And then he went home, because there was nothing that he could do with the night. ' * 5


@pytest.fixture
def books(tmp_path: Path) -> Path:
    folder = tmp_path / 'books'
    folder.mkdir()
    return folder


@pytest.fixture
def store(tmp_path: Path) -> Iterator[LibraryStore]:
    with LibraryStore.open(tmp_path / 'state.sqlite') as s:
        yield s


def _sync(store: LibraryStore, folder: Path, text: str = ROMANIAN) -> list[FileRecord]:
    """Sync the folder and detect every new file's language as the language of `text`."""
    store.sync(LOCAL, local_folder_key(folder), local_files(folder), T0)
    detect_languages(store, local_folder_key(folder), read_info=lambda _: BookInfo(text=text))
    return store.files(LOCAL, local_folder_key(folder))


def _touch(folder: Path, *names: str) -> None:
    for name in names:
        (folder / name).write_bytes(b'')


def _names(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir())


def _no_info(_: Path) -> BookInfo:
    return BookInfo()


def _check(store: LibraryStore, folder: Path, *answers: str) -> tuple[list[Issue], CheckSummary]:
    seen: list[Issue] = []
    queue = list(answers)
    summary = check_files(
        store,
        store.files(LOCAL, local_folder_key(folder)),
        report=seen.append,
        ask=(lambda _: queue.pop(0)) if answers else None,
        read_info=_no_info,
    )
    return seen, summary


def test_languages_are_detected_once_per_file(store: LibraryStore, books: Path) -> None:
    _touch(books, 'Herbert - Dune [en].mobi', 'notes.txt')
    [record] = _sync(store, books, ENGLISH)
    assert (record.detected, record.detected_by, record.confirmed) == ('en', 'text', None)
    assert detect_languages(store, local_folder_key(books), read_info=lambda _: BookInfo(text=ROMANIAN)) == 0


def test_an_undetectable_language_is_remembered_as_empty(store: LibraryStore, books: Path) -> None:
    _touch(books, 'Mystery.pdf')
    [record] = _sync(store, books, '')
    assert (record.detected, record.detected_by) == ('', None)
    assert file_language(record) is None


def test_file_language_prefers_confirmed_then_tag_then_detected(store: LibraryStore, books: Path) -> None:
    _touch(books, 'Herbert - Dune [en].mobi', 'Dune - Herbert.mobi')
    untagged, tagged = _sync(store, books, ROMANIAN)  # by path
    assert file_language(untagged) == 'ro'  # detected
    assert file_language(tagged) == 'en'  # the tag
    store.confirm_language(LOCAL, tagged.path_key, 'de')
    assert file_language(store.files(LOCAL, local_folder_key(books))[1]) == 'de'


def test_book_languages_gathers_the_files_of_a_book(store: LibraryStore, books: Path) -> None:
    _touch(books, 'Frank Herbert - Dune [en].mobi', 'Frank Herbert - Dune [ro].epub')
    records = _sync(store, books)
    assert len({r.book_id for r in records}) == 1
    assert book_languages(store) == {records[0].book_id: ('en', 'ro')}


def test_language_issue_when_the_tag_and_the_detection_disagree(store: LibraryStore, books: Path) -> None:
    _touch(books, 'Frank Herbert - Dune [en].mobi', 'Mihail Sadoveanu - Baltagul [ro].mobi')
    dune, baltagul = _sync(store, books, ROMANIAN)
    assert language_issue(baltagul) is None
    issue = language_issue(dune)
    assert issue is not None
    assert issue.problem == 'the file name says [en], detected from its text: [ro]'
    assert [c.label for c in issue.choices] == [
        '[en] is right: keep the name',
        '[ro] is right: rename to "Frank Herbert - Dune [ro].mobi"',
    ]


def test_keeping_the_tag_confirms_it(store: LibraryStore, books: Path) -> None:
    _touch(books, 'Frank Herbert - Dune [en].mobi')
    _sync(store, books, ROMANIAN)
    issues, summary = _check(store, books, '1')
    assert [i.kind for i in issues] == [LANGUAGE]
    assert _names(books) == ['Frank Herbert - Dune [en].mobi']
    assert store.files()[0].confirmed == 'en'
    assert _check(store, books)[0] == []  # not reported again


def test_taking_the_detected_language_renames_and_keeps_the_state(store: LibraryStore, books: Path) -> None:
    _touch(books, 'Frank Herbert - Dune [en].mobi')
    [before] = _sync(store, books, ROMANIAN)
    _check(store, books, '2')
    assert _names(books) == ['Frank Herbert - Dune [ro].mobi']
    [after] = store.files()
    assert (after.book_id, after.detected, after.confirmed) == (before.book_id, 'ro', 'ro')
    assert after.path.endswith('Frank Herbert - Dune [ro].mobi')
    assert _sync(store, books) == [after]  # the next `rate` sees the same file, nothing new


def test_name_issue_proposes_the_normalized_name(store: LibraryStore, books: Path) -> None:
    _touch(books, 'Dune - Frank Herbert.mobi', 'Frank Herbert - Dune_Messiah [ro].mobi')
    records = _sync(store, books, ROMANIAN)
    issues = [name_issue(r, _no_info) for r in records]
    assert [i.choices[0].rename_to.name if i and i.choices[0].rename_to else None for i in issues] == [
        'Frank Herbert - Dune [ro].mobi',  # the language from the state
        'Frank Herbert - Dune Messiah [ro].mobi',
    ]


def test_keeping_a_name_is_remembered(store: LibraryStore, books: Path) -> None:
    _touch(books, 'Frank Herbert - Dune_Messiah [ro].mobi')
    _sync(store, books)
    issues, _ = _check(store, books, '2')
    assert [i.kind for i in issues] == [NAME]
    assert _names(books) == ['Frank Herbert - Dune_Messiah [ro].mobi']
    assert _check(store, books)[0] == []


def test_a_star_answers_every_later_problem_of_its_kind(store: LibraryStore, books: Path) -> None:
    _touch(books, 'A - One_x [ro].mobi', 'B - Two_x [ro].mobi', 'C - Three_x [ro].mobi')
    _sync(store, books)
    issues, summary = _check(store, books, SKIP, '1*')
    assert len(issues) == 3
    assert _names(books) == ['A - One_x [ro].mobi', 'B - Two x [ro].mobi', 'C - Three x [ro].mobi']
    assert (summary.fixed, summary.skipped) == (2, 1)


def test_quit_stops_and_a_taken_name_fails(store: LibraryStore, books: Path) -> None:
    _touch(books, 'A - One_x [ro].mobi', 'A - One x [ro].epub', 'B - Two_x [ro].mobi')
    (books / 'A - One x [ro].mobi').write_bytes(b'taken')
    _sync(store, books)
    issues, summary = _check(store, books, '1', QUIT)
    assert (summary.failed, summary.stopped, len(issues)) == (1, True, 2)
    assert 'B - Two_x [ro].mobi' in _names(books)


def test_both_problems_of_one_file_are_fixed_in_turn(store: LibraryStore, books: Path) -> None:
    _touch(books, 'Frank Herbert - Dune_Messiah [en].mobi')
    _sync(store, books, ROMANIAN)
    issues, _ = _check(store, books, '2', '1')
    assert [i.kind for i in issues] == [LANGUAGE, NAME]
    assert _names(books) == ['Frank Herbert - Dune Messiah [ro].mobi']
    assert _check(store, books)[0] == []


def test_view_filters_by_language() -> None:
    dune = RatedBook('Dune - Herbert', 'p', 4.3, 1000, languages=('en', 'ro'))
    baltagul = RatedBook('Baltagul - Sadoveanu', 'p', 4.0, 1000, languages=('ro',))
    assert [r.book for r in ranked([dune, baltagul], language='en')] == [dune]
    assert [r.book for r in ranked([dune, baltagul], language='RO')] == [dune, baltagul]


def test_normalize_apply_moves_the_files_in_the_state(
    tmp_path: Path, books: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _touch(books, 'Dune - Frank Herbert.mobi')
    with LibraryStore.open(tmp_path / 'state.sqlite') as store:
        [before] = _sync(store, books, ENGLISH)
    monkeypatch.setattr('rate_my_books.naming.read_book_info', lambda _: BookInfo(text=ENGLISH))
    state = str(tmp_path / 'state.sqlite')
    assert cli.main(['normalize', '--local-path', str(books), '--apply', '--state', state]) == 0
    with LibraryStore.open(tmp_path / 'state.sqlite') as store:
        [after] = store.files()
    assert after.path.endswith('Frank Herbert - Dune [en].mobi')
    assert (after.book_id, after.detected) == (before.book_id, 'en')


def test_cli_check_reports_without_asking(
    tmp_path: Path, books: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _touch(books, 'Frank Herbert - Dune [en].mobi')
    monkeypatch.setattr('rate_my_books.rating.read_book_info', lambda _: BookInfo(text=ROMANIAN))
    args = ['check', '--local-path', str(books), '--state', str(tmp_path / 's.sqlite'), '--report']
    assert cli.main(args) == 1
    out = capsys.readouterr().out
    assert 'language: the file name says [en], detected from its text: [ro]' in out
    assert '1 problems, 0 fixed' in out
    assert _names(books) == ['Frank Herbert - Dune [en].mobi']
