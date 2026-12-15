"""`duplicates`: compare the text of the files the state holds as one book in one language.

Files of one book in one language are probably copies of each other, but the state matches files by name, so it can
be wrong ('Winnetou vol I' / 'vol II' used to look the same). Their whole text is read (MOBI/AZW3 text records,
EPUB documents), normalized (case, accents and punctuation ignored) and compared by the 5-word passages two copies
share:

- the same text (word for word), or with small edits (most passages shared: another proofreading or conversion);
- one is part of the other (most of one's passages are in the other: cut short, or a collection);
- different books (almost nothing shared): they can be split into separate books in the state.

Copies of the same text can be reduced to one: the others are moved to a `duplicates` folder next to them (nothing
is deleted) and forgotten by the state. A size difference alone says little: the same text converted by another
program or at another time, with other images or markup, is another size.
"""

import os
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from rate_my_books.importer import parse_book_file
from rate_my_books.metadata import BookInfo, read_book_info, read_full_text
from rate_my_books.naming import clean_author, clean_title
from rate_my_books.rating import LOCAL, file_language
from rate_my_books.state import FileRecord, LibraryStore
from rate_my_books.text import normalize

PASSAGE = 5  # words per compared passage
SAME = 0.9  # share of passages for copies of one text
DIFFERENT = 0.1  # share of passages below which they are different books
SAMPLES = 3  # passages shown that only one copy has
DUPLICATES_FOLDER = 'duplicates'


@dataclass(frozen=True)
class Copy:
    record: FileRecord
    size: int
    words: tuple[str, ...]
    info: BookInfo = field(default_factory=BookInfo)

    @property
    def path(self) -> Path:
        return Path(self.record.path)

    def describe(self) -> str:
        details = [f'{self.size:,} bytes', f'{len(self.words):,} words']
        if self.info.producer:
            details.append(self.info.producer.split('[')[0].strip())
        if self.info.date:
            details.append(self.info.date[:10])
        if self.info.publisher:
            details.append(f'publisher {self.info.publisher}')
        return ', '.join(details)


def _passages(words: Sequence[str]) -> list[int]:
    return [hash(tuple(words[i : i + PASSAGE])) for i in range(len(words) - PASSAGE + 1)]


def _only_in(words: Sequence[str], mine: list[int], theirs: set[int]) -> tuple[str, ...]:
    """Up to SAMPLES stretches of text (as normalized words) whose passages the other copy does not have."""
    samples: list[str] = []
    i = 0
    while i < len(mine) and len(samples) < SAMPLES:
        if mine[i] in theirs:
            i += 1
            continue
        end = i
        while end < len(mine) and mine[end] not in theirs:
            end += 1
        stretch = words[i : min(end + PASSAGE - 1, i + 15)]
        samples.append(' '.join(stretch) + (' ...' if end + PASSAGE - 1 > i + 15 else ''))
        i = end
    return tuple(samples)


@dataclass(frozen=True)
class Comparison:
    a: Copy
    b: Copy
    shared: float  # passages both have, of all passages (Jaccard)
    a_in_b: float  # of a's passages, the share b has
    b_in_a: float
    only_in_a: tuple[str, ...] = ()
    only_in_b: tuple[str, ...] = ()

    @property
    def readable(self) -> bool:
        return bool(self.a.words and self.b.words)

    @property
    def same(self) -> bool:
        return self.readable and max(self.shared, self.a_in_b, self.b_in_a) >= SAME

    @property
    def different(self) -> bool:
        return self.readable and max(self.a_in_b, self.b_in_a) < DIFFERENT

    @property
    def verdict(self) -> str:
        if not self.readable:
            return 'cannot compare: no text read from ' + ('both' if not (self.a.words or self.b.words) else 'one')
        if self.a.words == self.b.words:
            return 'the same text, word for word'
        if self.shared >= SAME:
            return f'the same text with small edits ({self.shared:.0%} of passages shared)'
        if self.a_in_b >= SAME:
            return f'the first is part of the second ({self.a_in_b:.0%} of it is there)'
        if self.b_in_a >= SAME:
            return f'the second is part of the first ({self.b_in_a:.0%} of it is there)'
        if self.different:
            return 'different books (almost nothing shared)'
        return f'partly the same ({self.shared:.0%} of passages shared)'


def compare(a: Copy, b: Copy) -> Comparison:
    pa, pb = _passages(a.words), _passages(b.words)
    sa, sb = set(pa), set(pb)
    both = len(sa & sb)
    if not sa or not sb:
        return Comparison(a, b, 0.0, 0.0, 0.0)
    return Comparison(
        a, b, both / len(sa | sb), both / len(sa), both / len(sb), _only_in(a.words, pa, sb), _only_in(b.words, pb, sa)
    )


@dataclass(frozen=True)
class Group:
    """Files the state holds as one book in one language, compared pair by pair."""

    language: str | None
    copies: tuple[Copy, ...]
    comparisons: tuple[Comparison, ...]

    @property
    def clusters(self) -> list[list[Copy]]:
        """The copies grouped by text: the same text in one cluster, the rest each on their own."""
        cluster = {id(c): i for i, c in enumerate(self.copies)}
        for comparison in self.comparisons:
            if comparison.same:
                old, new = cluster[id(comparison.b)], cluster[id(comparison.a)]
                cluster = {k: new if v == old else v for k, v in cluster.items()}
        found: dict[int, list[Copy]] = {}
        for c in self.copies:
            found.setdefault(cluster[id(c)], []).append(c)
        return list(found.values())

    @property
    def splittable(self) -> bool:
        """Some copies are different books from the others."""
        where = {id(c): i for i, cluster in enumerate(self.clusters) for c in cluster}
        return len(set(where.values())) > 1 and all(
            cmp.different for cmp in self.comparisons if where[id(cmp.a)] != where[id(cmp.b)]
        )


def candidates(store: LibraryStore, folder_key: str) -> list[list[FileRecord]]:
    """Files of a folder that share a book and a language, by book."""
    grouped: dict[tuple[int, str | None], list[FileRecord]] = {}
    for record in store.files(LOCAL, folder_key):
        if os.path.exists(record.path):
            grouped.setdefault((record.book_id, file_language(record)), []).append(record)
    return [records for records in grouped.values() if len(records) > 1]


def load_group(
    records: Iterable[FileRecord],
    read_text: Callable[[Path], str] | None = None,
    read_info: Callable[[Path], BookInfo] | None = None,
) -> Group:
    """Read the copies' text and metadata and compare every pair."""
    read_text, read_info = read_text or read_full_text, read_info or read_book_info
    records = list(records)
    copies = tuple(
        Copy(r, os.path.getsize(r.path), tuple(normalize(read_text(Path(r.path))).split()), read_info(Path(r.path)))
        for r in records
    )
    comparisons = tuple(compare(a, b) for i, a in enumerate(copies) for b in copies[i + 1 :])
    return Group(file_language(records[0]) if records else None, copies, comparisons)


def split(store: LibraryStore, group: Group) -> int:
    """Give every cluster but the first its own book in the state; returns how many files moved to another book."""
    moved = 0
    for cluster in group.clusters[1:]:
        book = parse_book_file(cluster[0].path.name)
        title = clean_title(book.title) if book else cluster[0].path.stem
        author = clean_author([book.author]) if book and book.author else None
        for copy in cluster:
            store.split_location(LOCAL, copy.record.path_key, title, author)
            moved += 1
    return moved


class DuplicateError(Exception):
    """A copy could not be moved aside."""


def keep_only(store: LibraryStore, keep: Copy, others: Iterable[Copy]) -> list[Path]:
    """Move the other copies to a `duplicates` folder next to them and forget them; returns where they went."""
    moved = []
    for other in (o for o in others if o is not keep):
        target = other.path.parent / DUPLICATES_FOLDER / other.path.name
        if target.exists():
            raise DuplicateError(f'{target} already exists')
        target.parent.mkdir(exist_ok=True)
        try:
            other.path.rename(target)
        except OSError as e:
            raise DuplicateError(str(e)) from None
        store.forget_location(LOCAL, other.record.path_key)
        moved.append(target)
    return moved
