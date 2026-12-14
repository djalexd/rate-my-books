"""Rank rated books by a Bayesian average: a rating backed by few ratings is pulled toward the library's mean.

    score = (n * rating + m * mean) / (n + m)

`m` (the prior weight) acts as `m` "virtual" ratings at the library mean: a book needs well over `m` real ratings
before its own rating dominates. Unlike mixing the score with log(count), popularity only matters while the count
is small, and the score stays on the 0-5 scale. The recommender's quality score works the same way
(`features.quality`).
"""

from collections.abc import Sequence
from dataclasses import dataclass

from rate_my_books.rating import RatedBook

PRIOR_WEIGHT = 100
DEFAULT_MEAN = 3.8  # when nothing is rated yet


@dataclass(frozen=True)
class Ranked:
    book: RatedBook
    score: float


def library_mean(books: Sequence[RatedBook]) -> float:
    """Mean rating of the books that have one (rating 0 means no source found the book)."""
    rated = [b.rating for b in books if b.rating > 0]
    return sum(rated) / len(rated) if rated else DEFAULT_MEAN


def bayesian_rating(book: RatedBook, prior_mean: float, prior_weight: float = PRIOR_WEIGHT) -> float:
    n = max(book.ratings_count, 0)
    return (n * book.rating + prior_weight * prior_mean) / (n + prior_weight)


def has_genre(book: RatedBook, genre: str) -> bool:
    """Case-insensitive, and a part is enough: 'science' finds 'science fiction'."""
    wanted = genre.strip().lower()
    return any(wanted in g.lower() for g in book.genres)


def ranked(
    books: Sequence[RatedBook],
    prior_weight: float = PRIOR_WEIGHT,
    prior_mean: float | None = None,
    genre: str | None = None,
    language: str | None = None,
) -> list[Ranked]:
    """Books with a rating (and the genre and a file in the language, when given), best Bayesian average first.

    `prior_mean` defaults to the mean of the whole library, also when filtering by genre, so scores do not change
    with the filter.
    """
    mean = library_mean(books) if prior_mean is None else prior_mean
    chosen = [
        b
        for b in books
        if b.rating > 0
        and (genre is None or has_genre(b, genre))
        and (language is None or language.strip().lower() in b.languages)
    ]
    scored = [Ranked(b, bayesian_rating(b, mean, prior_weight)) for b in chosen]
    return sorted(scored, key=lambda r: r.score, reverse=True)
