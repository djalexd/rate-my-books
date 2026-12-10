from rate_my_books.lookup import Found, Hit, best_hit


def hit(title: str, author: str | None, rating: float | None = 4.0, count: int = 10) -> Hit:
    return Hit(title, author, rating, count)


def test_parenthesized_parts_and_initials_still_match() -> None:
    hits = [hit('Adolescentul (Romanian edition)', 'F.M. Dostoievski', 4.04, 25)]
    assert best_hit(hits, 'Adolescentul', 'Feodor Mihailovici Dostoievski') == Found(4.04, 25)


def test_most_rated_matching_hit_wins() -> None:
    hits = [
        hit('Dune', 'Frank Herbert', 4.1, 50),
        hit('Dune', 'Frank Herbert', 4.3, 900),
        hit('Dune Messiah', 'Frank Herbert', 4.0, 5000),
    ]
    assert best_hit(hits, 'Dune', 'Frank Herbert') == Found(4.3, 900)


def test_other_books_and_unrated_hits_are_ignored() -> None:
    hits = [hit('Inferno', 'Dante Alighieri'), hit('Dune', None, None, 0), hit('Dune', 'Frank Herbert', 4.2, 0)]
    assert best_hit(hits, 'Inferno', 'Dan Brown') is None
    assert best_hit(hits, 'Dune', 'Frank Herbert') is None


def test_an_isbn_search_accepts_any_hit() -> None:
    assert best_hit([hit('Duna', 'Frank Herbert', 4.2, 7)], 'Dune Saga 1', None, exact=True) == Found(4.2, 7)
