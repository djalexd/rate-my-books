---
name: rate-my-books
description: Run the rate-my-books CLI. Use when the user asks what to read next, wants book recommendations, wants their Dropbox library rated or ranked, or wants to record a book they finished.
---

# rate-my-books

Run everything with `uv run rate-my-books <command>` from the repo root. If the environment is missing, use the
`rate-my-books-setup` skill.

| Command | Use it to | Needs |
|---|---|---|
| `rate --path <dropbox_path>` and/or `--local-path <dir>` | Look up ratings (Goodreads, Open Library, Google Books) for the library, store them in `ratings.json` | `ACCESS_TOKEN` (Dropbox only); network, slow but resumable (rerun to continue) |
| `view` (`--genre NAME`) | Print the rated library, best first, with genres | `ratings.json` |
| `genres` | Books per genre, and the raw tags no genre covers yet | the state file `rate` writes |
| `taste` | Recommend by overall taste (long-term) | `READLIST_DIR`, `ratings.json` |
| `next` | Recommend based on recent reads (older reads decay, prefers adjacent books) | `READLIST_DIR`, `ratings.json` |
| `add --title ...` | Record a finished book as a note in the read-list | `READLIST_DIR` |
| `import --path <dropbox_path>` | Write read-list notes for the books in a Dropbox folder (`--dry-run` first) | `ACCESS_TOKEN`, `READLIST_DIR` |
| `check --local-path <dir>` | Find files whose `[xx]` tag disagrees with the detected language, or that are not named as `normalize` would; asks which is right and fixes it (`--report` only lists) | a local folder; interactive, so let the user run it (`! uv run rate-my-books check ...`) |
| `duplicates --local-path <dir>` | Compare the full text of files held as one book in one language: same text, part of, or different books; keep one (others moved to `duplicates/`) or split (`--report` only compares) | a local folder; interactive, so let the user run it (`! uv run rate-my-books duplicates ...`) |
| `normalize --local-path <dir>` | Print how the book files would be renamed to `Author - Title [lang].ext`; `--apply` renames, `--lookup` fixes misspelled titles from Goodreads | a local folder; network only with `--lookup` |

## Flow
`rate` (once, or when the library changes) → `view` / `taste` / `next`. `ratings.json` is generated and not
committed, so if it is missing run `rate` first.

## Rules
- `rate`, `add` and `import` have side effects (Dropbox, Goodreads, Open Library and Google Books requests; new
  notes in the user's vault). Confirm before running them (`import --dry-run` first), and never ask for or print
  `ACCESS_TOKEN` or `GOOGLE_BOOKS_API_KEY`.
- `normalize` without `--apply` only prints; `--apply` renames the user's files and `--lookup` calls Goodreads, so
  confirm both. Show the user the printed plan before applying.
- `duplicates` moves files and changes the state: run it with `--report` yourself and let the user answer.
- `check` asks questions on the terminal: run it with `--report` yourself, and suggest the user runs it without
  `--report` (`! uv run rate-my-books check --local-path ...`) to answer them.
- Settings come from the environment or `.env` (`--env-file PATH` goes before the command). Never read `.env` or print
  values resolved from 1Password (`op://`); an `op` error is the user's to fix (sign in, install the CLI).
- If `READLIST_DIR` is unset, ask the user for the path; do not guess.
- The first `taste`/`next` run over a large library is slow (Open Library lookups); later runs use `.cache/`.
- Pick `taste` for "what suits me", `next` for "what should I read after what I just finished".

Each recommend command prints 5 picks from the library (unread) and 2 from outside, with reasons. Flags:
[references/commands.md](references/commands.md).
