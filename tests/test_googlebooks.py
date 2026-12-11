from typing import Any

import pytest
import requests

from rate_my_books.googlebooks import GoogleBooks
from rate_my_books.lookup import Found, LookupFailed

KEY = 'secret-key'
DUNE = {
    'items': [
        {'volumeInfo': {'title': 'Dune', 'authors': ['Frank Herbert'], 'averageRating': 4.5, 'ratingsCount': 120}},
        {'volumeInfo': {'title': 'Dune', 'authors': ['Frank Herbert'], 'averageRating': 4, 'ratingsCount': 30}},
        {
            'volumeInfo': {
                'title': 'Dune Messiah',
                'authors': ['Frank Herbert'],
                'averageRating': 4.0,
                'ratingsCount': 999,
            }
        },
        {'volumeInfo': {'title': 'Dune', 'authors': ['Frank Herbert']}},
    ]
}


class _Response:
    def __init__(self, status_code: int, payload: Any) -> None:
        self.status_code, self._payload = status_code, payload

    def json(self) -> Any:
        return self._payload


def test_most_rated_matching_edition(monkeypatch: pytest.MonkeyPatch) -> None:
    books = GoogleBooks(KEY)
    seen: list[dict[str, Any]] = []

    def get(url: str, params: dict[str, Any], **kwargs: object) -> _Response:
        seen.append(params)
        return _Response(200, DUNE if params['q'].startswith('intitle') else {})

    monkeypatch.setattr(books._session, 'get', get)
    assert books.lookup('Dune', 'Frank Herbert', '9780441013593').found == Found(4.5, 120)
    assert [p['q'] for p in seen] == ['isbn:9780441013593', 'intitle:"Dune" inauthor:"Frank Herbert"']
    assert seen[0]['key'] == KEY


def test_categories_of_the_matching_volumes(monkeypatch: pytest.MonkeyPatch) -> None:
    books = GoogleBooks(KEY)
    volumes = {
        'items': [
            {
                'volumeInfo': {
                    'title': 'Dune',
                    'authors': ['Frank Herbert'],
                    'categories': ['Fiction / Science Fiction'],
                }
            },
            {'volumeInfo': {'title': 'Dune', 'categories': ['Fiction', 'Fiction / Science Fiction']}},
            {'volumeInfo': {'title': 'Cooking', 'categories': ['Cooking']}},  # not the book
        ]
    }
    seen: list[dict[str, Any]] = []

    def get(url: str, params: dict[str, Any], **kwargs: object) -> _Response:
        seen.append(params)
        return _Response(200, volumes)

    monkeypatch.setattr(books._session, 'get', get)
    found = books.lookup('Dune', 'Frank Herbert', None)
    assert found.found is None  # no ratings, but the categories still count
    assert found.tags == ('Fiction / Science Fiction', 'Fiction')
    assert 'categories' in seen[0]['fields']


def test_nothing_rated_is_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    books = GoogleBooks(KEY)
    monkeypatch.setattr(books._session, 'get', lambda *a, **k: _Response(200, {}))
    assert not books.lookup('Dune', None, None)


def test_quota_exceeded_is_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    books = GoogleBooks(KEY)
    monkeypatch.setattr(books._session, 'get', lambda *a, **k: _Response(429, {'error': {}}))
    with pytest.raises(LookupFailed, match='429'):
        books.lookup('Dune', None, None)


def test_errors_never_carry_the_key(monkeypatch: pytest.MonkeyPatch) -> None:
    books = GoogleBooks(KEY)

    def boom(*args: object, **kwargs: object) -> None:
        raise requests.ConnectionError(f'Max retries exceeded with url: /books/v1/volumes?q=Dune&key={KEY}')

    monkeypatch.setattr(books._session, 'get', boom)
    with pytest.raises(LookupFailed) as failure:
        books.lookup('Dune', None, None)
    assert KEY not in str(failure.value)
    assert failure.value.__cause__ is None and failure.value.__suppress_context__
