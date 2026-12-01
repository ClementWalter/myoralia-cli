---
name: myoralia-cli
description: Read the user's MyOralia coproprietaire account with the myoralia CLI, including building information, agency contacts, tantiemes, agenda, general meetings, statements, and PDF documents. Reuses a signed-in Chrome session on a Mac, and on a machine without a browser (a Linux box) the session the Mac saved to the 1Password vault.
---

# MyOralia CLI

Read-only access to a MyOralia (Oralia syndic) coproprietaire account.

## How to invoke

Invoke it as **`myoralia`**, on `$PATH` via `uv run claudine/scripts/link_clis.py`
(it links this repo's `bin/myoralia` into `~/.local/bin`, so the current checkout
always runs). If `myoralia` is missing from `$PATH`, run `<skill-dir>/bin/myoralia`
directly: a PEP 723 shim that resolves its pinned deps with `uv` and imports the
package from the checkout's `src/`.

## Authentication

Start with `myoralia whoami --json`. The session is loaded from, in order: a
local save not yet in the vault, the vault (`claudine-secret auth load
myoralia`), then `~/.config/myoralia-cli/config.json`. On a Mac, an expired
saved session is replaced by the signed-in Chrome's automatically and saved
locally only: `myoralia auth-sync` is the only command that writes the vault
(Touch ID), so a box sees a refresh only after it runs. `myoralia auth-status --json` says where the session
lives (`source`: vault, pending, local, none) without secrets.

If the session is missing or expired:

- **On the Mac** (Chrome present): ask the user to sign in on
  `https://myoralia.fr/` in Chrome, then run `myoralia connect` (the `connect`
  tool under Claude Desktop). If `connect` still reports an expired session,
  Chrome is signed out too: only the user can fix that. Ask them, in your reply,
  to sign in on myoralia.fr in Chrome, and do not retry until they say so.
- **On a box** (no browser; the error says "This machine has no Chrome
  session"): the user must sign in at myoralia.fr in Chrome on the Mac, then run
  `myoralia auth-sync` on the Mac (it asks for Touch ID to write 1Password; exit
  3 means the write is still pending). The box then loads it from the vault.

Meanwhile, work from the cache with `--offline` (`documents list`, `documents
download`), and to search inside PDFs use the cache path from `documents status
--json`; state that the answer comes from the cache and give its `fetched_at`
date. `login --browser chrome`, `login --cookie-stdin` and `login --cdp-url` are
the terminal variants of `connect`. Never put cookie values in command
arguments, documentation, or responses. `logout` removes only the local working
copy; Chrome and the vault copy stay.

## Output conventions

- `--json` on every command, with data only on stdout; progress and errors go to
  stderr. Use it for parsing.
- Default text: section commands print their title and text; lists print one
  row per record with the id first.
- Statement amounts are decimal strings in EUR; dates are ISO.
- Signed `Urlhash` URLs never appear in output; stable document IDs do.

## Commands

```bash
# Read
myoralia whoami --json                      # identity and accounts of the session
myoralia doctor --json                      # session file permissions + live auth
myoralia accounts list --json               # exact account IDs for --account
myoralia building --json                    # also: agency, shares, agenda, meetings, news
myoralia statement --from 2026-01-01 --to 2026-06-30 --json
myoralia documents list --search TEXT --json   # cached inventory across sections
myoralia documents list --useful            # guides and Oralia publications
myoralia documents download DOCUMENT_ID --json # absolute cached PDF `path`
myoralia documents download DOCUMENT_ID --target-dir DIRECTORY
myoralia documents download DOCUMENT_ID -o OUTPUT.pdf --offline
myoralia documents sync --output DIRECTORY --json
myoralia documents status --json            # cache location, coverage, failures

# Session only (no website writes exist)
myoralia auth-status --json                 # vault / pending / local, no secrets
myoralia connect                            # import the signed-in Chrome session
myoralia auth-sync                          # Mac: validate/refresh, push to the vault
myoralia logout --json
```

Supply `--account` when more than one account is present.

## Recipes

```bash
# Open a document the user asks about: find it, then read the returned path
myoralia documents list --search "assemblée" --json
myoralia documents download DOCUMENT_ID --json     # -> {"path": "/…/x.pdf"}

# What did I pay this year, and what is the balance?
myoralia statement --from 2026-01-01 --json

# Archive every document with readable names
myoralia documents sync --output ./oralia-documents --json
```

## Gotchas

- Resolve document IDs from a list; do not invent or reuse signed `Urlhash`
  URLs. Download IDs resolve across all sections.
- Listings cache for one hour; use `--refresh` to rescan or `--offline` to
  forbid network access. A cached PDF can also be downloaded with `--offline`.
- Sync covers recursive library folders, AG PDF viewers, agenda, useful
  documents, the maintenance PDF, and read-only activity archive/detail pages.
  Read the coverage and failures in the result before reporting completeness.
  Sync resumes verified PDFs, deduplicates identical bytes, and exits nonzero
  for partial results. Use `--refresh-files` to check for replacements with
  unchanged names/metadata.
- The local cache is account-isolated under `~/.cache/myoralia-cli` by default;
  `documents status` gives the exact path and the manifest maps IDs to local PDFs.
- Future-dated charges can appear in a statement. `balance_label` is the
  website's total even when transaction date filters are used. Undated year-end
  balance rows are separate from transactions.
- Coproprietaire accounts and read operations only: the CLI does not send
  messages, submit payments, upload documents, or vote.

See [README.md](README.md) for installation, session storage, and development
checks.
