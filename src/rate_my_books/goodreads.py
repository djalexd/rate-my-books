"""Goodreads ratings through the JSON autocomplete endpoint behind the site's search box.

Goodreads has had no public API since 2020, and its search and book pages now answer scripted clients with an AWS
WAF JavaScript challenge (HTTP 202). The autocomplete endpoint is not behind it and returns each hit's average
rating and rating count. Idea from https://github.com/shreeyachand/goodreads-mcp (MIT). This is an unofficial
endpoint, so: one session, one request per book, and any non-200 answer (a challenge, throttling) is a failure to
retry later, never a "not found".
"""

from typing import Any

import requests

from rate_my_books.lookup import Found, Hit, LookupFailed, best_hit

AUTOCOMPLETE_URL = 'https://www.goodreads.com/book/auto_complete'
HEADERS = {
    'Accept': 'application/json',
    'User-Agent': (
        'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
        '(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36'
    ),
}
_session = requests.Session()


def _hit(item: dict[str, Any]) -> Hit:
    try:
        rating: float | None = float(item.get('avgRating') or '')
    except ValueError:
        rating = None
    return Hit(
        title=str(item.get('bookTitleBare') or item.get('title') or ''),
        author=(item.get('author') or {}).get('name'),
        rating=rating,
        ratings_count=int(item.get('ratingsCount') or 0),
    )


def search(query: str) -> list[Hit]:
    try:
        r = _session.get(AUTOCOMPLETE_URL, params={'format': 'json', 'q': query}, headers=HEADERS, timeout=15)
    except requests.RequestException as e:
        raise LookupFailed(f'Goodreads request failed: {type(e).__name__}') from None
    if r.status_code != 200:
        raise LookupFailed(f'Goodreads answered HTTP {r.status_code}')
    try:
        items = r.json()
    except ValueError:
        raise LookupFailed('Goodreads answered something other than JSON') from None
    return [_hit(item) for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def search_queries(title: str, author: str | None) -> list[str]:
    """Title and author, then title and surname: the search finds nothing for a long form of a name
    ("Feodor Mihailovici Dostoievski") that it finds for the surname alone."""
    if not author:
        return [title]
    surname = author.split()[-1]
    return list(dict.fromkeys([f'{title} {author}', f'{title} {surname}']))


def lookup(title: str, author: str | None, isbn: str | None) -> Found | None:
    """By ISBN first (that edition), then by title and author."""
    if isbn:
        found = best_hit(search(isbn), title, author, exact=True)
        if found:
            return found
    for query in search_queries(title, author):
        found = best_hit(search(query), title, author)
        if found:
            return found
    return None
