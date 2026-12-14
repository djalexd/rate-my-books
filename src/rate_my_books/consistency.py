"""`check`: do the book files of a local folder, their names and the state agree? Fix what the user confirms.

Two problems are looked for, file by file:

- **language**: the `[xx]` tag in the file name is not the language the state has for the file (the one detected
  from its text, metadata or title, or one the user confirmed earlier).
- **name**: the file is not named as `normalize` would name it (`Author - Title [xx].ext`, tidied).

Each problem comes with choices. Picking one renames the file (the state follows it, so nothing is detected or rated
again) and/or records the answer in the state: a confirmed language wins over detection, and a kept name is not
reported again. With no one to ask, problems are only reported.
"""

import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from pathlib import Path

from rate_my_books.importer import parse_book_file
from rate_my_books.metadata import BookInfo
from rate_my_books.naming import plan_rename
from rate_my_books.rating import file_language, local_key
from rate_my_books.state import FileRecord, LibraryStore

LANGUAGE = 'language'
NAME = 'name'
SKIP, QUIT = 's', 'q'
_TAG = re.compile(r'\[[a-z]{2}\](?=\.[^.]+$)')


@dataclass(frozen=True)
class Choice:
    key: str
    label: str
    rename_to: Path | None = None
    confirm_language: str | None = None
    keep_name: bool = False


@dataclass(frozen=True)
class Issue:
    kind: str  # LANGUAGE or NAME
    record: FileRecord
    problem: str
    choices: tuple[Choice, ...]


@dataclass
class CheckSummary:
    problems: int = 0
    fixed: int = 0
    skipped: int = 0
    failed: int = 0
    stopped: bool = False  # the user quit


class CheckError(Exception):
    """A choice could not be carried out (the new name is taken, the rename failed)."""


def language_issue(record: FileRecord) -> Issue | None:
    path = Path(record.path)
    book = parse_book_file(path.name)
    tag = book.language if book else None
    known = record.confirmed or record.detected or None
    if not tag or not known or tag == known:
        return None
    said = 'you confirmed' if record.confirmed else f'detected from its {record.detected_by}'
    renamed = path.with_name(_TAG.sub(f'[{known}]', path.name))
    return Issue(
        LANGUAGE,
        record,
        f'the file name says [{tag}], {said}: [{known}]',
        (
            Choice('1', f'[{tag}] is right: keep the name', confirm_language=tag),
            Choice('2', f'[{known}] is right: rename to "{renamed.name}"', rename_to=renamed, confirm_language=known),
        ),
    )


def name_issue(record: FileRecord, read_info: Callable[[Path], BookInfo] | None = None) -> Issue | None:
    path = Path(record.path)
    if record.confirmed_name == path.name:
        return None
    rename = plan_rename(path, language=file_language(record), read_info=read_info)
    if rename.target is None or not rename.changes:
        return None  # nothing to propose (e.g. no language known): `normalize` lists these
    notes = f' ({"; ".join(rename.notes)})' if rename.notes else ''
    return Issue(
        NAME,
        record,
        f'`normalize` would name it "{rename.target.name}"{notes}',
        (
            Choice('1', f'rename to "{rename.target.name}"', rename_to=rename.target),
            Choice('2', 'the current name is right: keep it', keep_name=True),
        ),
    )


def resolve(store: LibraryStore, issue: Issue, choice: Choice) -> FileRecord:
    """Carry out a choice; returns the file's record as it is now. Raises CheckError."""
    record = issue.record
    if choice.rename_to is not None:
        source, target = Path(record.path), choice.rename_to
        if target.exists() and not os.path.samefile(source, target):
            raise CheckError(f'{target.name} already exists')
        try:
            source.rename(target)
        except OSError as e:
            raise CheckError(str(e)) from None
        path_key, path = local_key(target)
        store.move_location(record.source, record.path_key, path_key, path)
        record = replace(record, path_key=path_key, path=path)
    if choice.confirm_language:
        store.confirm_language(record.source, record.path_key, choice.confirm_language)
        record = replace(record, confirmed=choice.confirm_language)
    if choice.keep_name:
        name = Path(record.path).name
        store.confirm_name(record.source, record.path_key, name)
        record = replace(record, confirmed_name=name)
    return record


Ask = Callable[[Issue], str]  # a choice's key, optionally with '*' (the same for every later problem of its kind)


def check_files(
    store: LibraryStore,
    records: Iterable[FileRecord],
    report: Callable[[Issue], None],
    ask: Ask | None = None,
    read_info: Callable[[Path], BookInfo] | None = None,
    on_error: Callable[[Issue, str], None] = lambda issue, why: None,
) -> CheckSummary:
    """Look for problems file by file; `report` shows each, `ask` (when given) picks what to do about it."""
    summary = CheckSummary()
    always: dict[str, str] = {}  # kind -> the key answered with '*'
    for record in records:
        if not os.path.exists(record.path):
            continue  # gone since the folder was listed
        for find in (language_issue, lambda r: name_issue(r, read_info)):
            issue = find(record)
            if issue is None:
                continue
            summary.problems += 1
            report(issue)
            if ask is None:
                continue
            answer = always.get(issue.kind) or ask(issue).strip().lower()
            if answer == QUIT:
                summary.stopped = True
                return summary
            if answer.endswith('*'):
                answer = always[issue.kind] = answer.rstrip('*')
            choice = next((c for c in issue.choices if c.key == answer), None)
            if choice is None:
                summary.skipped += 1
                continue
            try:
                record = resolve(store, issue, choice)
            except CheckError as e:
                summary.failed += 1
                on_error(issue, str(e))
                continue
            summary.fixed += 1
    return summary
