"""`normalize`: rename the book files of a folder to `Author - Title [lang].ext`.

    Garadina din Rama - Arthur C. Clarke;Gentry Lee.mobi -> Arthur C. Clarke & Gentry Lee - Grădina din Rama [ro].mobi

- **Title and author** come from the file name, tidied (underscores, `2- X`, ALL CAPS, `;` between authors). The
  title embedded in the file wins when it is the same title with accents, or the full title of a name that was cut
  off; when it says something else it is only shown. A file name without an author takes both from the metadata.
  With a `search` (Goodreads), a close misspelling of a title by the same author is corrected.
- **Language** is detected from the book's text (EPUB, MOBI, AZW3), else taken from its metadata, else guessed from
  the title, else `default_language`; a file whose language stays unknown is not renamed.

The language tag also tells `parse_book_file` that a name is author first. Files already named this way are only
tidied (their tag is kept and they are not read again), so running it twice changes nothing.
"""

import os
import re
import time
import unicodedata
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

from rapidfuzz import fuzz

from rate_my_books.goodreads import search_queries
from rate_my_books.importer import BOOK_EXTENSIONS, parse_book_file
from rate_my_books.language import book_language
from rate_my_books.lookup import Hit, LookupFailed
from rate_my_books.metadata import BookInfo, read_book_info
from rate_my_books.text import normalize, strip_accents

CORRECTION_MATCH = 88  # fuzz.ratio a search hit's title needs to replace ours (a misspelling, not another book)
AUTHOR_MATCH = 80  # fuzz.token_set_ratio of the authors
CUT_OFF_MIN = 20  # a file-name title at least this long that the embedded title starts with was cut off

_FORBIDDEN = re.compile(r'[<>"/\\|?*\x00-\x1f]')  # not allowed in Windows (or Dropbox) file names
_SERIES = re.compile(r'\s*\([^)]*\)\s*$')  # 'Grădina din Rama (Rama, #3)'

Search = Callable[[str], list[Hit]]


@dataclass(frozen=True)
class Rename:
    source: Path
    target: Path | None  # None: left alone, the notes say why
    notes: tuple[str, ...] = ()

    @property
    def changes(self) -> bool:
        return self.target is not None and self.target.name != self.source.name


def _tidy(text: str) -> str:
    text = _FORBIDDEN.sub('', unicodedata.normalize('NFC', text).replace('_', ' '))
    return re.sub(r'\s+', ' ', text).strip()


def clean_title(title: str) -> str:
    text = _tidy(title)
    text = re.sub(r'(?<=\w)- ', ' - ', text)  # 'Lumea Fluviului 2- Vasul' -> 'Lumea Fluviului 2 - Vasul'
    text = re.sub(r'\s*:\s+', ' - ', text).replace(':', '-')  # ':' is not allowed in Windows file names
    text = re.sub(r'\s+(?=[.,;!?])', '', text)  # 'trista_.' -> 'trista .' -> 'trista.'
    letters = [c for c in text if c.isalpha()]
    if len(letters) >= 4 and all(c.isupper() for c in letters):
        text = text.capitalize()  # 'EL SIRVIENTE DE LOS HUESOS' -> 'El sirviente de los huesos'
    return text


def clean_author(authors: Iterable[str], flip: bool = False) -> str | None:
    """One author string from one or several ('A;B', 'A & B'); `flip` turns 'Herbert, Frank' into 'Frank Herbert'."""
    names: list[str] = []
    for raw in authors:
        for part in re.split(r'\s*[;&]\s*', raw):
            name = _tidy(part)
            if flip and name.count(',') == 1:
                surname, given = (p.strip() for p in name.split(','))
                name = f'{given} {surname}'.strip()
            if name and normalize(name) not in {normalize(n) for n in names}:
                names.append(name)
    return ' & '.join(names) or None


def _with_accents(ours: str, theirs: str | None) -> str:
    """`theirs` when it only adds accents to `ours`."""
    return theirs if theirs and theirs != ours and strip_accents(theirs) == ours else ours


def _embedded_title(title: str, embedded: str | None) -> tuple[str, str | None]:
    """The title to use given the embedded one, and a note when they disagree."""
    if not embedded or normalize(embedded) == normalize(title):
        return _with_accents(title, embedded), None
    ours, theirs = normalize(title), normalize(embedded)
    if len(ours) >= CUT_OFF_MIN and theirs.startswith(ours):
        return embedded, f'file name was cut off ("{title}")'
    return title, f'embedded title: {embedded}'


def _numbers(text: str) -> list[str]:
    return re.findall(r'\d+', text)


def corrected_title(title: str, author: str, search: Search) -> str | None:
    """A search hit's title for the same book when ours is misspelled or lacks accents; None when ours is right.

    A hit counts when its author matches, its numbers are ours ('Dune 2' is not 'Dune 3') and its title is close.
    Raises LookupFailed when the search fails.
    """
    for query in search_queries(title, author):
        best: tuple[float, str] | None = None
        for hit in search(query):
            bare = clean_title(_SERIES.sub('', hit.title))
            if not bare or not hit.author or _numbers(bare) != _numbers(title):
                continue
            if fuzz.token_set_ratio(normalize(author), normalize(hit.author)) < AUTHOR_MATCH:
                continue
            score = fuzz.ratio(normalize(title), normalize(bare))
            if score >= CORRECTION_MATCH and (best is None or score > best[0]):
                best = (score, bare)
        if best is not None:
            found = best[1]
            if normalize(found) == normalize(title):
                return None if _with_accents(title, found) == title else found
            return found
    return None


def _language(info: BookInfo, title: str, default: str | None) -> tuple[str | None, str]:
    found, how = book_language(info.text, info.language, title)
    return (found, how) if found and how else (default, 'default')


def target_name(author: str | None, title: str, language: str, suffix: str) -> str:
    return f'{f"{author} - " if author else ""}{title} [{language}]{suffix.lower()}'


def plan_rename(
    path: Path,
    *,
    language: str | None = None,
    read_info: Callable[[Path], BookInfo] | None = None,
) -> Rename:
    """The rename of one file, as `normalize` would do it; `language` (e.g. from the state) wins over detection."""
    return _plan_one(path, None, None, read_info or read_book_info, language)[0]


def _plan_one(
    path: Path,
    default_language: str | None,
    search: Search | None,
    read_info: Callable[[Path], BookInfo],
    known_language: str | None = None,
) -> tuple[Rename, bool]:
    """The rename for one file, and whether it was looked up with `search`."""
    book = parse_book_file(path.name)
    if book is None:
        return Rename(path, None, ('no title in the file name',)), False
    title, author = clean_title(book.title), clean_author([book.author] if book.author else [])
    if book.language:  # named by an earlier run: keep the tag, only tidy
        return Rename(path, path.with_name(target_name(author, title, book.language, path.suffix))), False

    notes: list[str] = []
    info = read_info(path)
    embedded_title = clean_title(info.title) if info.title else None
    embedded_author = clean_author(info.authors, flip=True)
    if author is None and embedded_title and embedded_author:
        title, author = embedded_title, embedded_author
        notes.append('title and author from metadata')
    else:
        title, note = _embedded_title(title, embedded_title)
        notes += [note] if note else []
        if author is None and embedded_author:
            author = embedded_author
            notes.append('author from metadata')
        elif author and embedded_author:
            author = _with_accents(author, embedded_author)

    looked_up = False
    if search is not None and author:
        looked_up = True
        try:
            corrected = corrected_title(title, author, search)
        except LookupFailed as e:
            notes.append(str(e))
        else:
            if corrected:
                notes.append(f'title from Goodreads (was "{title}")')
                title = corrected

    if not title:
        return Rename(path, None, (*notes, 'no title left after cleaning')), looked_up
    language, how = (known_language, 'text') if known_language else _language(info, title, default_language)
    if language is None:
        return Rename(path, None, (*notes, 'language unknown: pass --default-language')), looked_up
    if how != 'text':
        notes.append(f'language from {how}')
    if author is None:
        notes.append('no author')
    return Rename(path, path.with_name(target_name(author, title, language, path.suffix)), tuple(notes)), looked_up


def plan_renames(
    folder: Path,
    *,
    default_language: str | None = None,
    search: Search | None = None,
    pause: float = 1.0,
    read_info: Callable[[Path], BookInfo] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> Iterator[Rename]:
    """The rename of every book file directly in `folder`, one at a time (a lookup takes a while). Nothing is
    renamed; a file whose new name is taken (by another file, or by an earlier rename here) is left alone."""
    read_info = read_info or read_book_info
    files = sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in BOOK_EXTENSIONS)
    existing = {os.path.normcase(p.name) for p in files}
    taken: set[str] = set()
    for path in files:
        rename, looked_up = _plan_one(path, default_language, search, read_info)
        if rename.target is not None:
            key = os.path.normcase(rename.target.name)
            if key in taken or (key != os.path.normcase(path.name) and key in existing):
                rename = Rename(path, None, (*rename.notes, f'{rename.target.name} already exists'))
            else:
                taken.add(key)
        yield rename
        if looked_up:
            sleep(pause)


def apply_renames(renames: Iterable[Rename]) -> list[tuple[Rename, str]]:
    """Rename the files; never overwrites another file. Returns the renames that failed, with why."""
    failed = []
    for rename in renames:
        if rename.target is None or not rename.changes:
            continue
        target = rename.target
        if target.exists() and not os.path.samefile(rename.source, target):
            failed.append((rename, f'{target.name} already exists'))
            continue
        try:
            rename.source.rename(target)
        except OSError as e:
            failed.append((rename, str(e)))
    return failed
