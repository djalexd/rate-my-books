import pytest
import requests

from rate_my_books import goodreads
from rate_my_books.goodreads import get_best_rating, parse_rating

SEARCH_PAGE = """
<table><tr>
  <td><a class="bookTitle" href="/book/show/44767458-dune"><span>Dune (Dune, #1)</span></a>
  <span class="greyText smallText uitext"><span class="minirating"><span class="stars"></span>
    4.27 avg rating &mdash; 1,534,082 ratings</span></span></td>
</tr></table>
"""
BOOK_PAGE = """
<html><head><script type="application/ld+json">
{"@context": "https://schema.org", "@type": "Book", "name": "Dune",
 "aggregateRating": {"@type": "AggregateRating", "ratingValue": 4.27, "ratingCount": 1534082}}
</script></head><body></body></html>
"""


def test_search_page() -> None:
    assert parse_rating(SEARCH_PAGE) == (4.27, 1534082)


def test_book_page_an_isbn_search_lands_on() -> None:
    assert parse_rating(BOOK_PAGE) == (4.27, 1534082)


def test_no_results() -> None:
    assert parse_rating('<html><body>No results.</body></html>') is None


class _Response:
    def __init__(self, status_code: int, text: str) -> None:
        self.status_code, self.text = status_code, text


@pytest.mark.parametrize(('status', 'expected'), [(200, (4.27, 1534082)), (429, (-1.0, 0)), (503, (-1.0, 0))])
def test_throttling_is_a_failure_not_a_miss(monkeypatch: pytest.MonkeyPatch, status: int, expected: object) -> None:
    monkeypatch.setattr(goodreads._session, 'get', lambda *a, **k: _Response(status, SEARCH_PAGE))
    assert get_best_rating('Dune') == expected


def test_network_error_is_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: object, **kwargs: object) -> None:
        raise requests.ConnectionError('down')

    monkeypatch.setattr(goodreads._session, 'get', boom)
    assert get_best_rating('Dune') == (-1.0, 0)
