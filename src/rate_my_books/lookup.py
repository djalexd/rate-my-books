"""What the rating sources have in common: their answer, their failure, and picking the right search hits."""

import re
from collections.abc import Iterable
from dataclasses import dataclass

from rapidfuzz import fuzz

from rate_my_books.text import normalize

TITLE_MATCH = 80  # fuzz.ratio of the titles without parenthesized parts
AUTHOR_MATCH = 80  # fuzz.token_set_ratio, so "F.M. Dostoievski" matches "Feodor Mihailovici Dostoievski"


@dataclass(frozen=True)
class Found:
    rating: float
    ratings_count: int


class LookupFailed(Exception):
    """The request failed (network, throttling, a bot challenge): ask again on a later run."""


@dataclass(frozen=True)
class Hit:
    title: str
    author: str | None
    rating: float | None
    ratings_count: int
    tags: tuple[str, ...] = ()  # genre tags the source gives (Google Books categories)


@dataclass(frozen=True)
class Match:
    """What a search says about the book: its best-supported rating, and the tags of every hit that is the book."""

    found: Found | None = None
    tags: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return self.found is not None or bool(self.tags)


def _bare(title: str) -> str:
    """'Adolescentul (Romanian edition) (Biblioteca Polirom)' -> 'adolescentul'."""
    return normalize(re.sub(r'\([^)]*\)|\[[^\]]*\]', ' ', title))


def match(hits: Iterable[Hit], title: str, author: str | None, exact: bool = False) -> Match:
    """The hits that are the book: `exact` (an ISBN search) accepts every hit; otherwise a hit needs a close title
    and, when both are known, a compatible author (a missed book is better than another book's rating)."""
    wanted_title, wanted_author = _bare(title), normalize(author or '')

    def is_the_book(hit: Hit) -> bool:
        if exact:
            return True
        if fuzz.ratio(wanted_title, _bare(hit.title)) < TITLE_MATCH:
            return False
        return not (wanted_author and hit.author) or (
            fuzz.token_set_ratio(wanted_author, normalize(hit.author)) >= AUTHOR_MATCH
        )

    books = [h for h in hits if is_the_book(h)]
    rated = [h for h in books if h.rating is not None and h.ratings_count > 0]
    best = max(rated, key=lambda h: h.ratings_count, default=None)
    found = Found(best.rating, best.ratings_count) if best is not None and best.rating is not None else None
    return Match(found, tuple(dict.fromkeys(t for h in books for t in h.tags)))


def best_hit(hits: Iterable[Hit], title: str, author: str | None, exact: bool = False) -> Found | None:
    """The rating of the matching hit with the most ratings; None when no hit is the book or none is rated."""
    return match(hits, title, author, exact).found
