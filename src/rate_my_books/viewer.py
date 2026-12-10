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


def ranked(
    books: Sequence[RatedBook], prior_weight: float = PRIOR_WEIGHT, prior_mean: float | None = None
) -> list[Ranked]:
    """Books with a rating, best Bayesian average first; `prior_mean` defaults to the library mean."""
    mean = library_mean(books) if prior_mean is None else prior_mean
    scored = [Ranked(b, bayesian_rating(b, mean, prior_weight)) for b in books if b.rating > 0]
    return sorted(scored, key=lambda r: r.score, reverse=True)
