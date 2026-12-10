import pytest
import requests

from rate_my_books import openlibrary
from rate_my_books.openlibrary import OpenLibraryBook, OpenLibraryError, find_book, find_work


def ol(title: str, author: str, subjects: list[str]) -> OpenLibraryBook:
    return OpenLibraryBook(title, author, subjects, 4.0, 100)


def test_clean_subjects_splits_fused_tags_and_drops_junk() -> None:
    cleaned = openlibrary._clean_subjects(
        [
            'Fiction, Science Fiction, General',
            'Fiction (fictional works by one author)',
            'nyt:combined-print-and-e-book-fiction=2020-01-01',
            'Open_syllabus_project',
        ]
    )
    assert cleaned == ['fiction', 'science fiction']


def test_find_book_prefers_close_title_match(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        openlibrary,
        '_search',
        lambda params: [
            ol('Something Else Entirely', 'A', ['x']),
            ol('Concert din muzică de Bach', 'A', ['romanian literature']),
        ],
    )
    found = find_book('Concert de muzica de Bach', 'A')
    assert found is not None
    assert found.subjects == ['romanian literature']


def test_find_book_falls_back_to_authors_common_subjects(monkeypatch: pytest.MonkeyPatch) -> None:
    works = [
        ol('Work 1', 'Philip K. Dick', ['science fiction', 'dystopias']),
        ol('Work 2', 'Philip K. Dick', ['science fiction', 'time travel']),
        ol('Other Person', 'Someone Else', ['cooking', 'cooking']),
    ]
    monkeypatch.setattr(
        openlibrary, '_search', lambda params: works if 'author' in params and 'title' not in params else []
    )
    found = find_book('Omul din Castelul Inalt', 'Philip K. Dick')
    assert found is not None
    assert found.title == 'Omul din Castelul Inalt'
    assert found.subjects == ['science fiction']  # only subjects shared by at least two of the author's works
    assert found.rating is None


def test_find_book_without_author_and_no_match_is_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(openlibrary, '_search', lambda params: [])
    assert find_book('Nothing') is None


def test_find_work_prefers_the_isbn(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, object]] = []

    def fetch(params: dict[str, object]) -> list[OpenLibraryBook]:
        seen.append(params)
        return [OpenLibraryBook('Dune', 'Frank Herbert', [], 4.2, 10, '/works/OL893415W')]

    monkeypatch.setattr(openlibrary, '_fetch', fetch)
    found = find_work('Duna', 'Frank Herbert', '9780441013593')
    assert found is not None
    assert found.work_key == '/works/OL893415W'
    assert seen == [{'isbn': '9780441013593', 'limit': 1}]


def test_find_work_falls_back_to_the_title(monkeypatch: pytest.MonkeyPatch) -> None:
    def fetch(params: dict[str, object]) -> list[OpenLibraryBook]:
        if 'isbn' in params:
            return []
        return [OpenLibraryBook('Dune', 'Frank Herbert', [], 4.2, 10, '/works/OL893415W')]

    monkeypatch.setattr(openlibrary, '_fetch', fetch)
    found = find_work('Dune', 'Frank Herbert', '9780441013593')
    assert found is not None
    assert found.work_key == '/works/OL893415W'


def test_find_work_raises_when_the_request_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def down(*args: object, **kwargs: object) -> None:
        raise requests.ConnectionError('down')

    monkeypatch.setattr('rate_my_books.openlibrary.requests.get', down)
    with pytest.raises(OpenLibraryError):
        find_work('Dune')
    assert openlibrary._search({'q': 'x'}) == []  # the lenient search used for subjects still swallows it
