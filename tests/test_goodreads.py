from typing import Any

import pytest
import requests

from rate_my_books import goodreads
from rate_my_books.lookup import Found, LookupFailed

# trimmed from a real autocomplete answer
ADOLESCENTUL = [
    {
        'bookId': '94531956',
        'workId': '118681184',
        'title': 'Adolescentul (Romanian edition) (Biblioteca Polirom)',
        'bookTitleBare': 'Adolescentul (Romanian edition)',
        'avgRating': '4.04',
        'ratingsCount': 25,
        'author': {'id': 25477995, 'name': 'F.M. Dostoievski'},
    },
    {
        'bookId': '1',
        'title': 'Something Else',
        'bookTitleBare': 'Something Else',
        'avgRating': '4.90',
        'ratingsCount': 9000,
        'author': {'name': 'Someone'},
    },
]


class _Response:
    def __init__(self, status_code: int, payload: Any = None, text: str = '') -> None:
        self.status_code, self._payload, self.text = status_code, payload, text

    def json(self) -> Any:
        if self._payload is None:
            raise ValueError('not json')
        return self._payload


def _serve(monkeypatch: pytest.MonkeyPatch, answers: dict[str, _Response], seen: list[str]) -> None:
    def get(url: str, params: dict[str, str], **kwargs: object) -> _Response:
        seen.append(params['q'])
        return answers.get(params['q'], _Response(200, []))

    monkeypatch.setattr(goodreads._session, 'get', get)


def test_title_and_author_search(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    _serve(monkeypatch, {'Adolescentul Feodor Mihailovici Dostoievski': _Response(200, ADOLESCENTUL)}, seen)
    assert goodreads.lookup('Adolescentul', 'Feodor Mihailovici Dostoievski', None) == Found(4.04, 25)


def test_retries_with_the_surname(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    _serve(monkeypatch, {'Adolescentul Dostoievski': _Response(200, ADOLESCENTUL)}, seen)
    assert goodreads.lookup('Adolescentul', 'Feodor Mihailovici Dostoievski', None) == Found(4.04, 25)
    assert seen == ['Adolescentul Feodor Mihailovici Dostoievski', 'Adolescentul Dostoievski']


def test_isbn_first_then_title(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    _serve(monkeypatch, {'Adolescentul': _Response(200, ADOLESCENTUL)}, seen)
    assert goodreads.lookup('Adolescentul', None, '9789734600000') == Found(4.04, 25)
    assert seen == ['9789734600000', 'Adolescentul']


def test_a_different_book_is_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    _serve(monkeypatch, {'Something Else Ion Creanga': _Response(200, ADOLESCENTUL)}, [])
    assert goodreads.lookup('Something Else', 'Ion Creanga', None) is None  # the title matches, the author does not


@pytest.mark.parametrize('response', [_Response(202, text=''), _Response(429), _Response(200, None, '<html>')])
def test_challenge_throttling_or_html_is_a_failure(monkeypatch: pytest.MonkeyPatch, response: _Response) -> None:
    monkeypatch.setattr(goodreads._session, 'get', lambda *a, **k: response)
    with pytest.raises(LookupFailed):
        goodreads.lookup('Dune', None, None)


def test_network_error_is_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: object, **kwargs: object) -> None:
        raise requests.ConnectionError('down')

    monkeypatch.setattr(goodreads._session, 'get', boom)
    with pytest.raises(LookupFailed):
        goodreads.lookup('Dune', None, None)
