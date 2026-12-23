# polscan

polscan collects the public Polymarket trade feed into PostgreSQL and keeps
per-wallet and per-counterparty aggregates of it. From these tables it
derives signals for insider-style positions, abnormally successful wallets
and wash trading and shows them in a local web interface for one person to
review.

The tool produces leads for a human to judge. A signal is a statistical
observation, never proof of wrongdoing: it does not state or imply that a
wallet committed fraud or insider trading. The Polymarket API is public but
governed by Polymarket's terms of service. polscan only reads; the operator is
responsible for how the results are used.

This document describes what exists today: the database and its migrations,
trade ingestion, enrichment, the three detectors and the web interface.

## Quick start (Docker Compose)

Requirements: Docker with the Compose plugin, outbound HTTPS to
`data-api.polymarket.com` and `gamma-api.polymarket.com`.

```bash
docker compose up -d
docker compose run --rm ingest ingest backfill --days 7
```

The first command builds the `polscan` image and starts six services:

| Service | What it does |
| - | - |
| `db` | PostgreSQL 16, data in the volume `pgdata`, published on `127.0.0.1:5432` only |
| `migrate` | runs `polscan db upgrade` once and exits; waits for the database health check |
| `ingest` | runs `polscan ingest run`, restarts unless stopped; starts only after `migrate` succeeded |
| `enrich` | runs `polscan enrich run` (market metadata, resolutions, wallet statistics), restarts unless stopped; starts only after `migrate` succeeded |
| `detect` | runs `polscan detect run` (the three detectors), restarts unless stopped; starts only after `migrate` succeeded |
| `web` | runs `polscan web` on `127.0.0.1:8000` of the host, restarts unless stopped; starts only after `migrate` succeeded |

The second command loads the last 7 days of history in a one-off container
(see "Backfill" below; 7 days take about three and a half hours). The live
loop and a backfill may run at the same time: inserts are idempotent. While
`ingest` and `enrich` are running, the backfill is a third process on the
same API host; add `-e POLSCAN_HTTP_MIN_INTERVAL_SECONDS=1.5` after `--rm`
to keep the three together below 5 requests per second (the backfill then
takes three times as long). After the backfill, evaluate the loaded history
once:

```bash
docker compose run --rm detect detect run --once --full
```

The image's entrypoint is `polscan`, so any CLI command can run as
`docker compose run --rm ingest <command>`, for example
`docker compose run --rm ingest --help`.

Useful commands:

```bash
docker compose logs -f ingest                      # one line per live cycle
docker compose logs -f enrich detect               # one line per pass
docker compose exec db psql -U polscan polscan     # SQL shell
docker compose down                                # stop; data stays in pgdata
```

To change a setting for a service, add it to that service's `environment`
in a `docker-compose.override.yml` (repeat `POLSCAN_DATABASE_URL` there,
because Compose replaces the whole `environment` block of a service that
sets its own).

If `docker compose up` reports that `migrate` did not complete successfully,
read its output with `docker compose logs migrate`. A `Connection refused` on
the very first start means the database was still initializing; run
`docker compose up -d` again. The health check of `db` asks over TCP to
prevent this (an earlier version asked over the unix socket, which the
image's temporary initialization server already answers).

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
data is lost: each walk goes down to the newest timestamp the feed served,
minus the overlap. A cycle that finds the newest page unchanged ends after
that one page (`head_unchanged` in the job's stats), so most cycles between
two cache refreshes cost one request.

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

Measured speed: about 1,950 rows per second at 2 requests per second
(`POLSCAN_HTTP_MIN_INTERVAL_SECONDS` 0.5): a backfill of 2 days on
2026-12-17 stored 6.5 million rows in 55 minutes. One day of history was
about 3.3 million rows and takes roughly 28 minutes; 7 days take about three
and a half hours.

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

Measured on 2026-12-17: 3.27 million rows with maker rows on the full UTC
day 2026-12-16, about 38 rows per second (a single sample on a Thursday
morning had shown 21.7 per second; the volume varies with the time of day
and the events of the day). A database with 6.65 million trades of two days
used 1.8 GB for `trades` with its indexes and 2.8 GB in total, so plan for
roughly 0.9 GB per day for `trades` and about 1.4 GB per day for the whole
database, or about 40 GB per month. Check the real size with:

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

## Enrich

```bash
polscan enrich run            # loop, one pass every POLSCAN_DETECT_ENRICH_POLL_SECONDS (60)
polscan enrich run --once     # one pass, then exit
```

A pass runs three steps, each recorded in `job_runs` as its own job:

- `enrich_markets`: title, dates, volume, event and tags from the Gamma API
  for new markets, and once a day for unresolved markets traded in the last
  30 days. A market Gamma does not list keeps its feed title and is asked
  again after 24 hours. Up to 5 calls of 500 markets, so up to 2,500 markets
  per pass.
- `enrich_resolutions`: polls `/v2/tokens` and `/v2/resolutions` for the
  unresolved tokens of markets traded in the last 30 days: every 10 minutes
  when the market's end date is unknown, past or less than a day away,
  otherwise every 6 hours. Up to 5 calls of 1,000 tokens, so up to 5,000
  tokens per pass.
- `enrich_wallets`: statistics (`/v2/user-stats`) and deposits
  (`/v2/activity`) of the wallets a detector asked for, oldest request first,
  in up to 10 calls of 20 wallets, so up to 200 wallets per pass at two or
  more requests each.

Every call commits on its own. The market and resolution steps repeat their
call while it finds something (a market Gamma lists, a token that resolved)
and no batch fails; the wallet step repeats until no wallet is waiting.
Whatever is left is taken up by the next pass, which starts at once when a
pass took longer than the poll interval.

A batch or wallet whose requests fail is logged and marked as tried, so it
does not block the queue; the step commits what it wrote and records the job
with `ok = false` and the number of failures in `stats.failed`. A failed step
does not stop the following ones, and `--once` still exits with code 0, so
check `job_runs` or the log.

How long the loop needs to catch up, at the default request interval
(measured on 2026-12-17; the API's response times vary):

| Step | One call | Per hour while all three steps are busy | Per hour on its own |
| - | - | - | - |
| markets | 500 in about 17 seconds | about 12,000 to 20,000 | about 100,000 |
| resolutions | 1,000 tokens in about 30 seconds | about 25,000 to 40,000 tokens | about 120,000 tokens |
| wallets | 20 in 20 to 50 seconds (1 to 2.5 seconds per wallet) | about 1,000 to 1,600 | about 1,500 to 3,600 |

A pass with all three steps busy takes 7 to 12 minutes, one without waiting
wallets about 4 minutes. After a backfill of 2 days (measured: about 48,000
markets, 95,000 tokens and 750 wallets with positions the insider detector
looks at) metadata, resolutions and wallet statistics are complete after
about 2 hours; after a backfill of 7 days expect 5 to 6 hours. Until then the
insider and skill detectors see only part of the history: positions wait for
their wallet's statistics, and a token counts as open until its resolution
has been read. `N` waiting wallets need `N / 200` passes, for example about
2 hours for 2,500 wallets. The `waiting` number of the `detect_insider` job
counts positions, not wallets; one wallet often has several.

In steady state the resolution step is the busy one: every unresolved token
of a market that ends within a day, or whose end date is not known yet, is
due every 10 minutes, and one pass checks at most 5,000 of them. With more
such tokens than the loop can check, each is checked less often and a
resolution is recorded later; nothing is skipped.

## Detect

```bash
polscan detect run                   # loop, one pass every POLSCAN_DETECT_DETECT_POLL_SECONDS (300)
polscan detect run --once            # one pass with the due detectors, then exit
polscan detect run --once --full     # evaluate everything once; run after a backfill
```

Each detector runs in its own transaction and is recorded in `job_runs`
(`detect_insider`, `detect_skill`, `detect_wash`) with the numbers of
candidates, evaluated candidates, candidates waiting for wallet statistics,
and created, updated and deleted signals. The insider detector runs every
pass, on the positions that changed since its last successful start (minus
10 minutes). The skill detector runs once per
`POLSCAN_DETECT_SKILL_INTERVAL_SECONDS` (3600). The wash detector runs once
a day, from 00:10 UTC on, for the two preceding UTC days. `--full` evaluates
every position, runs the skill detector regardless of its interval and the
wash detector for every completed UTC day in `pair_daily`. Run it after a
backfill, after the detect loop was stopped for more than two days (the daily
wash run does not go further back), and after changing a detector setting or
updating polscan, because stored signals keep their score until their
position changes. A full pass over 2,000,000 positions with 60,000 candidate
positions took 1 to 2 minutes in a test.

A detector that fails is logged and recorded with `ok = false`; `--once`
still exits with code 0, so check `job_runs` or the log.

## Signals and their settings

Signals are statistical indicators for manual review, not evidence. A
signal says that a wallet's trading shows a pattern worth a closer look; it
does not state or imply fraud, insider trading or any other wrongdoing, and
many signals have harmless explanations (market makers, arbitrage, one
person with several wallets, luck). Each signal carries a score from 0 to
100, a severity (`low` 30 to 49, `medium` 50 to 69, `high` from 70; scores
below 30 are not stored) and the reasons and numbers behind the score. A
reviewer's status and note are kept when a signal is evaluated again.

Insider-style position (`insider`, one signal per wallet and token): a
position with a net cash outlay of at least 5,000 USDC is scored on six
observations: how young the wallet was at its first fill, how few markets it
trades, how low the average buy price was (a long shot), the size, how much
of the buying fell shortly before the resolution, and whether
deposits shortly before the first fill funded it. "Shortly before" is the
last 24 hours (10 points) or 72 hours (5 points), but at most a tenth or
three tenths of the time between the market's start and its resolution: in a
market that runs for one day the windows are its last 2.4 and 7.2 hours. A
market without a known start date gets no timing points. The detector asks the
enrich loop for the wallet's statistics first and evaluates the position once
they are at most 24 hours old. A lost position's score is multiplied by 0.25,
which usually drops it below the storage threshold.

The wallet's age counts from the join date the API reports. Some wallets
have none (25 of 620 in one sample, 24 of them with more markets at the API
than in polscan's data, up to 53,572). For
those the first trade polscan has stored stands for the wallet's start, but
only when the API reports no more distinct markets for the wallet than
polscan has seen, so that nothing points to a history before polscan's data;
otherwise the position gets no fresh wallet points. The reason then reads
"No join date known; the wallet's first trade seen by polscan was ..."
instead of stating an age. A wallet without any statistics (unknown to the
API, or a failed fetch) is treated the same way with its first stored trade.

Abnormally successful wallet (`skill`, one signal per wallet): the wallet's
resolved positions, one per event, are compared with the win probabilities
implied by its own buy prices. A signal needs at least 20 positions, a win
count at least 3 standard deviations above the expected number and at least
5,000 USDC profit; the score is 50 at 3 standard deviations plus 5 per
further standard deviation (70 at 7, 100 from 13). Two kinds of markets are
not counted, because winning often there has an ordinary explanation:
markets tagged `up-or-down`, `crypto-prices`, `5M`, `15M` or `1H`, whose
result follows a public price within minutes or hours, and markets in which
the wallet bought more than one outcome for at least 100 USDC each (market
making or arbitrage). Other crypto markets count. A market the enrich loop
has not described yet has no tags and counts until it has.

Wash and self trading (`wash_self`, `wash_pair`, one signal per wallet pair
and UTC day): a wallet on both sides of its own fills with at least 1,000
USDC that day (`wash_self`), or two wallets with at least 20 fills and 5,000
USDC between them where that is at least half of each wallet's paired cash
that day (`wash_pair`). The share condition separates such pairs from market
makers, who trade with very many counterparties.

The thresholds, windows and points are settings with the prefix
`POLSCAN_DETECT_`, read from the environment and `.env`. Some names repeat
the word: the detect loop's interval is `POLSCAN_DETECT_DETECT_POLL_SECONDS`.
List settings are written as JSON lists, for example
`POLSCAN_DETECT_INSIDER_FRESH_DAYS=[1, 7, 30]`; a list of thresholds and the
list of its points go together, element by element.

| Variable | Default | Meaning |
| - | - | - |
| `POLSCAN_DETECT_ENRICH_POLL_SECONDS` | `60` | time between the starts of two enrich passes |
| `POLSCAN_DETECT_DETECT_POLL_SECONDS` | `300` | time between the starts of two detect passes |
| `POLSCAN_DETECT_SKILL_INTERVAL_SECONDS` | `3600` | minimum time between two skill detector runs |
| `POLSCAN_DETECT_INSIDER_MIN_NET_CASH` | `5000` | minimum net cash (buy cash minus sell cash, USDC) of a position |
| `POLSCAN_DETECT_INSIDER_FRESH_DAYS` | `[1, 7, 30]` | wallet age at the first fill, in days, for the fresh wallet points |
| `POLSCAN_DETECT_INSIDER_FRESH_POINTS` | `[25, 18, 8]` | points for those ages |
| `POLSCAN_DETECT_INSIDER_CONCENTRATION_MARKETS` | `[3, 10]` | most distinct markets of the wallet for the concentration points |
| `POLSCAN_DETECT_INSIDER_CONCENTRATION_POINTS` | `[20, 10]` | points for those counts |
| `POLSCAN_DETECT_INSIDER_LONGSHOT_PRICES` | `[0.20, 0.40, 0.60]` | highest average buy price for the long shot points |
| `POLSCAN_DETECT_INSIDER_LONGSHOT_POINTS` | `[20, 12, 5]` | points for those prices |
| `POLSCAN_DETECT_INSIDER_SIZE_CASH` | `[50000, 20000, 5000]` | lowest net cash (USDC) for the size points |
| `POLSCAN_DETECT_INSIDER_SIZE_POINTS` | `[15, 10, 5]` | points for those sizes |
| `POLSCAN_DETECT_INSIDER_TIMING_HOURS` | `[24, 72]` | windows before the resolution for the timing points |
| `POLSCAN_DETECT_INSIDER_TIMING_LIFETIME_SHARE` | `[0.1, 0.3]` | largest share of the market's lifetime (start to resolution) each window may cover |
| `POLSCAN_DETECT_INSIDER_TIMING_SHARE` | `0.5` | minimum share of the buy cash inside a window |
| `POLSCAN_DETECT_INSIDER_TIMING_POINTS` | `[10, 5]` | points for the two windows |
| `POLSCAN_DETECT_INSIDER_FUNDING_HOURS` | `48` | window before the first fill in which deposits count |
| `POLSCAN_DETECT_INSIDER_FUNDING_SHARE` | `0.8` | minimum deposits in that window as a share of the buy cash |
| `POLSCAN_DETECT_INSIDER_FUNDING_POINTS` | `10` | points for funding |
| `POLSCAN_DETECT_INSIDER_LOST_FACTOR` | `0.25` | factor applied to the score of a lost position |
| `POLSCAN_DETECT_SKILL_MIN_POSITIONS` | `20` | minimum resolved positions (one per event) |
| `POLSCAN_DETECT_SKILL_MIN_POSITION_CASH` | `100` | minimum buy cash (USDC) of a position to count |
| `POLSCAN_DETECT_SKILL_MIN_Z` | `3.0` | minimum standard deviations of wins above the expected number |
| `POLSCAN_DETECT_SKILL_MIN_PROFIT` | `5000` | minimum profit (USDC) over the counted positions |
| `POLSCAN_DETECT_SKILL_EXCLUDED_TAGS` | `["up-or-down", "crypto-prices", "5M", "15M", "1H"]` | tag slugs of markets the skill detector does not count; `[]` counts every market |
| `POLSCAN_DETECT_WASH_SELF_MIN_CASH` | `1000` | minimum self-trade cash (USDC) of a day |
| `POLSCAN_DETECT_WASH_SELF_FULL_CASH` | `20000` | self-trade cash that gives the full cash points |
| `POLSCAN_DETECT_WASH_PAIR_MIN_FILLS` | `20` | minimum fills between two wallets in a day |
| `POLSCAN_DETECT_WASH_PAIR_MIN_CASH` | `5000` | minimum cash (USDC) between two wallets in a day |
| `POLSCAN_DETECT_WASH_PAIR_MIN_SHARE` | `0.5` | minimum share of each wallet's paired cash that day |
| `POLSCAN_DETECT_WASH_PAIR_FULL_CASH` | `50000` | pair cash that gives the full cash points |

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
example a LAN address, set `POLSCAN_WEB_HOST` to that name. A request that
changes something (saving a review, requesting statistics) is refused with
`403` when its `Origin` header names another site, and the pages cannot be
framed by or embedded in another site. These rules protect against a hostile
web page in the same browser, not against other people: everyone who can
reach the port can read everything and change review states, so do not
publish it on a network you do not trust.

Pages: the dashboard (`/`: detection funnel, live ingest health, signals per
day, open signals by type and severity, wallets with the highest open
scores, job status), signals with filters and review, wallets, markets,
trades, search, and:

- `/stats`: statistics for the last 1, 7, 30 or 90 days: volume by tag
  ("which categories are traded the most"), volume per day, signals by tag,
  the markets with the highest volume.
- `/markets`: the 100 markets with the highest volume in a period, optionally
  of one tag.

Volume on these pages counts the shares matched, which is the figure
Polymarket reports as the volume of a market. It is read from the table
`market_daily`, which the ingest keeps up to date. A market has several
tags, so the figures by tag overlap. Tags appear once the enrich loop has
described a market; until then its volume counts as untagged.

A bar or point of a chart opens the list it stands for (the markets of a
tag, the trades of a day or hour, the signals of a type, a wallet). A column
header sorts its table; the signal list sorts on the server over all pages,
the trade list only orders the rows of the page shown.

Signals are statistical indicators for manual review, not evidence of
wrongdoing.

Upgrading a database from before 2026-12-22: `polscan db upgrade` applies
migration 0004, which builds `market_daily` from the stored trades (measured:
4 seconds for 6.7 million rows) and blocks writes to `trades` meanwhile. Stop
the ingest first; with Docker Compose, `docker compose up -d --build` does
this in the right order.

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
`ingest` and `enrich` both call `data-api.polymarket.com`; while a backfill
runs as a third process, give it a longer interval, for example
`POLSCAN_HTTP_MIN_INTERVAL_SECONDS=1.5`, to stay below that limit.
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
uv run polscan enrich run
uv run polscan detect run
uv run polscan detect run --once --full    # after a backfill
```

## Security

See [SECURITY.md](SECURITY.md) for how to report a vulnerability and for
what the tool does and does not protect against.

## License

polscan is released under the MIT License, see [LICENSE](LICENSE). The
vendored front-end files `htmx.min.js` and `chart.umd.js` keep their own
licenses, see
[src/polscan/web/static/vendor/LICENSES.md](src/polscan/web/static/vendor/LICENSES.md).
