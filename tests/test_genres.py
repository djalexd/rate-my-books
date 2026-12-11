import json
from pathlib import Path

import pytest

from rate_my_books.genres import GenreMap, load_genre_map, tag_parts

GENRES = GenreMap.build()


@pytest.mark.parametrize(
    ('tag', 'expected'),
    [
        ('science fiction', ['science fiction']),
        ('Fiction / Science Fiction / Space Opera', ['science fiction']),
        ('time travel', ['science fiction']),  # not travel
        ('description and travel', ['travel']),
        ('voyages and travels', ['adventure', 'travel']),
        ('tibet (china) -- description and travel', ['travel']),
        ('constantinople -- history -- siege, 1453 -- fiction', ['historical']),
        ('english literature -- history and criticism', []),  # literary criticism, not history
        ('detective and mystery stories', ['crime & mystery']),
        ('world war, 1939-1945', ['war']),
        ('juvenile fiction', ['children & young adult']),
        ('magic realism', ['literary fiction']),  # not fantasy
        ('magic', ['fantasy']),
        ('Middle Earth (Imaginary place)', ['fantasy']),
        ('fiction', []),  # too broad to say anything
        ('romanian literature', []),
    ],
)
def test_tags_map_to_genres(tag: str, expected: list[str]) -> None:
    assert GENRES.genres_of(tag) == expected


def test_tag_parts() -> None:
    assert tag_parts('Fiction / Science Fiction, General -- History') == [
        'fiction',
        'science fiction',
        'general',
        'history',
    ]


def test_a_book_gets_its_best_supported_genres() -> None:
    tags = {
        'openlibrary': ['science fiction', 'space opera', 'dystopias', 'war stories', 'fiction'],
        'googlebooks': ['fiction / science fiction / military', 'adventure stories'],
    }
    assert GENRES.classify(tags) == ('science fiction', 'war', 'adventure')  # 4, 2 and 1 tags


def test_at_most_three_genres() -> None:
    tags = {'openlibrary': ['science fiction', 'fantasy', 'horror', 'romance', 'humor']}
    assert len(GENRES.classify(tags)) == 3


def test_the_authors_tags_only_count_without_the_books_own() -> None:
    guessed = {'openlibrary:author': ['detective and mystery stories', 'detective and mystery stories, romanian']}
    assert GENRES.classify(guessed) == ('crime & mystery',)
    assert GENRES.classify({**guessed, 'googlebooks': ['Fiction / Humorous']}) == ('humor',)
    assert GENRES.classify({**guessed, 'googlebooks': ['Fiction']}) == ('crime & mystery',)  # own tags, no genre


def test_unmapped_counts_books_per_tag() -> None:
    tags = {
        1: {'openlibrary': ['romanian literature', 'science fiction']},
        2: {'openlibrary': ['romanian literature'], 'googlebooks': ['romanian literature']},
        3: {'openlibrary': ['fiction']},
    }
    assert GENRES.unmapped(tags) == {'romanian literature': 2, 'fiction': 1}


def test_a_genre_map_file_extends_the_table(tmp_path: Path) -> None:
    path = tmp_path / 'genre-map.json'
    path.write_text(json.dumps({'Classics': ['romanian literature'], 'cooking': ['cookery', 'recipes']}))
    genres = load_genre_map(path)
    assert genres.genres_of('romanian literature') == ['classics']
    assert genres.genres_of('recipes') == ['cooking']
    assert genres.genres_of('science fiction') == ['science fiction']  # the built-in table still applies


def test_no_genre_map_file_means_the_built_in_table(tmp_path: Path) -> None:
    assert load_genre_map(tmp_path / 'missing.json').genres_of('romanian literature') == []


def test_a_malformed_genre_map_is_reported(tmp_path: Path) -> None:
    path = tmp_path / 'genre-map.json'
    path.write_text(json.dumps({'classics': 'not a list'}))
    with pytest.raises(ValueError, match='genre-map.json'):
        load_genre_map(path)
