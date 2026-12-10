---
name: rate-my-books-setup
description: One-time setup of the rate-my-books project. Use when the user wants to install, set up, or get rate-my-books running, or when `uv run rate-my-books` fails because the environment is missing.
---

# rate-my-books setup

1. Needs [uv](https://docs.astral.sh/uv/) and Python 3.12+. If Python is missing: `uv python install 3.12`.
   `.python-version` pins 3.12. If `uv sync` fails building `pyyaml` ("Microsoft Visual C++ 14.0 or greater is
   required"), the environment was made with a newer Python: delete `.venv` and run `uv sync` again.
   If downloads fail with `invalid peer certificate: UnknownIssuer` (a proxy that inspects TLS), set
   `UV_SYSTEM_CERTS=1`.
2. Install and smoke-test:
   ```
   uv sync
   uv run rate-my-books --help
   ```
3. Confirm the install with the dev checks:
   ```
   uv run pytest && uv run mypy && uv run ruff check . && uv run ruff format --check .
   ```
4. Tell the user what the commands need (do not set these for them). Either export them or put them in `.env`
   (template: `.env.example`); a value like `op://vault/item/field` is read from 1Password with the `op` CLI:
   - `READLIST_DIR`: the Obsidian directory with one note per read book. Ask the user for the path; it is not known.
   - `ACCESS_TOKEN`: a Dropbox app access token, only for `rate`. Never ask for it, read `.env` or print it.
5. Next step: the `rate-my-books` skill (`rate` first, then `taste`/`next`).
