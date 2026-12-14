import re
import unicodedata


def strip_accents(text: str) -> str:
    """'Grădina' -> 'Gradina'; everything else is kept."""
    decomposed = unicodedata.normalize('NFKD', text)
    return unicodedata.normalize('NFC', ''.join(c for c in decomposed if not unicodedata.combining(c)))


def normalize(text: str) -> str:
    """Lowercase, strip accents and punctuation, collapse whitespace."""
    return re.sub(r'\s+', ' ', re.sub(r'[^\w\s]', ' ', strip_accents(text).lower())).strip()


def split_title_author(name: str) -> tuple[str, str | None]:
    """Split a 'Title - Author' file name; the author is whatever follows the last ' - '."""
    if ' - ' not in name:
        return name.strip(), None
    title, author = name.rsplit(' - ', 1)
    return title.strip(), author.strip() or None
