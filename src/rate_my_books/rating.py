"""Rate the books in a Dropbox and/or local folder, and find their genres.

`rate` lists the folders into the SQLite state file (see `state.py`), then runs the declared ingestion steps
(`steps.py`) for every book through `pipeline.run_pipeline`: everything is saved as it comes in, so an interrupted run
resumes where it stopped, a step that failed for a book runs again next time, and a book that is both in Dropbox and on
disk is handled once. Finally every rated book is exported to `ratings.json`, with its genres (`genres.py`).
"""

import json
import os
import sys
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

import dropbox  # type: ignore[import-untyped,unused-ignore]

from rate_my_books.genres import GenreMap, load_genre_map
from rate_my_books.googlebooks import GoogleBooks
from rate_my_books.importer import parse_book_file
from rate_my_books.language import book_language
from rate_my_books.metadata import BookInfo, read_book_info, read_embedded_isbn
from rate_my_books.pipeline import Step, run_pipeline
from rate_my_books.sources import list_dropbox_folder
from rate_my_books.state import FileRecord, FoundFile, LibraryStore
from rate_my_books.steps import (
    ALL_STEPS,
    GOODREADS,
    GOOGLEBOOKS,
    OPENLIBRARY,
    PREFERENCE,
    goodreads_step,
    googlebooks_step,
    openlibrary_step,
)

DROPBOX = 'dropbox'
LOCAL = 'local'
ALL_SOURCES = ALL_STEPS


@dataclass(frozen=True)
class RatedBook:
    """`rating` 0 means no source found the book. `name` is "Title - Author" (or just the title)."""

    name: str
    path: str
    rating: float
    ratings_count: int
    source: str | None = None  # where the rating comes from ('goodreads', ...); older files have none
    genres: tuple[str, ...] = ()  # most supported first; older files have none
    languages: tuple[str, ...] = ()  # of the book's files (ISO 639-1); older files have none


def dropbox_files(client: dropbox.Dropbox, folder: str) -> list[FoundFile]:
    found = []
    for entry in list_dropbox_folder(client, folder):
        book = parse_book_file(entry.path_display)
        if book is not None:
            found.append(FoundFile(entry.path_lower, entry.path_display, book.title, book.author))
    return found


def dropbox_folder_key(folder: str) -> str:
    return '/' + folder.strip('/').lower()


def local_key(path: Path) -> tuple[str, str]:
    """(path_key, path) of a local file in the state."""
    resolved = str(path.resolve())
    return os.path.normcase(resolved), resolved


def local_files(folder: Path) -> list[FoundFile]:
    found = []
    for path in sorted(p for p in folder.iterdir() if p.is_file()):
        book = parse_book_file(path.name)
        if book is not None:
            path_key, resolved = local_key(path)
            found.append(FoundFile(path_key, resolved, book.title, book.author))
    return found


def local_folder_key(folder: Path) -> str:
    return os.path.normcase(str(folder.resolve()))


def file_language(record: FileRecord) -> str | None:
    """The language of a file: confirmed by the user, else its name's tag, else detected."""
    book = parse_book_file(Path(record.path).name)
    return record.confirmed or (book.language if book else None) or record.detected or None


def detect_languages(store: LibraryStore, folder_key: str, read_info: Callable[[Path], BookInfo] | None = None) -> int:
    """Detect the language of the local files of a folder that were not looked at yet; returns how many."""
    read_info = read_info or read_book_info
    detected = 0
    for record in store.files(LOCAL, folder_key):
        if record.detected is not None:
            continue
        book = parse_book_file(Path(record.path).name)
        info = read_info(Path(record.path))
        language, by = book_language(info.text, info.language, book.title if book else '')
        store.record_detected_language(LOCAL, record.path_key, language, by)
        detected += 1
    return detected


def sync_local(store: LibraryStore, folder: Path, now: datetime) -> None:
    """Record the book files of a local folder (with their ISBN and language) in the state."""
    files = local_files(folder)
    folder_key = local_folder_key(folder)
    synced = store.sync(LOCAL, folder_key, files, now, isbn_of=lambda f: read_embedded_isbn(Path(f.path)))
    detected = detect_languages(store, folder_key)
    print(f'{folder}: {len(files)} book files, {synced.new} new, {synced.removed} gone, {detected} languages detected')


def build_steps(sources: Sequence[str], google_api_key: str | None) -> list[Step]:
    """The declared pipeline: the chosen steps, in the order they run."""
    steps = []
    for name in ALL_STEPS:
        if name not in sources:
            continue
        if name == OPENLIBRARY:
            steps.append(openlibrary_step())
        elif name == GOODREADS:
            steps.append(goodreads_step())
        elif name == GOOGLEBOOKS:
            if google_api_key:
                steps.append(googlebooks_step(GoogleBooks(google_api_key)))
            else:
                print('Leaving out Google Books: set GOOGLE_BOOKS_API_KEY to use it', file=sys.stderr)
    return steps


def book_languages(store: LibraryStore) -> dict[int, tuple[str, ...]]:
    found: dict[int, set[str]] = {}
    for record in store.files():
        if language := file_language(record):
            found.setdefault(record.book_id, set()).add(language)
    return {book_id: tuple(sorted(languages)) for book_id, languages in found.items()}


def rated_books(store: LibraryStore, genre_map: GenreMap) -> list[RatedBook]:
    tags = store.tags()
    languages = book_languages(store)
    return [
        RatedBook(
            f'{r.title} - {r.author}' if r.author else r.title,
            r.path,
            r.rating,
            r.ratings_count,
            r.rating_source,
            genre_map.classify(tags.get(r.book_id, {})),
            languages.get(r.book_id, ()),
        )
        for r in store.rated()
    ]


def rate_library(
    access_token: str | None,
    dropbox_folder: str | None,
    local_folder: Path | None,
    state_path: Path,
    limit: int | None = None,
    sources: Sequence[str] = ALL_SOURCES,
    google_api_key: str | None = None,
    genre_map: GenreMap | None = None,
) -> list[RatedBook]:
    """Sync the given folders into the state file, run the pending steps; returns every rated book."""
    genre_map = genre_map or load_genre_map()
    steps = build_steps(sources, google_api_key)
    with LibraryStore.open(state_path) as store:
        now = datetime.now(UTC)
        if dropbox_folder is not None:
            files = dropbox_files(dropbox.Dropbox(access_token), dropbox_folder)
            synced = store.sync(DROPBOX, dropbox_folder_key(dropbox_folder), files, now)
            print(f'Dropbox {dropbox_folder}: {len(files)} book files, {synced.new} new, {synced.removed} gone')
        if local_folder is not None:
            sync_local(store, local_folder, now)
        summary = run_pipeline(store, steps, limit=limit, preference=PREFERENCE, genres_of=genre_map.classify)
        print(
            f'Rated {summary.rated}, updated {summary.updated}, merged {summary.merged}, '
            f'{summary.failed} failed requests'
        )
        return rated_books(store, genre_map)


def save_ratings(books: list[RatedBook], path: Path) -> None:
    path.write_text(json.dumps([asdict(b) for b in books]), encoding='utf-8')


def load_ratings(path: Path) -> list[RatedBook]:
    return [
        RatedBook(
            item['name'],
            item['path'],
            item['rating'],
            item['ratings_count'],
            item.get('source'),
            tuple(item.get('genres') or ()),
            tuple(item.get('languages') or ()),
        )
        for item in json.loads(path.read_text(encoding='utf-8'))
    ]
