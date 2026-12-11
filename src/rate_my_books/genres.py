"""Map raw genre tags from different sources onto one small set of genres.

Sources tag books in their own words: Open Library subjects ('science fiction', 'constantinople -- history -- siege,
1453 -- fiction'), Google Books categories ('fiction / science fiction / space opera'). A tag is split into parts and
each part is matched against the hand-kept table below (word boundaries, case-insensitive). When
`rate-my-books genres` lists a common tag that maps to nothing, extend the table, or add patterns in a
`genre-map.json` file (`{"genre": ["pattern", ...]}`, applied on top of this table; a new genre name adds a genre).

A book gets the genres most of its tags point to (at most MAX_GENRES). Tags guessed from the author's other works
(source 'openlibrary:author') only count when the book's own tags give no genre.
"""

import json
import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

MAX_GENRES = 3
DEFAULT_MAP_PATH = Path('genre-map.json')
FALLBACK_SUFFIX = ':author'

# genre -> patterns matched against each part of a tag
GENRES: dict[str, tuple[str, ...]] = {
    'science fiction': (
        r'science fiction',
        r'sci-?fi',
        r'space opera',
        r'cyberpunk',
        r'dystopias?',
        r'time travel',
        r'robots?',
        r'androids?',
        r'extraterrestrial \w+',
        r'life on other planets',
        r'interplanetary \w+',
        r'space (warfare|colonies|ships?|flight)',
        r'artificial intelligence',
        r'galactic \w+',
    ),
    'fantasy': (
        r'fantasy',
        r'fantastic fiction',
        r'magic(?!al realism| realism)\w*',
        r'wizards?',
        r'dragons?',
        r'elves',
        r'hobbits?',
        r'middle earth',
        r'imaginary (places|wars and battles)',
        r'sword and sorcery',
    ),
    'adventure': (
        r'adventure\w*',
        r'sea stories',
        r'buried treasure',
        r'treasure troves?',
        r'pirates?',
        r'survival',
        r'shipwrecks?',
        r'castaways',
        r'western stories',
        r'westerns?',
        r'frontier and pioneer life',
        r'cowboys',
        r'swashbucklers?',
        r'explorers?',
        r'expeditions?',
        r'voyages and travels',
    ),
    'travel': (
        r'(?<!time )travel(s|ers?|ing)?',
        r'description and travel',
        r'voyages and travels',
        r'mountaineering',
        r'travel writing',
    ),
    'historical': (
        r'historical( fiction)?',
        r'history(?! and criticism)',
        r'middle ages',
        r'renaissance',
        r'kings and rulers',
        r'knights and knighthood',
        r'courts and courtiers',
    ),
    'crime & mystery': (
        r'myster(y|ies)',
        r'detective( and mystery)?( stories| fiction)?',
        r'crime',
        r'murder',
        r'police( procedural)?',
        r'private investigators',
        r'criminals',
    ),
    'thriller': (
        r'thrillers?',
        r'suspense',
        r'espionage',
        r'spies',
        r'spy stories',
        r'terrorism',
        r'conspiracies',
        r'legal stories',
    ),
    'horror': (
        r'horror( tales| stories| fiction)?',
        r'ghost stories',
        r'ghosts?',
        r'vampires?',
        r'supernatural',
        r'zombies',
        r'haunted houses',
        r'monsters',
    ),
    'war': (
        r'war',
        r'war stories',
        r'world war',
        r'military( fiction| history| life)?',
        r'soldiers',
        r'battles?',
        r'naval (history|operations|battles)',
    ),
    'romance': (r'romance', r'love stories', r'man-woman relationships'),
    'humor': (r'humou?r(ous)?( stories| fiction)?', r'satire', r'comic fiction', r'parod(y|ies)', r'wit and humor'),
    'children & young adult': (
        r'juvenile( fiction| literature)?',
        r"children'?s (stories|literature|fiction|books)",
        r'young adult( fiction)?',
        r'fairy tales',
    ),
    'poetry': (r'poetry', r'poems', r'verse'),
    'philosophy & essays': (r'philosophy', r'ethics', r'metaphysics', r'existentialism', r'essays'),
    'biography & memoir': (r'biography', r'autobiography', r'memoirs?', r'diaries'),
    'religion & spirituality': (
        r'religion',
        r'spiritual(ity|ism)?',
        r'mysticism',
        r'buddhism',
        r'christianity',
        r'meditation',
        r'theology',
        r'occultism',
    ),
    'self-help & business': (r'self-help', r'success', r'business', r'management', r'leadership'),
    'classics': (r'classics?', r'classic literature'),
    'literary fiction': (
        r'literary fiction',
        r'psychological fiction',
        r'domestic fiction',
        r'bildungsroman',
        r'family sagas?',
        r'magic(al)? realism',
    ),
}


def tag_parts(tag: str) -> list[str]:
    """'Fiction / Science Fiction / General' -> ['fiction', 'science fiction', 'general']."""
    return [p for p in (part.strip().lower() for part in re.split(r'--|/|,|;', tag)) if p]


@dataclass(frozen=True)
class GenreMap:
    rules: Mapping[str, tuple[re.Pattern[str], ...]]

    @classmethod
    def build(cls, extra: Mapping[str, Sequence[str]] | None = None) -> 'GenreMap':
        patterns: dict[str, list[str]] = {genre: list(p) for genre, p in GENRES.items()}
        for genre, more in (extra or {}).items():
            patterns.setdefault(genre.strip().lower(), []).extend(more)
        return cls({g: tuple(re.compile(rf'\b(?:{p})\b', re.IGNORECASE) for p in ps) for g, ps in patterns.items()})

    def genres_of(self, tag: str) -> list[str]:
        parts = tag_parts(tag)
        return [g for g, patterns in self.rules.items() if any(p.search(part) for p in patterns for part in parts)]

    def _ranked(self, tags: Iterable[str]) -> list[str]:
        votes: Counter[str] = Counter()
        for tag in set(tags):
            votes.update(self.genres_of(tag))
        order = list(self.rules)
        return sorted(votes, key=lambda g: (-votes[g], order.index(g)))[:MAX_GENRES]

    def classify(self, tags_by_source: Mapping[str, Sequence[str]]) -> tuple[str, ...]:
        """The book's genres, most supported first; author-level tags only when the book's own give none."""
        own = [t for src, tags in tags_by_source.items() if not src.endswith(FALLBACK_SUFFIX) for t in tags]
        guessed = [t for src, tags in tags_by_source.items() if src.endswith(FALLBACK_SUFFIX) for t in tags]
        return tuple(self._ranked(own) or self._ranked(guessed))

    def unmapped(self, tags_by_book: Mapping[int, Mapping[str, Sequence[str]]]) -> Counter[str]:
        """How many books carry each tag that maps to no genre."""
        counts: Counter[str] = Counter()
        for by_source in tags_by_book.values():
            counts.update({t for tags in by_source.values() for t in tags if not self.genres_of(t)})
        return counts


def load_genre_map(path: Path | None = None) -> GenreMap:
    """The built-in table, plus the patterns in `path` (default ./genre-map.json) when that file exists."""
    path = path or DEFAULT_MAP_PATH
    if not path.is_file():
        return GenreMap.build()
    extra = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(extra, dict) or not all(
        isinstance(v, list) and all(isinstance(p, str) for p in v) for v in extra.values()
    ):
        raise ValueError(f'{path}: expected {{"genre": ["pattern", ...]}}')
    return GenreMap.build(extra)
