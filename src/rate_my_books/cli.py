"""Rate a Dropbox library and get book recommendations from an Obsidian read-list.

rate-my-books rate --path /books --ratings ratings.json   # needs ACCESS_TOKEN (Dropbox)
rate-my-books rate --local-path ~/Books                   # a local folder, alone or with --path
rate-my-books view --ratings ratings.json                 # library ranked by rating (Bayesian average)
rate-my-books view --genre 'science fiction'             # only one genre
rate-my-books genres                                      # books per genre, and tags no genre covers yet
rate-my-books taste                                       # best fits for your overall taste
rate-my-books next                                        # builds on what you read recently
rate-my-books add --title ... --author ... --rating 4     # record a finished book
rate-my-books import --path /books/Read --dry-run         # read-list notes from a Dropbox folder
rate-my-books normalize --local-path ~/Books             # rename to "Author - Title [en].mobi" (--apply to do it)
rate-my-books check --local-path ~/Books                 # file names, languages and state agree? fix them
rate-my-books duplicates --local-path ~/Books            # compare the text of copies of one book, keep one
"""

import argparse
import io
import sys
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, date, datetime
from pathlib import Path

from rate_my_books import goodreads
from rate_my_books.consistency import QUIT, SKIP, Issue, check_files
from rate_my_books.duplicates import DUPLICATES_FOLDER, DuplicateError, Group, candidates, keep_only, load_group, split
from rate_my_books.genres import DEFAULT_MAP_PATH, GenreMap, load_genre_map
from rate_my_books.importer import import_books, list_books
from rate_my_books.language import language_code
from rate_my_books.model import Mode, Params, Pick
from rate_my_books.naming import Rename, apply_renames, plan_renames
from rate_my_books.rating import (
    LOCAL,
    load_ratings,
    local_folder_key,
    local_key,
    rate_library,
    save_ratings,
    sync_local,
)
from rate_my_books.readlist import add_entry
from rate_my_books.service import recommend_books
from rate_my_books.settings import Settings, SettingsError
from rate_my_books.state import DEFAULT_STATE_PATH, LibraryStore, StateError
from rate_my_books.steps import ALL_STEPS, GOOGLEBOOKS
from rate_my_books.viewer import PRIOR_WEIGHT, ranked


def _print_picks(heading: str, picks: list[Pick]) -> None:
    print(f'\n{heading}')
    if not picks:
        print('  (none)')
    for i, pick in enumerate(picks, 1):
        b = pick.book
        rating = f' - {b.rating:.2f}' if b.rating else ''
        print(f'{i:2d}. {b.title}{f" ({b.author})" if b.author else ""}{rating}')
        if pick.reasons:
            print(f'      {"; ".join(pick.reasons)}')


def _sources(raw: str) -> tuple[str, ...]:
    names = tuple(dict.fromkeys(n.strip().lower() for n in raw.split(',') if n.strip()))
    unknown = [n for n in names if n not in ALL_STEPS]
    if unknown or not names:
        raise argparse.ArgumentTypeError(f'choose from {", ".join(ALL_STEPS)}')
    return names


def _language(raw: str) -> str:
    code = language_code(raw)
    if code is None:
        raise argparse.ArgumentTypeError('a language code such as en or ro')
    return code


_GENRE_MAP_HELP = f'extra genre patterns, {{"genre": ["pattern", ...]}} (default: {DEFAULT_MAP_PATH} if present)'


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='rate-my-books', description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        '--env-file',
        type=Path,
        help='read ACCESS_TOKEN, GOOGLE_BOOKS_API_KEY and READLIST_DIR from this file (default: .env if present); '
        'values like op://vault/item/field are read from 1Password',
    )
    sub = parser.add_subparsers(dest='command', required=True)

    rate = sub.add_parser('rate', help='look up ratings for the books in a Dropbox and/or local folder')
    rate.add_argument('--path', help='Dropbox folder with the books')
    rate.add_argument('--local-path', type=Path, help='local folder with the books')
    rate.add_argument('--ratings', type=Path, default=Path('ratings.json'), help='where to store the ratings')
    rate.add_argument('--limit', type=int, help='only rate this many of the not yet rated books')
    rate.add_argument(
        '--state',
        type=Path,
        default=DEFAULT_STATE_PATH,
        help='SQLite file with per-book progress; books rated in an earlier run are skipped',
    )
    rate.add_argument(
        '--sources',
        type=_sources,
        default=ALL_STEPS,
        help=f'comma-separated ingestion steps (default: {",".join(ALL_STEPS)}); openlibrary also finds copies of '
        'one book filed under different names and gives subjects, googlebooks needs GOOGLE_BOOKS_API_KEY',
    )
    rate.add_argument('--genre-map', type=Path, help=_GENRE_MAP_HELP)

    view = sub.add_parser('view', help='print the rated library, best first')
    view.add_argument('--ratings', type=Path, default=Path('ratings.json'))
    view.add_argument(
        '--prior-weight',
        type=float,
        default=PRIOR_WEIGHT,
        help=f'how many ratings a book needs before its own rating outweighs the library mean (default {PRIOR_WEIGHT})',
    )
    view.add_argument('--genre', help="only books of this genre (a part is enough: 'science' finds science fiction)")
    view.add_argument('--language', help='only books with a file in this language (en, ro, ...)')

    genres = sub.add_parser('genres', help='books per genre, and the most common tags that map to no genre')
    genres.add_argument('--state', type=Path, default=DEFAULT_STATE_PATH, help='the state file `rate` writes')
    genres.add_argument('--genre-map', type=Path, help=_GENRE_MAP_HELP)
    genres.add_argument('--top', type=int, default=30, help='how many unmapped tags to list (default 30)')

    for mode in Mode:
        p = sub.add_parser(mode.value, help=f'recommend ({mode.value} mode)')
        p.add_argument(
            '--readlist-dir',
            help='Obsidian directory with one note per read book (or set READLIST_DIR)',
        )
        p.add_argument('--ratings', type=Path, default=Path('ratings.json'), help='output of `rate` for the library')
        p.add_argument('--cache', type=Path, default=Path('.cache/openlibrary.json'))
        p.add_argument('--library-picks', type=int, default=5)
        p.add_argument('--outside-picks', type=int, default=2)
        p.add_argument(
            '--half-life',
            type=float,
            default=Params.half_life_days,
            help='days after which a read counts half as much (next mode)',
        )

    add = sub.add_parser('add', help='record a book you finished in the read-list')
    add.add_argument('--readlist-dir')
    add.add_argument('--title', required=True)
    add.add_argument('--author')
    add.add_argument('--rating', type=float)
    add.add_argument('--date', type=date.fromisoformat, help='YYYY-MM-DD, defaults to today')

    imp = sub.add_parser('import', help='write read-list notes (title, author, Dropbox path) for a Dropbox folder')
    imp.add_argument('--path', required=True, help='Dropbox folder with the books you read')
    imp.add_argument('--readlist-dir')
    imp.add_argument('--dry-run', action='store_true', help='print what would be written, write nothing')

    norm = sub.add_parser(
        'normalize',
        help='rename the book files of a local folder to "Author - Title [lang].ext" (prints the plan unless --apply)',
    )
    norm.add_argument('--local-path', type=Path, required=True, help='local folder with the books')
    norm.add_argument('--apply', action='store_true', help='rename the files (default: only print what would change)')
    norm.add_argument(
        '--default-language',
        type=_language,
        help='language for books whose language cannot be told from their text, metadata or title',
    )
    norm.add_argument(
        '--lookup',
        action='store_true',
        help='correct misspelled titles from Goodreads (one or two requests per book not yet normalized)',
    )
    norm.add_argument(
        '--state', type=Path, default=DEFAULT_STATE_PATH, help='the state file `rate` writes; follows the renames'
    )

    check = sub.add_parser(
        'check',
        help='check that file names, their [xx] languages and the state agree, and fix what you confirm',
    )
    check.add_argument('--local-path', type=Path, required=True, help='local folder with the books')
    check.add_argument('--state', type=Path, default=DEFAULT_STATE_PATH, help='the state file `rate` writes')
    check.add_argument('--report', action='store_true', help='only list the problems, ask nothing')

    dup = sub.add_parser(
        'duplicates',
        help='compare the text of the files held as one book in one language; keep one copy or split them apart',
    )
    dup.add_argument('--local-path', type=Path, required=True, help='local folder with the books')
    dup.add_argument('--state', type=Path, default=DEFAULT_STATE_PATH, help='the state file `rate` writes')
    dup.add_argument('--report', action='store_true', help='only compare, ask nothing')
    return parser


def _normalize(folder: Path, apply: bool, default_language: str | None, lookup: bool, state: Path) -> int:
    if not folder.is_dir():
        print(f'Local folder does not exist: {folder}', file=sys.stderr)
        return 1
    renames: list[Rename] = []
    for rename in plan_renames(folder, default_language=default_language, search=goodreads.search if lookup else None):
        renames.append(rename)
        notes = f'  ({"; ".join(rename.notes)})' if rename.notes else ''
        if rename.target is None:
            print(f'!  {rename.source.name}{notes}')
        elif rename.changes:
            print(f'   {rename.source.name}\n-> {rename.target.name}{notes}')
    changing = [r for r in renames if r.changes]
    skipped = sum(r.target is None for r in renames)
    print(
        f'{len(changing)} to rename, {len(renames) - len(changing) - skipped} already named so, '
        f'{skipped} left alone (! lines)'
    )
    if not apply:
        if changing:
            print('Nothing renamed: pass --apply to rename')
        return 0
    failed = apply_renames(changing)
    for rename, why in failed:
        print(f'Could not rename {rename.source.name}: {why}', file=sys.stderr)
    print(f'Renamed {len(changing) - len(failed)} files')
    if state.is_file():  # keep each file's book, language and answers under its new name
        not_renamed = {r.source for r, _ in failed}
        with LibraryStore.open(state) as store:
            for rename in changing:
                if rename.target is not None and rename.source not in not_renamed:
                    old_key, _ = local_key(rename.source)
                    store.move_location(LOCAL, old_key, *local_key(rename.target))
    return 1 if failed else 0


def _print_issue(issue: Issue) -> None:
    print(f'\n{issue.record.path}\n  {issue.kind}: {issue.problem}')


def _ask(issue: Issue) -> str:
    for choice in issue.choices:
        print(f'    {choice.key}) {choice.label}')
    print(f'    {SKIP}) skip   {QUIT}) quit   (add * to answer the same for every later {issue.kind} problem: 1*)')
    keys = {c.key for c in issue.choices} | {SKIP}
    while True:
        try:
            answer = input('  > ').strip().lower()
        except EOFError:
            return QUIT
        if answer == QUIT or answer.rstrip('*') in keys:
            return answer


def _choose(options: dict[str, str]) -> str:
    for key, label in options.items():
        print(f'    {key}) {label}')
    print(f'    {SKIP}) skip   {QUIT}) quit')
    while True:
        try:
            answer = input('  > ').strip().lower()
        except EOFError:
            return QUIT
        if answer in options or answer in (SKIP, QUIT):
            return answer


def _print_group(group: Group) -> dict[int, str]:
    labels = {id(c): chr(ord('a') + i) for i, c in enumerate(group.copies)}
    print(f'\n{len(group.copies)} files held as one book, in [{group.language or "?"}]')
    for copy in group.copies:
        print(f'  {labels[id(copy)].upper()}  {copy.path.name}\n       {copy.describe()}')
    for cmp in group.comparisons:
        a, b = labels[id(cmp.a)].upper(), labels[id(cmp.b)].upper()
        print(f'  {a}-{b}: {cmp.verdict.replace("the first", a).replace("the second", b)}')
        if not cmp.different:
            for side, samples in ((a, cmp.only_in_a), (b, cmp.only_in_b)):
                for sample in samples:
                    print(f'       only in {side}: {sample}')
    return labels


def _duplicates(folder: Path, state: Path, report_only: bool) -> int:
    if not folder.is_dir():
        print(f'Local folder does not exist: {folder}', file=sys.stderr)
        return 1
    interactive = not report_only and sys.stdin.isatty()
    found = split_off = moved = 0
    with LibraryStore.open(state) as store:
        sync_local(store, folder, datetime.now(UTC))
        for records in candidates(store, local_folder_key(folder)):
            group = load_group(records)
            labels = _print_group(group)
            found += 1
            if not interactive:
                continue
            answers = []
            if group.splittable:
                answers.append(_choose({'1': 'they are different books: split them apart in the state'}))
                if answers[-1] == '1':
                    split_off += split(store, group)
            for cluster in (c for c in group.clusters if len(c) > 1):
                if QUIT in answers:
                    break
                names = ', '.join(labels[id(c)].upper() for c in cluster)
                print(f'  {names} are one text: keep which? (the others go to {DUPLICATES_FOLDER}/)')
                answers.append(_choose({labels[id(c)]: f'keep {labels[id(c)].upper()}' for c in cluster}))
                keep = next((c for c in cluster if labels[id(c)] == answers[-1]), None)
                try:
                    moved += len(keep_only(store, keep, cluster)) if keep else 0
                except DuplicateError as e:
                    print(f'  could not do it: {e}', file=sys.stderr)
            if QUIT in answers:
                break
    print(f'\n{found} books with more than one file in one language: {split_off} split off, {moved} moved aside')
    if not interactive and found:
        print('Run it in a terminal without --report to keep one copy or split them')
    return 0


def _check(folder: Path, state: Path, report_only: bool) -> int:
    if not folder.is_dir():
        print(f'Local folder does not exist: {folder}', file=sys.stderr)
        return 1
    interactive = not report_only and sys.stdin.isatty()
    with LibraryStore.open(state) as store:
        sync_local(store, folder, datetime.now(UTC))
        summary = check_files(
            store,
            store.files(LOCAL, local_folder_key(folder)),
            report=_print_issue,
            ask=_ask if interactive else None,
            on_error=lambda issue, why: print(f'  could not do it: {why}', file=sys.stderr),
        )
    print(
        f'\n{summary.problems} problems, {summary.fixed} fixed, {summary.skipped} skipped, {summary.failed} failed'
        + (' (stopped)' if summary.stopped else '')
    )
    if not interactive and summary.problems:
        print('Run it in a terminal without --report to fix them')
        return 1
    return 0


def _print_genres(state: Path, genre_map: GenreMap, top: int) -> int:
    if not state.is_file():
        print(f'No state file at {state}: run `rate` first', file=sys.stderr)
        return 1
    with LibraryStore.open(state) as store:
        books = store.books_with_files()
        tags = {book_id: by_source for book_id, by_source in store.tags().items() if book_id in books}
    counts: Counter[str] = Counter()
    for book_id in books:
        counts.update(genre_map.classify(tags.get(book_id, {})) or ['(no genre)'])
    print(f'{len(books)} books, {len(tags)} with tags')
    for genre, count in counts.most_common():
        print(f'{count:5d}  {genre}')
    unmapped = genre_map.unmapped(tags).most_common(top)
    if unmapped:
        print()
        print(f'Most common tags that map to no genre (add patterns to {DEFAULT_MAP_PATH} or genres.py):')
        for tag, count in unmapped:
            print(f'{count:5d}  {tag}')
    return 0


def _readlist_dir(raw: str | None) -> Path | None:
    if not raw:
        print('No read-list directory: pass --readlist-dir or set READLIST_DIR', file=sys.stderr)
        return None
    directory = Path(raw).expanduser()
    if not directory.is_dir():
        print(f'Read-list directory does not exist: {directory}', file=sys.stderr)
        return None
    return directory


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors='replace')  # titles with accents on a console that cannot show them
    args = _build_parser().parse_args(argv)
    try:
        return _run(args, Settings.load(args.env_file))
    except SettingsError as e:
        print(e, file=sys.stderr)
        return 1


def _run(args: argparse.Namespace, settings: Settings) -> int:
    if args.command == 'rate':
        if args.path is None and args.local_path is None:
            print('Pass --path (Dropbox folder) and/or --local-path (local folder)', file=sys.stderr)
            return 1
        local_path = args.local_path.expanduser() if args.local_path else None
        if local_path is not None and not local_path.is_dir():
            print(f'Local folder does not exist: {local_path}', file=sys.stderr)
            return 1
        token = None
        if args.path is not None:
            token = settings.get('ACCESS_TOKEN')
            if not token:
                print('No ACCESS_TOKEN specified: set it in the environment or .env', file=sys.stderr)
                return 1
        try:
            genre_map = load_genre_map(args.genre_map)
            google_key = settings.get('GOOGLE_BOOKS_API_KEY') if GOOGLEBOOKS in args.sources else None
            books = rate_library(
                token, args.path, local_path, args.state, args.limit, args.sources, google_key, genre_map=genre_map
            )
        except (StateError, ValueError) as e:
            print(e, file=sys.stderr)
            return 1
        save_ratings(books, args.ratings)
        print(f'Stored {len(books)} ratings at {args.ratings}')
        return 0

    if args.command == 'view':
        shown = ranked(load_ratings(args.ratings), args.prior_weight, genre=args.genre, language=args.language)
        for i, entry in enumerate(shown, 1):
            book = entry.book
            source = f', {book.source}' if book.source else ''
            genres = f'  [{", ".join(book.genres)}]' if book.genres else ''
            languages = f' {{{", ".join(book.languages)}}}' if book.languages else ''
            line = (
                f'{i:3d}. {entry.score:.2f}  {book.name}{languages}  '
                f'({book.rating:.2f} from {book.ratings_count}{source})'
            )
            print(line + genres)
        return 0

    if args.command == 'normalize':
        return _normalize(args.local_path.expanduser(), args.apply, args.default_language, args.lookup, args.state)

    if args.command == 'duplicates':
        try:
            return _duplicates(args.local_path.expanduser(), args.state, args.report)
        except StateError as e:
            print(e, file=sys.stderr)
            return 1

    if args.command == 'check':
        try:
            return _check(args.local_path.expanduser(), args.state, args.report)
        except StateError as e:
            print(e, file=sys.stderr)
            return 1

    if args.command == 'genres':
        try:
            return _print_genres(args.state, load_genre_map(args.genre_map), args.top)
        except (StateError, ValueError) as e:
            print(e, file=sys.stderr)
            return 1

    readlist_dir = _readlist_dir(args.readlist_dir or settings.get('READLIST_DIR'))
    if readlist_dir is None:
        return 1

    if args.command == 'import':
        token = settings.get('ACCESS_TOKEN')
        if not token:
            print('No ACCESS_TOKEN specified: set it in the environment or .env', file=sys.stderr)
            return 1
        results = import_books(readlist_dir, list_books(token, args.path), args.dry_run)
        for imported, is_new in results:
            author = f' ({imported.author})' if imported.author else ''
            print(f'{"+" if is_new else "="} {imported.title}{author}  <- {imported.dropbox_path}')
        added = sum(is_new for _, is_new in results)
        verb = 'Would add' if args.dry_run else 'Added'
        print(f'{verb} {added} notes, {len(results) - added} already listed (= lines)')
        return 0

    if args.command == 'add':
        print(f'Read-list entry: {add_entry(readlist_dir, args.title, args.author, args.rating, args.date)}')
        return 0

    try:
        result = recommend_books(
            mode=Mode(args.command),
            readlist_dir=readlist_dir,
            ratings_path=args.ratings,
            cache_path=args.cache,
            library_picks=args.library_picks,
            outside_picks=args.outside_picks,
            today=date.today(),
            params=Params(half_life_days=args.half_life),
        )
    except ValueError as e:
        print(e, file=sys.stderr)
        return 1
    print(
        f'{result.reads} books read, {result.library_size} in library '
        f'({result.library_without_subjects} without subject data)'
    )
    _print_picks('From your library', result.library)
    _print_picks('From outside', result.outside)
    return 0


if __name__ == '__main__':
    sys.exit(main())
