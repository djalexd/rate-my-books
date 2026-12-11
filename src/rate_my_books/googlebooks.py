"""Google Books ratings and categories (books/v1 volumes search).

Needs an API key (GOOGLE_BOOKS_API_KEY): the keyless quota is shared by everyone and usually used up. Ratings are
sparse, but the catalog covers many non-English editions. The key is never logged or put in an error message.
"""

from typing import Any

import requests

from rate_my_books.lookup import Hit, LookupFailed, Match, match

VOLUMES_URL = 'https://www.googleapis.com/books/v1/volumes'
FIELDS = 'items(volumeInfo(title,authors,averageRating,ratingsCount,categories))'


def _hit(item: dict[str, Any]) -> Hit:
    info = item.get('volumeInfo') or {}
    rating = info.get('averageRating')
    return Hit(
        title=str(info.get('title') or ''),
        author=(info.get('authors') or [None])[0],
        rating=float(rating) if isinstance(rating, (int, float)) else None,
        ratings_count=int(info.get('ratingsCount') or 0),
        tags=tuple(str(c) for c in info.get('categories') or []),
    )


class GoogleBooks:
    def __init__(self, api_key: str) -> None:
        self._key = api_key
        self._session = requests.Session()

    def search(self, query: str) -> list[Hit]:
        params: dict[str, str | int] = {
            'q': query,
            'key': self._key,
            'fields': FIELDS,
            'maxResults': 10,
            'printType': 'books',
        }
        try:
            r = self._session.get(VOLUMES_URL, params=params, timeout=15)
        except requests.RequestException as e:
            # the exception text can contain the request URL, and with it the key
            raise LookupFailed(f'Google Books request failed: {type(e).__name__}') from None
        if r.status_code != 200:
            raise LookupFailed(f'Google Books answered HTTP {r.status_code}')
        try:
            items = r.json().get('items') or []
        except (ValueError, AttributeError):
            raise LookupFailed('Google Books answered something other than JSON') from None
        return [_hit(item) for item in items if isinstance(item, dict)]

    def lookup(self, title: str, author: str | None, isbn: str | None) -> Match:
        """Rating and categories: by ISBN first (that edition), then by title and author."""
        if isbn:
            by_isbn = match(self.search(f'isbn:{isbn}'), title, author, exact=True)
            if by_isbn:
                return by_isbn
        query = f'intitle:"{title}"' + (f' inauthor:"{author}"' if author else '')
        return match(self.search(query), title, author)
