# polscan

polscan collects the public Polymarket trade feed into PostgreSQL and keeps
per-wallet and per-counterparty aggregates of it. Later parts derive signals
for insider-style positions, abnormally successful wallets and wash trading
from these tables and show them in a local web interface for one person to
review.

The tool produces leads for a human to judge. A signal is a statistical
observation, never proof of wrongdoing: it does not state or imply that a
wallet committed fraud or insider trading. The Polymarket API is public but
governed by Polymarket's terms of service. polscan only reads; the operator is
responsible for how the results are used.

This document describes what exists today: the database, its migrations and
trade ingestion.

## Quick start (Docker Compose)

Requirements: Docker with the Compose plugin, outbound HTTPS to
`data-api.polymarket.com`.

```bash
docker compose up -d
docker compose run --rm ingest ingest backfill --days 7
```

The first command builds the `polscan` image and starts three services:

| Service | What it does |
| - | - |
| `db` | PostgreSQL 16, data in the volume `pgdata`, published on `127.0.0.1:5432` only |
| `migrate` | runs `polscan db upgrade` once and exits; waits for the database health check |
| `ingest` | runs `polscan ingest run`, restarts unless stopped; starts only after `migrate` succeeded |

The second command loads the last 7 days of history in a one-off container
(see "Backfill" below; 7 days take about two hours). The live loop and a
backfill may run at the same time: inserts are idempotent.

The image's entrypoint is `polscan`, so any CLI command can run as
`docker compose run --rm ingest <command>`, for example
`docker compose run --rm ingest --help`.

Useful commands:

```bash
docker compose logs -f ingest                      # one line per live cycle
docker compose exec db psql -U polscan polscan     # SQL shell
docker compose down                                # stop; data stays in pgdata
```

To change a setting for a service, add it to that service's `environment`
in a `docker-compose.override.yml` (repeat `POLSCAN_DATABASE_URL` there,
because Compose replaces the whole `environment` block of a service that
sets its own).

## Ingest

### Live loop

`polscan ingest run` reads the trade feed (`GET /v2/trades?taker_only=false`,
taker and maker rows) from its newest page down to the newest timestamp it
already covered minus `POLSCAN_INGEST_OVERLAP_SECONDS` (300), then waits until
`POLSCAN_INGEST_POLL_SECONDS` (30) have passed since the cycle started. Each
row is stored exactly once in `trades`; per row it updates
`wallet_token_stats`, and per transaction `pair_daily`. A transaction is only
committed once all its rows were seen.

Every cycle writes one row to `job_runs` (job `ingest_live`) with pages, rows
fetched, rows inserted, unpaired and mixed transactions, HTTP retries and the
feed lag in seconds. A failed cycle is recorded with `ok = false` and the loop
continues with the next cycle.

```sql
SELECT started_at, ok, stats, error
FROM job_runs WHERE job = 'ingest_live' ORDER BY started_at DESC LIMIT 10;
```

Feed lag of up to 5 minutes is normal. The API serves its pages through a
cache with `max-age=300`, so the newest page can be up to 300 seconds old
(measured lag between a few seconds and about 300, average around 100). No
data is lost: each cycle walks down to the newest timestamp the feed served,
minus the overlap. The price is re-reading the overlap, about 12 pages of
1000 rows per cycle.

### Backfill

```bash
polscan ingest backfill --days 7     # default 7, allowed 1 to 62
polscan ingest backfill --resume     # continue an interrupted walk
```

A backfill walks from the newest page into the past until `--days` days
before its start. After each committed page it stores where it is, so a
walk that was stopped or failed continues with `--resume` down to its
original limit, without `--days`. Starting a new walk while an unfinished
one is stored prints a notice and replaces it.

Measured speed: about 2,000 rows per second at 2 requests per second
(`POLSCAN_HTTP_MIN_INTERVAL_SECONDS` 0.5). One day of history is about
1.9 million rows and takes roughly 16 minutes; 7 days take about two hours.

The feed serves at most the current and the previous month. Older history
cannot be loaded, whatever `--days` says.

### Repairing a gap

After downtime, or to pick up rows the API served late, run:

```bash
polscan ingest backfill --days 1
# with Compose:
docker compose run --rm ingest ingest backfill --days 1
```

Choose `--days` so the walk reaches back past the start of the gap. Rows
already stored are skipped. This can also run on a schedule (for example
once a day from cron).

### Volume and disk growth

Measured on 2026-12-17: about 21.7 rows per second with maker rows, about
1.9 million rows per day. A development database with 336,000 trades used
about 96 MB for `trades` with its indexes and about 200 MB in total, so plan
for roughly 0.5 GB per day for `trades` and up to about 1 GB per day for the
whole database, or 15 to 30 GB per month. Check the real size with:

```sql
SELECT pg_size_pretty(pg_database_size(current_database()));
```

`trades` and `pair_daily` are partitioned by month. With
`POLSCAN_RETENTION_MONTHS` set, the live loop drops month partitions older
than that many months once a day; unset, all history is kept.

### Known limits

- Late rows: a row that the API serves more than
  `POLSCAN_INGEST_OVERLAP_SECONDS` after its block time is missed by the live
  loop. `polscan ingest backfill --days 1` repairs this. Late rows inside a
  transaction that was already paired are stored but not paired (counted as
  `mixed_tx`).
- Downtime longer than the feed's window (the current and the previous
  month) leaves a permanent gap.
- The feed leaves out fills smaller than 0.01 shares, so "every fill" means
  every fill of at least 0.01 shares.
- A live walk that has to catch up after long downtime is not resumable: if
  it fails it restarts from the newest page. Inserts are idempotent, so this
  costs time, not correctness.
- The taker and pairing rules were verified on small live samples. The live
  contract tests re-check them.
- One person may use several wallets; separate accounts are not linked.

## Web interface

```bash
uv run polscan web            # http://127.0.0.1:8000
```

With Docker Compose, `docker compose up -d` also starts the service `web`
(`polscan web`, restarts unless stopped). It binds to `0.0.0.0` inside its
container (`POLSCAN_WEB_HOST=0.0.0.0` is set for that service only) and is
published on `127.0.0.1:8000` of the host only.

The interface reads and writes the database only; it never calls the
Polymarket APIs. It has no login: keep it on the loopback address. It
answers only requests whose `Host` header names `localhost`, `127.0.0.1` or
the value of `POLSCAN_WEB_HOST` (any port), and refuses all others with
`400` (protection against DNS rebinding). To open it under another name, for
example a LAN address, set `POLSCAN_WEB_HOST` to that name.

Pages: the dashboard (`/`: live ingest health, job status, detection
funnel, signals per day, wallets with the highest open scores), signals with
filters and review, wallets, markets, trades and search. Signals are
statistical indicators for manual review, not evidence of wrongdoing.

Smoke check of a running interface (every page must answer below `500`; it
also follows the first signal, wallet and market linked from `/signals`):

```bash
uv run python scripts/smoke_web.py http://127.0.0.1:8000
```

## Settings

All settings are environment variables with the prefix `POLSCAN_`. A `.env`
file in the working directory is read as well; `.env.example` lists them.

| Variable | Default | Meaning |
| - | - | - |
| `POLSCAN_DATABASE_URL` | `postgresql+psycopg://polscan:polscan@localhost:5432/polscan` | database of all commands (Compose sets host `db`) |
| `POLSCAN_TEST_DATABASE_URL` | `postgresql+psycopg://polscan:polscan@localhost:5432/polscan_test` | database used by the test suite |
| `POLSCAN_DATA_API_BASE` | `https://data-api.polymarket.com/v2` | Data API base URL |
| `POLSCAN_GAMMA_API_BASE` | `https://gamma-api.polymarket.com` | Gamma API base URL |
| `POLSCAN_HTTP_MIN_INTERVAL_SECONDS` | `0.5` | minimum time between two requests of one process |
| `POLSCAN_HTTP_MAX_RETRIES` | `6` | retries after `429`, `5xx` or network errors |
| `POLSCAN_INGEST_POLL_SECONDS` | `30` | time between the starts of two live cycles |
| `POLSCAN_INGEST_OVERLAP_SECONDS` | `300` | how far each live cycle re-reads below the covered time |
| `POLSCAN_INGEST_PAGE_LIMIT` | `1000` | rows per feed page (API maximum 1000) |
| `POLSCAN_RETENTION_MONTHS` | unset | keep this many months of `trades` and `pair_daily`; unset keeps all |
| `POLSCAN_WEB_HOST` | `127.0.0.1` | web interface address |
| `POLSCAN_WEB_PORT` | `8000` | web interface port |

Each process throttles its own requests. With the default interval two
processes that call the same API host stay below 5 requests per second.
`429` and `503` answers are retried after their `Retry-After` delay.

## Development

Requirements: Python 3.12 or newer, `uv`, PostgreSQL 16 (local or through
Docker).

```bash
uv sync
cp .env.example .env
make db                       # start PostgreSQL, create polscan and polscan_test
uv run polscan db upgrade     # apply migrations to POLSCAN_DATABASE_URL
make check                    # ruff check, ruff format check, pytest (offline)
```

`make db` uses Docker Compose when a Docker daemon is reachable and the
locally installed PostgreSQL otherwise. The test suite needs no network; the
database tests use the real PostgreSQL at `POLSCAN_TEST_DATABASE_URL`.

Contract tests against the real API (network required, opt-in):

```bash
uv run pytest -m live
```

Running the processes without Docker:

```bash
uv run polscan ingest run
uv run polscan ingest backfill --days 7
```
