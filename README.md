# rate-my-books
Rates the books in a Dropbox and/or local folder (Goodreads, Open Library, Google Books) and recommends what to read next, based on the
books you have read.

## setup
Uses [uv](https://docs.astral.sh/uv/) and Python 3.12+ (`uv python install 3.12` if you do not have it).
`.python-version` pins 3.12, because a newer Python may lack prebuilt wheels (pyyaml) and need a C compiler.

```
uv sync
uv run rate-my-books --help
```

You also need a Dropbox app access token for the `rate` command, and a read-list directory (below).

## configuration
`ACCESS_TOKEN` (Dropbox, for `rate`) and `READLIST_DIR` (for `taste`, `next` and `add`) can be set in the environment
or in a `.env` file in the working directory (see `.env.example`; `--env-file PATH` before the command picks another):

```
ACCESS_TOKEN=op://Private/Dropbox/token
READLIST_DIR=~/path/to/vault/books
```
A value starting with `op://` is read from 1Password with the [`op` CLI](https://developer.1password.com/docs/cli/)
(`op read`), and only for the commands that need it. The real environment wins over `.env`, and command-line flags win
over both.

## 1. rate the library
```
ACCESS_TOKEN=<dropbox token> uv run rate-my-books rate --path <path_in_dropbox>
uv run rate-my-books rate --local-path ~/Books               # no token needed
uv run rate-my-books rate --path /Books --local-path ~/Books  # both in one run
```

Goes over the book files (`.mobi`, `.epub`, `.azw3`, `.pdf`) directly in the Dropbox and/or local folder, looks up
each book's average rating and rating count, and stores them in `ratings.json` (`rating` 0 = no source found it).
The file is generated and not committed, so run this before `view`, `taste` or `next`.
`uv run rate-my-books view --ratings ratings.json` prints them ranked by a Bayesian average: each rating is pulled
toward the library's mean by `--prior-weight` (default 100) virtual ratings, so 4.8 from 12 people does not beat
4.3 from 50,000, while the number of ratings stops mattering once it is large. The score stays on the 0-5 scale.
Each line ends with the book's genres; `view --genre adventure` shows one genre (a part of the name is enough).
The languages of the book's files follow its name (`{en, ro}`); `view --language ro` shows the books you have in one.

State lives in a SQLite file (`--state`, default `.cache/state.sqlite`), organized around *books* rather than files:

- **Locations.** Every file is a location (`dropbox` or `local`) of a book. A new file is matched to a known book by
  its ISBN, then by normalized title and author, then by a close title (with the same numbers, so volume 2 is not
  volume 3, and a compatible author). A book in Dropbox and on disk is therefore rated once. Files that disappear
  from a listed folder are forgotten; the book keeps its rating.
- **Identifiers.** The ISBN embedded in local `.epub`, `.mobi` and `.azw3` files is read once per file (Dropbox
  files would have to be downloaded, so they are not). Each book is also looked up on Open Library for its *work*
  id, which all editions and translations share; two books that turn out to be the same work are merged.
- **Ratings.** Three sources, chosen with `--sources` (default `openlibrary,goodreads,googlebooks`):
  - `openlibrary`: the rating comes with the work lookup above, at no extra request; rating counts are small.
  - `goodreads`: the JSON autocomplete endpoint behind the site's search box (Goodreads has had no API since 2020,
    and its search and book pages answer scripts with a bot challenge). Unofficial, so it may stop working.
  - `googlebooks`: needs `GOOGLE_BOOKS_API_KEY` (a free key from the Google Cloud console, Books API), in the
    environment or `.env`; the keyless quota is shared by everyone and usually used up. Left out without a key.

  Each source is searched by ISBN when one is known (an exact edition), then by title and author; a hit only counts
  when its title (and author, when both are known) matches, so a missed book is preferred over a wrong rating.
  Every source's answer is stored, and the book takes the rating with the most ratings.
- **Genres.** Open Library subjects (for a book it does not know, the subjects common across the author's works) and
  Google Books categories are stored as raw tags per source. `genres.py` maps them onto about 20 genres (science
  fiction, fantasy, adventure, travel, historical, crime & mystery, ...) when `ratings.json` is written, so changing
  the mapping needs no new lookups: run `rate` again (nothing is fetched for books already done). Sources word things
  differently, so the table is kept by hand: `uv run rate-my-books genres` shows how many books each genre has and
  the most common tags that map to nothing yet. Add patterns to `genres.py`, or to a `genre-map.json` next to where
  you run it (`{"classics": ["romanian literature"], "cooking": ["cookery"]}`, extra patterns per genre, a new name
  adds a genre).
- **Volumes.** Matching by close title needs the same numbers, Roman ones included (`vol II` is not `vol III`).
  When names still mislead it, `duplicates` finds it from the text.
- **Languages.** A language belongs to a file, not a book: the same book can be there in English and in Romanian
  (they are one book once Open Library finds them to be one work). The language of each local file is detected once
  from its text (else its metadata, else its title) and kept with the file. A file's language is the one you
  confirmed with `check`, else the `[xx]` tag in its name, else the detected one.
- **Steps.** Each source is a small step function (`steps.py`) that takes a book and returns a rating, raw tags and
  an Open Library work id; `pipeline.py` runs the declared steps for every book and owns saving, resuming, failures
  and merging, so a step can be tested on its own.
- **Resumable.** A book gets a `rating_extracted` timestamp once every step answered (found or not). The next run
  only runs the steps that have not answered for a book yet, so books that have a timestamp are skipped, except for
  a step added later (after upgrading, Open Library runs once more for every book to collect subjects; the other
  sources are not asked again). A failed request (network error, throttling, a bot challenge) leaves that step
  pending for the book. A step that fails 5 times in a row is left out for the rest of the run, and the run stops
  when all of them are. Progress is saved per book, so Ctrl+C keeps what was done. `ratings.json` only lists books with a timestamp. `--limit N` handles at most N pending books, so
  `rate --limit 50` can be run repeatedly.

### normalize file names
```
uv run rate-my-books normalize --local-path ~/Books           # prints the plan, renames nothing
uv run rate-my-books normalize --local-path ~/Books --apply   # renames
```
Renames the book files of a local folder (a Dropbox-synced one renames them in Dropbox too) to
`Author - Title [lang].ext`, e.g. `Garadina din Rama - Arthur C. Clarke;Gentry Lee.mobi` becomes
`Arthur C. Clarke & Gentry Lee - Garadina din Rama [ro].mobi`.

- **Title and author** come from the file name, tidied (underscores, `2- X`, ALL CAPS, `;` between authors). The
  title embedded in the file wins when it is the full version of a name that was cut off, or the same title with
  accents; when it says something else, the plan only shows it. A file name without an author (`pg2356.mobi`) takes
  title and author from the metadata. `--lookup` also corrects close misspellings (`Garadina` -> `Grădina`) from
  Goodreads, for a book by the same author with the same numbers (one or two requests per book, about a second each).
- **Language** (ISO 639-1) is detected from the book's own text (EPUB, MOBI and AZW3; en, ro, fr, es, de, it), else
  taken from its metadata, else guessed from the title, else `--default-language`. A file whose language stays
  unknown (a PDF has no text to read) is left alone and listed with `!`: rename it by hand or pass
  `--default-language`.

The language tag marks the new order, so `rate` and `import` read `Author - Title [xx]` author first and every
other name title first. Files already named this way are not read again, a name another file has is never taken,
and `rate` matches the renamed files to the books it already rated (with `--state`, default the state file, the
renamed files keep their detected and confirmed languages). Notes in the read-list keep their old `dropbox_path`.

### check names and languages
```
uv run rate-my-books check --local-path ~/Books            # asks what to do about each problem
uv run rate-my-books check --local-path ~/Books --report   # only lists them (exits 1 when there are any)
```
Syncs the folder into the state like `rate` (no network), detects the languages not detected yet, then looks for two
problems per file:

- **language**: the `[xx]` in the name is not the language detected for the file (or one you confirmed before).
  Answer `1` to keep the name (the tag is right; this is remembered and wins over detection) or `2` to rename the
  file to the detected language.
- **name**: the file is not named as `normalize` would name it. Answer `1` to rename it, or `2` to keep the
  current name (remembered, so it is not reported again).

`s` skips a problem, `q` stops. A `*` after the answer (`1*`) gives the same answer to every later problem of that
kind. Renames never overwrite a file, and the state follows them.

### compare duplicates
```
uv run rate-my-books duplicates --local-path ~/Books            # asks what to keep
uv run rate-my-books duplicates --local-path ~/Books --report   # only compares
```
For every book the state holds more than one file of in one language, reads the files' whole text (MOBI/AZW3
text records, EPUB documents; not PDF), ignores case, accents and punctuation, and compares the 5-word passages each
pair shares. Each copy is listed with its size, word count, the program that made it, its date and publisher; each
pair gets a verdict, with a few passages only one of them has:

- **the same text**, word for word or with small edits (90%+ shared: another proofreading or conversion; the
  passages show which copy has the OCR errors);
- **one is part of the other** (cut short, or a collection);
- **different books** (almost nothing shared): the state matched them by name only, like `Hippias maior` and
  `Hippias minor`. Answer `1` to split them into separate books (`rate` rates the new ones).

For copies of one text, pick the copy to keep (`a`, `b`, ...): the others are moved to a `duplicates` folder next to
them (not deleted) and forgotten by the state. A size difference alone says little: the same text converted by
another program or at another time is another size.

## 2. keep a read-list
One markdown note per book, anywhere under an Obsidian directory. A note is a book when its frontmatter has a `title`:

```
---
title: The Aleph
author: Jorge Luis Borges
rating: 5               # 1-5, optional
read_date: 2026-10-01   # optional, used by `next`
dropbox_path: /books/Read/The Aleph - Jorge Luis Borges.mobi   # optional, set by `import`
---
```

Add a book from the command line (does nothing if it is already listed):
`uv run rate-my-books add --title "The Aleph" --author "Jorge Luis Borges" --rating 5`

Or import the books you already read from a Dropbox folder (`ACCESS_TOKEN` needed):
`uv run rate-my-books import --path /books/Read --dry-run` prints what it would write; drop `--dry-run` to write it.
Each `Title - Author.mobi` file becomes a note with a normalized `title` and `author` plus its `dropbox_path`
(`Title_Surname_Name.pdf` works too; `.mobi`, `.epub`, `.azw3` and `.pdf` are imported). Notes get no `rating` and
no `read_date`, because Dropbox knows neither: add them by hand so `taste` and `next` can use them. Books already in
the read-list (same Dropbox file, or same title and author) are skipped, so it is safe to re-run.

## 3. get recommendations
```
export READLIST_DIR=~/path/to/vault/books
uv run rate-my-books taste   # best fits for your overall taste
uv run rate-my-books next    # builds on what you read recently
```
Each prints 5 picks from your library (books you have not read) and 2 from outside it, with the reasons.
`--library-picks`, `--outside-picks` and `--half-life` (days until a read counts half as much in `next`) adjust it.
`--ratings` and `--cache` default to `ratings.json` and `.cache/openlibrary.json` in the working directory.

* Subjects come from [Open Library](https://openlibrary.org/dev/docs/api/search) and are cached
  (the first run over a large library takes a while). When Open Library does not know a title
  (typically translations) the author's most common subjects are used instead.
* `taste` weights every read by how much you liked it (3 stars is neutral, below pushes away).
  `next` also decays older reads and prefers *adjacent* books: close to your recent reads but adding subjects
  they do not have. The weights live in `Params` in `src/rate_my_books/model.py`.

## development
```
uv run pytest
uv run mypy            # strict, covers src and tests
uv run ruff check . && uv run ruff format --check .
```
Code is in `src/rate_my_books/`, tests in `tests/`.

## agents
`AGENTS.md` has the conventions for coding agents. Skills for setting up and running the commands are in
`.agents/skills/` (`.claude/skills` links to it).

## other
`indexing/` is a Kotlin (Gradle) module that indexes books into Elasticsearch; `docker-compose.yaml`
starts Elasticsearch and Kibana for it.
