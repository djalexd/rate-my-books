"""Goodreads scraping: the rating of a book from a search by title or ISBN."""

import json
import logging
import re

import requests
from bs4 import BeautifulSoup

HEADERS = {
    'Accept': 'text/html',
    'Accept-Encoding': 'gzip, deflate',
    'User-Agent': (
        'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
        '(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36'
    ),
}
_session = requests.Session()  # reuse the connection across books
_RATING_PATTERN = re.compile(r'(\d+\.\d+)\s+avg rating\s+—\s+([\d,]+)\s+ratings')


def extract_rating_and_count(text: str) -> tuple[float | None, int | None]:
    match = _RATING_PATTERN.search(text)
    if not match:
        return None, None
    return float(match.group(1)), int(match.group(2).replace(',', ''))


def _book_page_rating(soup: BeautifulSoup) -> tuple[float, int] | None:
    """A book page (where an ISBN search lands) carries its rating as schema.org JSON-LD."""
    for script in soup.find_all('script', type='application/ld+json'):
        try:
            data = json.loads(script.string or '')
        except ValueError:
            continue
        aggregate = data.get('aggregateRating') if isinstance(data, dict) else None
        if isinstance(aggregate, dict) and aggregate.get('ratingValue') is not None:
            return float(aggregate['ratingValue']), int(aggregate.get('ratingCount') or 0)
    return None


def parse_rating(html: str) -> tuple[float, int] | None:
    """Rating and count of the first hit of a search page, or of a book page; None if neither is found."""
    soup = BeautifulSoup(html, 'html.parser')
    if soup.find('a', class_='bookTitle'):
        mini = soup.find('span', class_='minirating')
        rating, count = extract_rating_and_count(mini.get_text(strip=True)) if mini else (None, None)
        return (rating, count) if rating is not None and count is not None else None
    return _book_page_rating(soup)


def get_best_rating(query: str) -> tuple[float, int]:
    """Rating and rating count for a Goodreads search (title and author, or an ISBN).

    Returns (-1.0, 0) when the request fails (so it can be retried later) and
    (0.0, 0) when nothing usable was found.
    """
    try:
        r = _session.get('https://www.goodreads.com/search', params={'q': query}, headers=HEADERS, timeout=10)
    except requests.RequestException as e:
        logging.error(f'Error fetching data from goodreads: {e}')
        return -1.0, 0
    if r.status_code != 200:
        # throttling or a block page: retry later rather than record the book as not found
        logging.error(f'Goodreads answered {r.status_code} for {query!r}')
        return -1.0, 0
    return parse_rating(r.text) or (0.0, 0)
