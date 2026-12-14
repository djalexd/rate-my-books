"""Which language a book is in: from its text (common short words), its metadata, or its title.

Only languages with a stopword list below can be detected from text; metadata codes are mapped to ISO 639-1.
"""

import re
from collections import Counter

from rate_my_books.text import normalize


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


# Frequent words that tell the languages apart. Accents are stripped first (normalize), so Romanian 'și' is 'si';
# words common to two of the languages are left out.
STOPWORDS: dict[str, frozenset[str]] = {
    'en': _words(
        'the and of to was that he his with it is for you had her but not have this they she which from were would '
        'there what been'
    ),
    'ro': _words(
        'si sa nu cu pe ca din este mai care lui dar fost pentru sau acum dupa foarte acest aceasta cand unde era '
        'avea eu ea ei iar decat sunt sint intr intre fara'
    ),
    'fr': _words('le les et est une des pas qui dans elle du au avec pour sur vous je mais nous ce'),
    'es': _words('el los las del y en una es por para pero como su lo fue estaba muy yo'),
    'de': _words('der die und das ist nicht ich sie er ein eine zu den mit sich auf dem war auch wie aber'),
    'it': _words('il che di non per sono della gli ha anche piu questo quando ma molto'),
}
MIN_HITS = 20  # stopwords needed before a text's language counts as known
MARGIN = 1.5  # the winner needs this many times the runner-up's hits

_ROMANIAN_LETTERS = re.compile('[ăşșţțĂŞȘŢȚ]')
_NAMES = {
    'english': 'en',
    'romanian': 'ro',
    'română': 'ro',
    'romana': 'ro',
    'french': 'fr',
    'german': 'de',
    'spanish': 'es',
    'italian': 'it',
    'hungarian': 'hu',
    'russian': 'ru',
    'portuguese': 'pt',
}
_THREE_LETTER = {
    'eng': 'en',
    'ron': 'ro',
    'rum': 'ro',
    'fre': 'fr',
    'fra': 'fr',
    'ger': 'de',
    'deu': 'de',
    'spa': 'es',
    'ita': 'it',
    'hun': 'hu',
    'rus': 'ru',
    'por': 'pt',
}


def language_code(raw: str | None) -> str | None:
    """ISO 639-1 code for a metadata language ('en-US', 'rum', 'Romanian'); None when unknown ('und')."""
    value = (raw or '').strip().lower()
    if value in _NAMES:
        return _NAMES[value]
    base = re.split(r'[-_]', value)[0]
    if base in _THREE_LETTER:
        return _THREE_LETTER[base]
    return base if re.fullmatch(r'[a-z]{2}', base) else None


def _hits(text: str) -> Counter[str]:
    words = normalize(text).split()
    return Counter({lang: sum(w in stop for w in words) for lang, stop in STOPWORDS.items()})


def detect_language(text: str, min_hits: int = MIN_HITS, margin: float = MARGIN) -> str | None:
    """The language of a book's text, or None when the text is too short or not clearly one language."""
    ranked = _hits(text).most_common(2)
    if not ranked or ranked[0][1] < min_hits:
        return None
    runner_up = ranked[1][1] if len(ranked) > 1 else 0
    return ranked[0][0] if ranked[0][1] >= margin * runner_up else None


TEXT, METADATA, TITLE = 'text', 'metadata', 'title'  # how a language was found


def book_language(text: str, metadata_language: str | None, title: str) -> tuple[str | None, str | None]:
    """A book's language and how it was found: from its text, else its metadata, else its title; (None, None)."""
    if found := detect_language(text):
        return found, TEXT
    if found := language_code(metadata_language):
        return found, METADATA
    if found := guess_title_language(title):
        return found, TITLE
    return None, None


def guess_title_language(title: str) -> str | None:
    """A weak guess from a title alone: Romanian letters, or stopwords of only one language."""
    if _ROMANIAN_LETTERS.search(title):
        return 'ro'
    found = [lang for lang, count in _hits(title).items() if count]
    return found[0] if len(found) == 1 else None
