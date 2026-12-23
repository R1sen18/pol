# Polymarket Scanner: Design

Date: 2026-12-17
Status: draft, awaiting owner review
API facts this design rests on: `docs/reference/polymarket/api-notes.md`

## 1. Intent

Build a tool that continuously collects Polymarket trades, narrows millions of
fills down to a short list of wallets, positions and counterparties that look
like insider trading or trade manipulation, and lets one person browse, search
and triage that list in a web interface.

The tool produces leads for a human to judge. A signal is a statistical
observation, never proof of wrongdoing, and the interface must say so.

## 2. Decisions

### Made by the owner (2026-12-17)

| Topic | Decision |
| - | - |
| Language | Python |
| Database | PostgreSQL |
| Ingest scope | All trades, taker and maker rows (`taker_only=false`) |
| Signals in version 1 | Insider-style bets; wash and self trading; abnormally successful wallets |
| Web interface | Server-rendered Python: FastAPI, Jinja2, HTMX, one JavaScript chart library as a static file |
| Deployment | Local Docker Compose, single user, bound to localhost, no login |
| Workflow | All implementation is done by Claude Code agents |

### Made by the owner (2026-12-22)

| Topic | Decision |
| - | - |
| Statistics | More dashboards and statistics, for example which categories are bet on the most |
| Charts | A chart element opens the page filtered to what it stands for |
| Tables | A column header sorts its table, highest first or lowest first |
| Appearance | A dark colour scheme in a "dark tech", slightly cyberpunk style |

How these were carried out was decided by the planner: "category" means a
Polymarket tag; volume counts the shares matched (section 7.4); the periods
are 1, 7, 30 and 90 days; tags that record how Polymarket lists or rewards a
market (`hide-from-new`, `earn-*`, `rewards-*`) are left out of the
statistics by tag.

### Made by the owner (2026-12-23)

The owner found that wallets winning often in short crypto price markets
dominate the signals and approved four changes to the scoring (section 7.3):

| Topic | Decision |
| - | - |
| Price markets | The skill detector does not count markets whose result follows a public price within minutes or hours |
| Both outcomes | The skill detector does not count a market in which the wallet bought more than one outcome |
| Skill score | The scale is stretched so that the highest scores differ |
| Timing | The insider timing windows are relative to the lifetime of the market |

The numbers were chosen by the planner and are settings or constants: the
excluded markets are those tagged `up-or-down`, `crypto-prices`, `5M`, `15M`
or `1H`, not the whole `crypto` tag (markets on listings or decisions stay);
"bought" means at least `skill_min_position_cash`; the score rises by 5
instead of 10 per standard deviation; a timing window is at most 0.1 (24
hours) or 0.3 (72 hours) of the market's lifetime. Measured on the
development data (three days of trades, 2026-12-15 to 2026-12-17): the first
two changes reduce the skill signals from 78 to 11; under the old timing
rule 214 of 216 resolved insider signals with a known market start had the
full timing points, under the new rule 152 of 168 (48 fall below the storage
threshold).

### Made by the planner, not confirmed by the owner

Each of these can be changed before or during implementation. Changing one
means editing this file first, then the plan that names it.

| # | Call | Reason |
| - | - | - |
| P1 | Data source is the official public Data API v2 and Gamma API, not HTML scraping and not on-chain indexing | Public, no key, already carries wallet, price, size and transaction hash per fill |
| P2 | Plain `httpx` client, not the official `polymarket-client` SDK | Full control over retries and cursors, responses can be replayed from recorded fixtures in tests |
| P3 | Python 3.12 or newer, `uv`, SQLAlchemy 2 Core, Alembic, psycopg 3, Typer, pydantic-settings, pytest, ruff | Common, well documented stack; everything synchronous to keep agent-written code simple |
| P4 | PostgreSQL 16, `trades` partitioned by month | About 57 million rows per month at the measured rate; partitions keep indexes small and make retention a `DROP` |
| P5 | Trades reference wallets and tokens by integer surrogate ids | A 42-character address and a 78-digit token id per row would roughly double table and index size |
| P6 | History: a separate `backfill` command, default 7 days, maximum is what the feed serves (current plus previous month) | Detectors need some resolved markets at first start; full backfill is about 57,000 requests |
| P7 | No raw-trade retention limit by default; `RETENTION_MONTHS` setting, unset means keep everything | Owner chose "all trades"; disk use is the owner's to cap |
| P8 | All detector thresholds and weights are settings with the defaults in section 7 | The defaults are uncalibrated heuristics and will need tuning against real results |
| P9 | Four long-running processes (ingest, enrich, detect, web) that coordinate only through the database | Each can be developed, tested and restarted alone |
| P10 | HTMX 2.x and Chart.js 4.x, vendored into `static/vendor` with exact version and SHA-256 recorded | No Node toolchain, works offline |
| P11 | Search covers wallet address, wallet name or pseudonym, and market title or slug. No search by transaction hash | A transaction hash index on `trades` would add several GB per month |
| P12 | Taker and maker role is not stored | The API has no role flag and the chosen signals do not need it |
| P13 | Package name `polscan`, CLI command `polscan` | Short, unlikely to collide |

## 3. Goals, non-goals, anti-goals

Goals

1. Ingest every fill of the public trade feed with no duplicates and no silent
   gaps, surviving restarts and API errors.
2. Keep market metadata, tags and resolutions current for every traded market.
3. Produce scored, explained signals for the three chosen signal families.
4. Web interface: dashboard with funnel and ingest health, signal list with
   filters, signal detail with review status and note, wallet page, market
   page, trade explorer, search.
5. Every part is covered by automated tests that run without network access.

Non-goals for version 1

- Clustering wallets by on-chain funding source.
- Notifications (email, chat), user accounts, remote deployment, TLS.
- Order book data, perps, combos-specific analysis.
- Search by transaction hash.
- Calibrating thresholds against labeled cases.
- Placing trades or any authenticated API use.

Anti-goals

- Presenting a signal as an accusation. Wording in the interface is "signal",
  "score", "reason"; never "fraud detected" or "insider".
- Silent data loss. A gap or a skipped transaction must be counted and visible
  on the dashboard.
- Hammering the API. Stay below 5 requests per second per host and honor
  `Retry-After`.

## 4. Approaches considered

A. Threshold funnel: ingest only large trades (for example 100 USD and up,
about 110,000 rows per day), then pull full history per flagged wallet. Cheap,
but a bet split into small fills and nearly all wash trading are invisible.
Rejected by the owner's ingest decision.

B. Full feed through the Data API (chosen). About 1.9 to 3.3 million rows per day
(1.9 estimated from a first sample, 3.27 million counted on 2026-12-16),
one cursor walk, counterparties recoverable per transaction hash. Costs disk
and needs careful deduplication because rows have no id.

C. Index the exchange contracts on Polygon directly. Complete and independent
of the API, also yields deposit senders, but needs an RPC provider, decoding of
two position systems (CTF and Protocol V2) and is a project of its own.
Rejected for version 1; non-goal 1 would be the reason to revisit.

## 5. Architecture

```
                 +-----------------+       +------------------+
 Data API v2 --> | ingest (walker) | ----> |                  |
                 +-----------------+       |                  |
 Gamma API  ---> | enrich          | <---> |   PostgreSQL     | <--- web (FastAPI)
 Data API v2 --> | (markets,       |       |                  |
                 |  resolutions,   |       |                  |
                 |  wallets)       |       |                  |
                 +-----------------+       |                  |
                 | detect          | <---> |                  |
                 +-----------------+       +------------------+
```

- `polscan ingest run`: loop; each cycle walks the bare trade feed from its
  head down to the stored watermark minus an overlap and inserts new rows,
  updating aggregates in the same transaction.
- `polscan ingest backfill --days N`: one resumable walk into the past.
- `polscan enrich run`: loop; fills market metadata and tags for new markets,
  polls resolutions for markets past their end date, refreshes wallet stats
  and deposits for wallets the detectors asked about.
- `polscan detect run`: loop; runs the three detectors and upserts signals.
- `polscan web`: serves the interface on `127.0.0.1:8000`.
- `polscan db upgrade`: applies migrations.

## 6. Data model

Types: `ts` columns are `TIMESTAMPTZ`; money and share amounts are `NUMERIC`.

| Table | Key | Content |
| - | - | - |
| `wallets` | `id BIGSERIAL`, `address TEXT UNIQUE` (lowercase) | `name`, `pseudonym`, `first_trade_ts`, `last_trade_ts`; enrichment: `join_date`, `distinct_markets`, `realized_pnl`, `volume_usdc`, `stats JSONB`, `stats_fetched_at`, `stats_requested_at` |
| `markets` | `id BIGSERIAL`, `condition_id TEXT UNIQUE` | `title`, `slug`, `event_slug`, `gamma_market_id`, `event_id`, `start_date`, `end_date`, `closed`, `closed_time`, `neg_risk`, `volume_usd`, `liquidity_usd`, `resolution_status`, `resolved_at`, `last_trade_ts`, `meta_fetched_at`, `resolution_checked_at` |
| `tokens` | `id BIGSERIAL`, `token_id NUMERIC(78,0) UNIQUE` | `market_id`, `outcome`, `outcome_index`, `resolved BOOL`, `final_price NUMERIC`, `resolved_recorded_at` |
| `tags` | `id INT` (Gamma tag id) | `label`, `slug` |
| `market_tags` | `(market_id, tag_id)` | |
| `trades` (partitioned by month on `ts`) | `(ts, trade_key BYTEA)` | `tx_hash BYTEA`, `wallet_id`, `token_id` (FK `tokens.id`), `side SMALLINT` (1 buy, -1 sell), `price`, `size`, `cash_usd`; indexes `(wallet_id, ts)`, `(token_id, ts)` |
| `wallet_token_stats` | `(wallet_id, token_id)` | `buy_shares`, `buy_cash`, `sell_shares`, `sell_cash`, `n_fills`, `first_ts`, `last_ts`, `updated_at` (time of the last change to the row) |
| `pair_daily` (partitioned by month on `day`) | `(day, wallet_lo, wallet_hi, market_id)` | `n_fills`, `shares`, `cash_usd`; wallet ids with `wallet_lo <= wallet_hi`, equal means self trade |
| `market_daily` | `(day, market_id)` | `n_rows` (trade rows of the UTC day), `shares` (sum of their sizes; the shares matched are half of it, because a fill is stored once for the taker and once for each maker) |
| `wallet_deposits` | `(wallet_id, tx_hash)` | `ts`, `usdc` (sum of the transaction's deposit rows) |
| `signals` | `id BIGSERIAL`, `UNIQUE (detector, dedup_key)` | `wallet_id`, `related_wallet_id`, `market_id`, `token_id`, `window_day`, `score SMALLINT`, `severity`, `outcome`, `features JSONB`, `reasons JSONB`, `status`, `note`, `created_at`, `updated_at` |
| `ingest_state` | `stream TEXT` (`live`, `backfill`) | `covered_until`, `walk_stop_ts`, `resume_cursor`, `updated_at` |
| `job_runs` | `id BIGSERIAL` | `job`, `started_at`, `finished_at`, `ok BOOL`, `stats JSONB`, `error TEXT` |

`signals.status` is one of `new`, `watching`, `dismissed`, `escalated`.
`signals.severity` is `low` (score 30 to 49), `medium` (50 to 69), `high` (70
and up). Signals scoring below 30 are not stored. Re-evaluating a signal
updates score, features, reasons and outcome but never `status` or `note`. A
stored signal that falls below 30 on re-evaluation is deleted while its
status is `new`; a reviewed one is kept with severity `low`.

## 7. Behavior

### 7.1 Ingest

Trade identity. Rows have no id and identical rows occur. Within one
transaction hash, identical rows `(tx_hash, proxy_wallet, token_id, side,
price, size)` are numbered `dup_seq = 0, 1, ...`. `trade_key` is the first 16
bytes of SHA-256 over those six values plus `dup_seq`, with `price` and `size`
as canonical decimal text (no exponent, no trailing zeros). Numbers are parsed
as `Decimal`, never as `float`.

Complete seconds. All rows of a transaction share one timestamp. A walk only
commits rows of a timestamp once it has seen a row with a smaller timestamp
(or the feed ended), so a transaction is never committed in part. Rows of the
smallest timestamp on a page are carried to the next page.

Walk. Start at the head (no cursor), follow `next_cursor`, stop after the
first page whose smallest timestamp is below `stop_ts`, discard rows below
`stop_ts`.

- Live cycle: `stop_ts = covered_until - INGEST_OVERLAP_SECONDS` (default
  300); on first start `covered_until` is the start time. When the walk
  completes, `covered_until` becomes the newest timestamp the feed served
  (never the local clock, so a lagging feed is not skipped); an empty feed
  leaves it unchanged. Cycles
  repeat every `INGEST_POLL_SECONDS` (default 30).
- Unchanged head: the API serves responses from a cache for up to 300
  seconds, so several cycles in a row see the same head page. When the last
  live walk ran to its end and the newest timestamp of the first page is not
  above `covered_until`, the cycle ends after that one request: nothing is
  stored, `covered_until` stays, and the job run says `head_unchanged`. Rows
  that become visible later come with a new head, whose top timestamp is
  newer; the walk under that head still goes down to `covered_until` minus
  the overlap. The rule does not apply after the first start and after a walk
  that failed or was stopped midway, until a walk has completed.
- Backfill: `stop_ts = now - days`. After each committed page the state row
  stores the cursor of the earliest page that still contributes carried rows
  (an empty string while that is the head page); the last page of a walk sets
  it to `NULL`. `polscan ingest backfill --resume` continues an interrupted
  walk from that cursor, or from the head, down to its original `stop_ts`. If
  the API rejects the stored cursor, the walk restarts from the head; inserts
  are idempotent.

Per committed batch, in one database transaction:

1. Upsert wallets (name, pseudonym, first and last trade time), markets
   (condition id, title, slug, event slug) and tokens (token id, outcome).
2. Ensure the month partitions exist.
3. Insert trades with `ON CONFLICT DO NOTHING RETURNING trade_key`.
4. For rows actually inserted: add to `wallet_token_stats` and to
   `market_daily`.
5. For transactions whose rows were all inserted in this batch: derive
   counterparty pairs and add to `pair_daily`. Two rows: one pair. More than
   two rows: the taker is the row whose size is at least the sum of the
   others and exceeds it by at most 0.01 shares per other row (the bound is
   one-sided because unserved fills below 0.01 shares can only make the
   others fall short; a symmetric bound is ambiguous next to a 0.01-share
   fill); pairs are taker with each other row. A pair's shares and cash are those of the non-taker row (with two
   rows: the row with the larger wallet address). A transaction with one row, with no identifiable taker, or with only
   some rows newly inserted is not paired and is counted (`unpaired_tx`,
   `mixed_tx`).
6. Write `ingest_state`.

Each cycle writes one `job_runs` row with pages, rows fetched, rows inserted,
`unpaired_tx`, `mixed_tx`, HTTP retries, the feed lag in seconds and
`head_unchanged`.

Stop. `polscan ingest run` and `polscan ingest backfill` treat SIGTERM like
Ctrl-C: the open page transaction rolls back and the job run of the
interrupted cycle or backfill is recorded as failed with the error
`interrupted`. The live loop then exits with code 0, an interrupted backfill
with code 1; it can be continued with `--resume`.

HTTP. `429` and `503`: wait `Retry-After` seconds (default 5 when absent, at most 300),
then retry, at most 6 times. Other `5xx` and network errors: retry with
exponential backoff from 1 second, at most 6 times. `4xx` other than `429`:
raise. A failed cycle is logged in `job_runs` and the loop continues.

### 7.2 Enrich

- Market metadata: for new markets, and once a day for markets that are
  still unresolved and traded in the last 30 days, call Gamma
  `/markets/keyset` with up to 90 condition ids and `closed=any`; then Gamma
  `/events/keyset` for the event ids to store tags. A market Gamma does not
  return keeps its feed title and gets `meta_fetched_at` set, so it is not
  asked again for 24 hours.
- Resolutions: for unresolved tokens of markets traded in the last 30 days,
  call `/v2/tokens` (up to 50 token ids) for `resolved` and `final_price`,
  then `/v2/resolutions` (up to 20 condition ids, only ids of 66 characters)
  for `resolved_at`. A token counts as resolved only once `/v2/tokens` reports
  it with a `final_price`; `/v2/resolutions` can be minutes ahead. Rows of
  `v1_ctf` markets carry no `resolved_at`; the reader takes the row's
  `last_update_timestamp` there. Further fallback for `resolved_at`: Gamma
  `closedTime`, then the time of the check. A market
  is re-checked every 10 minutes when it has no `end_date` or its `end_date`
  is less than a day away or past, otherwise every 6 hours. Markets can
  resolve well before their `end_date` (observed on the live API), so the end
  date only sets the polling pace.
- Wallets: for wallets with `stats_requested_at` newer than
  `stats_fetched_at`, call `/v2/user-stats` and `/v2/activity`
  (`type=DEPOSIT`, `exclude_deposits_withdrawals=false`, `start=1`) and store
  join date, distinct markets, realized PnL, volume and deposits (the feed
  can serve several deposit rows for one transaction; they are summed). Detectors
  request stats for a wallet when it has none or they are older than 24
  hours. A wallet the API does not know is marked as fetched; detectors then
  fall back to the wallet's first trade time and to the number of markets it
  traded in the scanner's own data.
- One pass: up to 5 calls of 500 markets, then up to 5 calls of 1000 tokens,
  then up to 10 calls of 20 wallets, each call in its own transaction. The
  market and resolution steps repeat their call while it finds something and
  no batch fails; the wallet step repeats until nothing is due. What is left
  waits for the next pass.

### 7.3 Detectors

All numbers below are setting defaults (call P8). Scores are integers from 0
to 100, rounded half up. The insider detector runs every 5 minutes, the skill
detector once per hour, the wash detector once per UTC day for the two
preceding days. `polscan detect run --once --full` re-evaluates everything,
including every past day of `pair_daily`; run it after a backfill.

Insider-style position (`detector = insider`, one signal per wallet and token).
Candidates: `wallet_token_stats` rows with `buy_cash - sell_cash >= 5000`
that changed since the last run (by `updated_at`), or whose token resolved
since the last run. A row that already has a signal stays a candidate when it
falls below 5000 and is then scored 0.
A candidate whose wallet has no stats, or stats older than 24 hours, gets
`stats_requested_at` set and is evaluated on a later run. Points:

| Feature | Rule | Points |
| - | - | - |
| Fresh wallet | wallet age at the first fill in this token (first fill minus `join_date`; without a join date see below): up to 1 day / 7 days / 30 days | 25 / 18 / 8 |
| Concentration | `distinct_markets` up to 3 / up to 10 | 20 / 10 |
| Long shot | average buy price (`buy_cash / buy_shares`) up to 0.20 / 0.40 / 0.60 | 20 / 12 / 5 |
| Size | net cash at least 50,000 / 20,000 / 5,000 | 15 / 10 / 5 |
| Timing | share of buy cash within the short window before `resolved_at` at least 0.5; else within the long window at least 0.5; unresolved or lifetime unknown: 0 | 10 / 5 |
| Funding | deposits in the 48 hours before the first fill at least 0.8 times buy cash | 10 |

Timing windows. The short window is 24 hours and the long one 72 hours, but
each is at most a share of the market's lifetime (`resolved_at` minus
`start_date`): 0.1 for the short and 0.3 for the long window. A market of at
least 10 days has the full windows; in a market of 24 hours they are its
last 2.4 and 7.2 hours, so that a buy is not "shortly before the resolution"
merely because the market is short. A market without a start date (not yet
described by the enrich loop, or unknown to the market API), or whose start
date is not before its resolution, has no lifetime: the feature gives no
points and no reason. A position is not evaluated again when its market's
start date arrives; `--full` does that. The reason names the window and,
when it was cut, the lifetime. Gamma's start date is when the market was
created: the 5 minute markets are created about 24 hours before they
resolve (median 24.1 hours on 2026-12-22), so their windows are 2.4 and 7.2
hours, not seconds.

Fresh wallet without a join date. The API reports `join_date: null` for some
wallets (25 of 620 fetched on 2026-12-17; 24 of them had more distinct
markets at the API, 3 to 53,572, than in the scanner's two days of data).
For such a wallet the age counts from
`first_trade_ts`, the first trade in the scanner's own data, only when the
API's `distinct_markets` is not larger than the number of markets the scanner
has stored for the wallet, so that nothing points to a history before the
scanner's data; otherwise the feature gives no points and no reason. A wallet
without statistics (unknown to the API, or a failed fetch) has no such count
and its age counts from `first_trade_ts`. In both cases the reason names the
first trade the scanner has seen, not a wallet age.

Score is the sum (maximum 100). `outcome` is `open` while unresolved, `won`
when `final_price = 1`, `lost` when `final_price = 0`, `split` otherwise. A
`lost` signal's score is multiplied by 0.25, which puts it below the storage
threshold of 30: lost positions disappear from the list unless a reviewer
already changed their status.

Abnormally successful wallet (`detector = skill`, one signal per wallet).
Two kinds of markets are left out first, because a high win rate there has
an ordinary explanation. Markets with one of the tags in
`skill_excluded_tags` (`up-or-down`, `crypto-prices`, `5M`, `15M`, `1H`;
exact slugs): their result follows a public price within minutes or hours,
so the fastest trader wins. And markets in which the wallet bought more
than one outcome, each for at least `buy_cash >= 100`, whether or not it
sold again: that is market making or arbitrage, not a bet on one result. A
market without tags (not yet described) cannot be recognised and counts.
From the rest take the wallet's resolved tokens with `final_price` 0 or 1,
net shares above 0 and `buy_cash >= 100`; keep one per event (largest
`buy_cash`). With `p` the
average buy price of each: `expected = sum(p)`, `variance = sum(p * (1 - p))`,
`z = (wins - expected) / sqrt(variance)`. Events are Gamma event ids; a market
without one counts as its own event. Signal when positions are at least
20, `z >= 3.0` and profit (`net_shares * final_price - (buy_cash -
sell_cash)`, summed over the kept positions) is at least 5000. Score: `50 +
5 * (z - 3)`, where 3 is the `z` threshold setting, clamped to 0..100: 70
(severity `high`) at `z = 7`, 100 from `z = 13`. With 10 per standard
deviation every wallet from `z = 8` scored 100 (three of the first three on
2026-12-22, at 8.0, 10.4 and 13.0). The last reason of a signal says which
markets are not counted.

Wash and self trading (`detector = wash_self` and `wash_pair`, one signal per
pair and day), from `pair_daily` summed over markets for a completed UTC day:

- Self: `wallet_lo = wallet_hi` with cash at least 1000. Score `60 + 40 *
  min(1, cash / 20000)`.
- Pair: at least 20 fills and cash at least 5000 between two different
  wallets, and for each of the two the pair's cash is at least 0.5 of that
  wallet's total paired cash that day. Score `50 + 25 * (min_share - 0.5) /
  0.5 + 25 * min(1, cash / 50000)`.

### 7.4 Web interface

All pages server-rendered; filters and paging through HTMX partial requests;
lists page by keyset, 50 rows.

- Dashboard `/`: ingest lag and rows per hour (24 hours), last run per job,
  `mixed_tx` and `unpaired_tx` counts, funnel (trades 24 hours, active wallets
  24 hours, candidates evaluated, signals by severity, signals reviewed),
  chart of signals per day by detector, chart of open signals by detector and
  severity, top 20 wallets by highest open signal (chart and table).
- Signals `/signals`: filter by detector, severity, status (`open` means new
  or watching), outcome, tag, date range, minimum score; sort by score or
  time, descending or ascending.
- Signal `/signals/{id}`: features and reasons, the trades behind it, links to
  wallet and market, form to set status and note.
- Wallet `/wallets/{address}`: profile and stats, signals, positions per
  token, chart of daily buy and sell cash, deposits, top counterparties, link
  to the Polymarket profile.
- Market `/markets/{condition_id}`: metadata, tags, resolution, chart of
  hourly average trade price per outcome, largest positions, flagged wallets.
- Trades `/trades`: filter by wallet, market, side, minimum cash, time range.
  Without a wallet or market filter the time range is limited to 24 hours.
- Search `/search?q=`: an address (full or prefix of at least 6 characters),
  wallet name or pseudonym, market title or slug (trigram indexes).
- Statistics `/stats?days=`: for 1, 7, 30 or 90 UTC days (today included):
  totals (volume, trade rows, markets traded, signals created), volume by tag
  (chart of the 15 largest, table of the 50 largest), volume per day, volume
  per day of the 5 largest tags, signals by tag and detector, the 20 markets
  with the highest volume. Volume is half of `market_daily.shares`: the
  shares matched, which is the figure Polymarket reports as the volume of a
  market. A market counts for each of its tags, so the figures by tag overlap;
  the page says so and states which share of the volume is in markets with a
  tag. No query of these pages reads `trades`. The window is aggregated per
  market once per request (a temporary table dropped at commit); measured on
  2.3 million `market_daily` rows, the page for 90 days takes about 0.9
  seconds.
- Market list `/markets?days=&tag=`: the 100 markets with the highest volume
  in the period, optionally of one tag (slug), with their open signals.
- Charts: a bar or point that stands for a list links to it (a tag to its
  markets, a day or hour to its trades, a detector, severity or day to its
  signals, a wallet to its page). Links are paths of this site only. Each
  chart has the same numbers and links as a table next to it.
- Tables: a table that holds all the rows it shows sorts in the browser when
  a column header is selected (`static/sort.js`). The signal list sorts on
  the server by score or time, in both directions, over all pages. The trade
  list stays newest first; sorting it in the browser orders the rows of the
  page shown, and the page says so.
- One dark colour scheme (`static/app.css`). The chart colours are custom
  properties in a fixed order chosen so that neighbouring series stay apart
  for readers with a colour vision deficiency; at most five series per chart.
- Every page with signals shows the line: "Signals are statistical
  indicators for manual review, not evidence of wrongdoing."
- Wallet names, market titles and notes are untrusted text: templates escape
  everything, there is no inline JavaScript, responses carry a
  `Content-Security-Policy` of `default-src 'self'; img-src 'self' data:;
  object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors
  'none'` together with `X-Frame-Options: DENY`, `X-Content-Type-Options:
  nosniff`, `Referrer-Policy: same-origin`, `Cross-Origin-Opener-Policy:
  same-origin` and `Cross-Origin-Resource-Policy: same-origin` (no framing by
  another site, no probing of its pages as resources), and
  a state-changing request with a foreign `Origin` header is refused. A
  request whose `Host` header is not `localhost`, `127.0.0.1` or the
  configured `POLSCAN_WEB_HOST` is answered with 400, which stops DNS
  rebinding. The interface has no login, so these are its only protection
  against a hostile web page opened in the same browser.

## 8. Constraints

- Code, comments, identifiers, commit messages and documentation in English.
  No emojis, no em-dashes, ASCII punctuation only in source files.
- Tests must pass without network access; live API tests are opt-in
  (`pytest -m live`).
- No secrets are needed. Configuration comes from environment variables with
  the prefix `POLSCAN_` and a `.env` file.
- The web interface binds to `127.0.0.1` only.

## 9. Known limits and risks

- Late rows: if the API serves a row more than `INGEST_OVERLAP_SECONDS` after
  its block time, the live walk misses it. `polscan ingest backfill --days 1`
  repairs this and can run on a schedule. Rows that arrive late inside an
  already paired transaction are stored but not paired (`mixed_tx`).
- Downtime longer than the feed's window (up to two months) leaves a
  permanent gap in the bare feed.
- The feed leaves out fills smaller than 0.01 shares (`filter_amount`
  defaults to 0.01 and cannot be switched off), so "every fill" means every
  fill of at least 0.01 shares.
- A live walk that has to catch up after long downtime is not resumable: if
  it fails it restarts from the head. Inserts are idempotent, so this costs
  time, not correctness.
- The taker and pairing rules were verified on a small live sample. The live
  contract tests re-check them; a failing check must stop pairing work, not
  be worked around.
- One person may use several wallets. The API merges wallets of one account in
  `user=` reads, but separate accounts are not linked in version 1.
- Detector defaults are heuristics. Expect false positives, especially market
  makers and fast traders on short crypto markets in the `skill` detector.
- The `wash_pair` rule measures concentration, not round trips: `pair_daily`
  stores no trade direction, so two wallets that trade mostly with each
  other on a day are flagged even when one only buys and the other only
  sells. Example: one order that takes 20 or more resting orders of a single
  maker in a thin market, when neither wallet has other sizeable fills that
  day. Check the direction of the trades on the signal page.
- The `skill` statistic leans toward false positives in four ways. (a) A
  position sold completely before resolution is not counted, so a wallet that
  sells its losers and holds its winners looks better than it is: 20 held
  winners bought at 0.50 give z = 4.5 and score 65, whatever was lost on
  positions closed earlier. (b) The position of an event is chosen by total
  buy cash, which includes purchases made after the price moved: a wallet that
  holds several outcomes of an event and adds to the leading one is counted
  with the winner. (c) Profit is summed over the kept positions only, not over
  the other tokens of the same events, so a hedged wallet's profit is
  overstated. (d) z assumes a normal distribution. When nearly all positions
  were bought close to 1.00 the variance is tiny and one long shot is enough:
  19 wins at 0.999 plus one win at 0.05 give z = 3.8 for an outcome with
  probability 0.05. The reasons show wins, positions and expected wins, so a
  reviewer can recognize these patterns.
- The insider detector's wallet features are approximations: `distinct_markets`
  is the wallet's count when its statistics were last fetched, not at the time
  of the trade, and for a wallet without statistics (unknown to the API, or a
  failed fetch) the wallet age counts from the first trade the scanner has
  seen, so such a wallet can look younger than it is, most of all on a
  database with little history. For a wallet with statistics but without a
  join date the comparison of the API's market count with the scanner's own
  decides: a wallet with a history before the scanner's data gets no fresh
  wallet points, also when it really is new and one of its markets is missing
  in the scanner's data. The API's count is up to a day old while the
  scanner's count is current, so a wallet with a short history before the
  scanner's data can pass the comparison until its statistics are fetched
  again.
- The insider timing feature says nothing in markets that live only hours or
  days: every buy in a market that opens and resolves within 24 hours falls
  into the 24 hours before the resolution, so each buyer there gets the full
  timing points. The feature does not look at the market's lifetime.
- The insider detector scores one wallet and one token at a time. A wallet
  that holds both outcomes of a market, or opposite outcomes in related
  markets, can appear with one signal per token; the positions are not netted.
- Enrichment after a backfill takes hours, not minutes: one pass handles at
  most 2,500 markets, 5,000 tokens and 200 wallets (README, "Enrich": about 2
  hours for 2 days of history). In steady state the resolution step can be
  the limit: tokens of markets that end within a day, or whose end date is
  unknown, are due every 10 minutes, and when more are due than a pass
  checks, each is checked less often and its resolution is recorded later.
- A full detect pass (`--full`) issues one statement per candidate position
  and runs in one transaction per detector: 2,000,000 positions with 60,000
  candidates took 1 to 2 minutes in a test (13 times the candidate share
  seen on real data).
- The trade explorer can be slow for a wallet or market with millions of
  trades, because `trades` is indexed by `(wallet_id, ts)` and
  `(token_id, ts)` only: it walks the wallet's or market's trades from the
  newest until it has 51 matches, so a filter that matches few of them (a
  high minimum cash, a wallet together with a market) reads the whole history
  unless a time range is given (measured: 0.4 s for a wallet with 3 million
  trades and no match). The trades of an `insider` signal (one wallet in one
  token) are found the same way. The charts are bounded instead: the wallet's
  daily cash and the market's hourly prices read at most the newest 100,000
  trades (per token for the market) and show a shorter period for busier
  wallets and markets.
- The API is public but governed by Polymarket's terms of service. This tool
  only reads; the owner is responsible for how the results are used.

## 10. Delivery

Three plans, each ending in working, tested software:

1. `docs/superpowers/plans/2026-12-17-plan-1-foundation-ingestion.md`
2. `docs/superpowers/plans/2026-12-17-plan-2-enrichment-detection.md`
3. `docs/superpowers/plans/2026-12-17-plan-3-web-interface.md`

Plan 1 creates the complete database schema and the test factories for every
table. Plans 2 and 3 both depend on plan 1 only and can run in parallel after
it: plan 3 is built and tested against seeded data. Both add services to
`docker-compose.yml`, sections to `README.md` and commands to `cli.py`, and
plan 3 adds dependencies (`pyproject.toml`, `uv.lock`); whoever merges second
keeps both additions and regenerates `uv.lock`.
