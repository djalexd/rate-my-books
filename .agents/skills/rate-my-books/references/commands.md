# Command reference

Matches `uv run rate-my-books <command> --help`.

## rate
`--path PATH` (Dropbox folder, needs `ACCESS_TOKEN`) and/or `--local-path LOCAL_PATH` (local folder; at least one
is required) · `--ratings RATINGS` (default `ratings.json`) · `--limit LIMIT` (only handle this many of the pending
books) · `--state STATE` (default `.cache/state.sqlite`) · `--sources` (default `openlibrary,goodreads,googlebooks`;
`googlebooks` needs `GOOGLE_BOOKS_API_KEY`, else it is left out) · `--genre-map PATH` (extra genre patterns,
default `genre-map.json` if present).
State is per book: a Dropbox and a local copy of one book (matched by ISBN, title/author, or Open Library work) are
rated once. Every source's answer is stored and the book takes the rating with the most ratings. Resumable: books
with a `rating_extracted` timestamp are skipped; a source that failed for a book is asked again on the next run.
In `ratings.json`, `rating` 0 = no source found it; only books with a timestamp are listed, one entry per book,
with `source` and `genres`.

## view
`--ratings RATINGS` (default `ratings.json`) · `--prior-weight N` (default 100: virtual ratings at the library
mean added to every book) · `--genre NAME` (only that genre; a part is enough). Prints
`rank. score  name  (rating from count, source)  [genres]`; score is a Bayesian average on the 0-5 scale.

## genres
`--state STATE` (default `.cache/state.sqlite`) · `--genre-map PATH` · `--top N` (default 30). Books per genre,
then the most common raw tags that map to no genre: add patterns for them to `genre-map.json` (or `genres.py`), then
run `rate` again to rewrite `ratings.json` (no lookups for books already done).

## taste / next
- `--readlist-dir READLIST_DIR` (or env `READLIST_DIR`)
- `--ratings RATINGS` (default `ratings.json`, output of `rate`)
- `--cache CACHE` (default `.cache/openlibrary.json`)
- `--library-picks N` (default 5) · `--outside-picks N` (default 2)
- `--half-life DAYS`: days after which a read counts half as much (`next` only)

The summary line reports books read, library size and how many library books have no subject data (those fall back to
the author's most common subjects).

## add
`--title TITLE` (required) · `--author AUTHOR` · `--rating RATING` (1-5) · `--date YYYY-MM-DD` (default today) ·
`--readlist-dir READLIST_DIR`. Does nothing if the book is already listed. Notes are markdown with frontmatter
`title`, `author`, `rating`, `read_date`.

## import
`--path PATH` (required, Dropbox folder of books already read) · `--readlist-dir READLIST_DIR` · `--dry-run` (print,
write nothing). Needs `ACCESS_TOKEN`. Writes a note per `.mobi`/`.epub`/`.azw3`/`.pdf` file with normalized `title` and
`author` and `dropbox_path`, but no `rating` or `read_date`. Skips books already listed. `+` lines are new, `=` lines
were already listed.
