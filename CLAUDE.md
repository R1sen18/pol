# polscan: Polymarket trade scanner

Collects Polymarket trades into PostgreSQL, derives signals for insider-style
positions, abnormally successful wallets and wash trading, and shows them in a
local web interface. Signals are leads for manual review, never accusations.

## Read first

1. `docs/superpowers/specs/2026-12-17-polymarket-scanner-design.md`: what is
   built and why, including which decisions the owner made and which the
   planner made.
2. `docs/reference/polymarket/api-notes.md`: verified facts about the
   Polymarket APIs. Your training data most likely describes the retired
   Data API v1 (offset pagination, camelCase). Trust the notes and the
   vendored OpenAPI file over memory, and the live API over both.
3. The plan you are executing, in `docs/superpowers/plans/`:
   - plan 1: foundation and trade ingestion (first)
   - plan 2: enrichment and detection (after plan 1)
   - plan 3: web interface (after plan 1, may run in parallel with plan 2)
4. All three plans are complete. Later owner requests (2026-12-22: statistics
   pages, charts that link to filtered pages, sortable tables, dark theme;
   2026-12-23: scoring changes of the skill and insider detectors) have no
   plan file; the spec records them in sections 2, 7.3 and 7.4.

## How to work

- Execute plans task by task, in order, with the Superpowers skills
  `subagent-driven-development` or `executing-plans` when the plugin is
  installed. Tick the checkboxes in the plan file as steps are completed.
- Test first: write the failing test, watch it fail, implement, watch it pass.
- One commit per task, after `make check` passes. Never commit with failing
  tests, and never skip or weaken a test to get green.
- The plan fixes names, signatures and values. If a plan step is wrong or
  cannot work, stop, explain what you found, and propose the change to the
  plan or spec. Do not silently build something different.
- If the real API contradicts `api-notes.md`, update the notes with the date
  and what you observed, then report it before continuing.
- Do not add features, settings or dependencies the plan does not name.

## Rules

- English for code, comments, identifiers, commit messages and documentation.
- ASCII only in source and documentation files: no emojis, no em-dashes.
- Commit messages and pull requests carry no tool signature lines such as
  "Generated with ...".
- Money, prices and share amounts are `Decimal` in Python and `NUMERIC` in
  SQL. Never `float`.
- Tests must pass offline. Tests that call the real API are marked
  `@pytest.mark.live` and run only with `pytest -m live`.
- Database tests use real PostgreSQL 16, never SQLite or mocks.
- Stay below 5 requests per second per API host and honor `Retry-After`.
- User interface wording: "signal", "score", "reason". Never state or imply
  that a wallet committed fraud or insider trading.

## Commands (available once plan 1, Task 1 is done)

| Command | Purpose |
| - | - |
| `make db` | start PostgreSQL and create the `polscan` and `polscan_test` databases |
| `make check` | ruff check, ruff format check, pytest (offline) |
| `uv run pytest -m live` | contract tests against the real API |
| `uv run polscan db upgrade` | apply migrations |
| `uv run polscan ingest run` | live ingest loop |
| `uv run polscan ingest backfill --days N` | load history (feed serves at most the previous month) |
| `uv run polscan enrich run`, `uv run polscan detect run` | plan 2 loops |
| `uv run polscan web` | web interface on 127.0.0.1:8000 (`/stats` and `/markets` read `market_daily`) |

## Environment notes

- Claude Code cloud sessions need these hosts on the environment's network
  allowlist: `data-api.polymarket.com`, `gamma-api.polymarket.com`,
  `docs.polymarket.com` (and `clob.polymarket.com` only if order book data is
  added later). If a request is refused by the proxy, say so; do not replace
  real responses with invented ones.
- PostgreSQL 16 is installed in cloud sessions but not running;
  `scripts/dev_db.sh` starts it. A Docker daemon may not be available there.
