"""Thin client for the Open Library search API (subjects, ratings, authors)."""

import logging
import re
from collections import Counter
from dataclasses import dataclass, replace
from typing import Any

import requests
from rapidfuzz import fuzz

from rate_my_books.text import normalize

SEARCH_URL = 'https://openlibrary.org/search.json'
FIELDS = 'key,title,author_name,subject,ratings_average,ratings_count'
_JUNK_SUBJECT_PREFIXES = (
    'nyt:',
    'open_syllabus',
    'translations',
    'accessible book',
    'protected daisy',
    'lending library',
    'in library',
    'large type',
    'reading level',
    'internet archive',
)


@dataclass(frozen=True)
class OpenLibraryBook:
    title: str
    author: str | None
    subjects: list[str]
    rating: float | None
    rating_count: int | None
    work_key: str | None = None  # e.g. /works/OL45883W, shared by all editions and translations


class OpenLibraryError(Exception):
    """An Open Library request failed (as opposed to finding nothing)."""


def _clean_subjects(subjects: list[str]) -> list[str]:
    """Open Library subjects fuse several tags ('fiction, science fiction, general') and
    carry parenthetical notes; split them into plain lowercase tags."""
    cleaned = set()
    for subject in subjects:
        if subject.strip().lower().startswith(_JUNK_SUBJECT_PREFIXES):
            continue
        for part in re.sub(r'\([^)]*\)', '', subject).split(','):
            tag = part.strip().lower()
            if tag and tag != 'general':
                cleaned.add(tag)
    return sorted(cleaned)


def _fetch(params: dict[str, Any]) -> list[OpenLibraryBook]:
    try:
        r = requests.get(
            SEARCH_URL,
            params={**params, 'fields': FIELDS},
            headers={'User-Agent': 'rate-my-books (personal recommender)'},
            timeout=15,
        )
        r.raise_for_status()
        docs = r.json().get('docs', [])
    except (requests.RequestException, ValueError) as e:
        raise OpenLibraryError(f'Open Library request failed: {e}') from e
    return [
        OpenLibraryBook(
            title=d['title'],
            author=(d.get('author_name') or [None])[0],
            subjects=_clean_subjects(d.get('subject', [])),
            rating=d.get('ratings_average'),
            rating_count=d.get('ratings_count'),
            work_key=d.get('key'),
        )
        for d in docs
        if d.get('title')
    ]


def _search(params: dict[str, Any]) -> list[OpenLibraryBook]:
    """Like `_fetch`, but a failed request counts as no results."""
    try:
        return _fetch(params)
    except OpenLibraryError as e:
        logging.error(e)
        return []


def _best_title_match(title: str, found: list[OpenLibraryBook], min_score: int = 80) -> OpenLibraryBook | None:
    wanted = normalize(title)
    scored = [(fuzz.ratio(wanted, normalize(b.title)), b) for b in found]
    scored = [(s, b) for s, b in scored if s >= min_score]
    # among equally good title matches, prefer the one with the most subjects
    return max(scored, key=lambda sb: (sb[0], len(sb[1].subjects)))[1] if scored else None


def _author_subjects(title: str, author: str, max_subjects: int = 8) -> OpenLibraryBook | None:
    """Stand-in for a book Open Library only knows under another title (typically a translation):
    the subjects most common across the author's works. Rating is left unknown."""
    common = _common_subjects(author, _search({'author': author, 'limit': 25}), max_subjects)
    if not common:
        return None
    return OpenLibraryBook(title=title, author=author, subjects=common, rating=None, rating_count=None)


def _common_subjects(author: str, found: list[OpenLibraryBook], max_subjects: int) -> list[str]:
    """Subjects shared by at least two of the author's works, most common first."""
    wanted = normalize(author)
    works = [b for b in found if b.author and fuzz.ratio(wanted, normalize(b.author)) >= 85]
    counts = Counter(s for w in works for s in set(w.subjects))
    return [s for s, c in counts.most_common() if c >= 2][:max_subjects]


def author_subjects(author: str, max_subjects: int = 8) -> list[str]:
    """The subjects most common across the author's works. Raises OpenLibraryError when the request fails."""
    return _common_subjects(author, _fetch({'author': author, 'limit': 25}), max_subjects)


def find_book(title: str, author: str | None = None) -> OpenLibraryBook | None:
    """Best title match among the top hits, else the author's typical subjects; None if neither."""
    params: dict[str, Any] = {'title': title, 'limit': 5}
    if author:
        params['author'] = author
    best = _best_title_match(title, _search(params))
    if best is not None and best.subjects:
        return best
    fallback = _author_subjects(title, author) if author else None
    if best is not None and fallback is not None:
        return replace(best, subjects=fallback.subjects)
    return best or fallback


def find_work(title: str, author: str | None = None, isbn: str | None = None) -> OpenLibraryBook | None:
    """The Open Library work of a book: by ISBN when known (exact), else the best title match.

    Raises OpenLibraryError when a request fails, so the lookup can be retried later.
    """
    if isbn:
        by_isbn = _fetch({'isbn': isbn, 'limit': 1})
        if by_isbn:
            return by_isbn[0]
    params: dict[str, Any] = {'title': title, 'limit': 5}
    if author:
        params['author'] = author
    return _best_title_match(title, _fetch(params))


def books_for_subject(subject: str, limit: int = 30) -> list[OpenLibraryBook]:
    """Highest-rated English books for a subject."""
    return _search({'q': f'subject:"{subject}" language:eng', 'sort': 'rating', 'limit': limit})
