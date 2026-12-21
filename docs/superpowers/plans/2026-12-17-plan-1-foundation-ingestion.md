# Polymarket Scanner Plan 1: Foundation and Trade Ingestion

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. If the Superpowers plugin is not installed, follow `CLAUDE.md` in the repository root instead: one task at a time, test first, commit per task.

**Goal:** A Python project that stores every fill of the public Polymarket trade feed in PostgreSQL exactly once, keeps per-wallet and per-pair aggregates, and survives restarts and API errors.

**Architecture:** A synchronous `httpx` client reads cursor pages of `GET /v2/trades?taker_only=false`. Pure functions give each row a deterministic key and derive counterparty pairs per transaction. A walker commits only complete timestamps, one database transaction per page, and records its progress so a walk can resume. The whole database schema of the project is created here so plans 2 and 3 can run in parallel afterwards.

**Tech Stack:** Python 3.12+, uv, httpx, SQLAlchemy 2 Core, Alembic, psycopg 3, pydantic-settings, Typer, pytest, ruff, PostgreSQL 16, Docker Compose.

**Spec:** `docs/superpowers/specs/2026-12-17-polymarket-scanner-design.md` (sections 5, 6, 7.1, 8). API facts: `docs/reference/polymarket/api-notes.md`. Read both before Task 1.

## Global Constraints

- Code, comments, identifiers, commit messages and docs in English. ASCII only in source files: no emojis, no em-dashes.
- Use Data API v2 only (`/v2/...`, cursor pagination, snake_case). Data API v1 was retired on 2026-11-02.
- Parse every JSON number from the API as `Decimal`; never `float` for price, size or cash.
- Default test run needs no network: `uv run pytest` must pass offline. Tests that call the real API carry `@pytest.mark.live` and are deselected by default.
- Database tests run against real PostgreSQL 16 at `POLSCAN_TEST_DATABASE_URL`; no SQLite, no mocks of the database.
- Stay below 5 requests per second per host; honor `Retry-After`.
- All settings come from environment variables with prefix `POLSCAN_`.
- Test layout: pytest runs with `pythonpath = ["tests"]` and `--import-mode=importlib` (set in `pyproject.toml`). Shared test modules live directly in `tests/` and are imported as plain modules (`from helpers import ...`, `from factories import ...`, `from ingest_fakes import ...`, `from enrich_fakes import ...`); test directories have no `__init__.py`; helper module names are unique across the whole `tests/` tree.
- A task is done when `uv run ruff check . && uv run ruff format --check . && uv run pytest` passes and the work is committed.
- Commit messages: imperative subject line, no tool signature lines such as "Generated with ...".

## Review Focus

1. Fully identical rows inside one transaction: both must be stored, and re-reading the page must not add a third. Test in Task 4 and Task 5.
2. A transaction whose rows straddle a page boundary: stored once, complete, and paired once. Test in Task 6.
3. A backfill killed between pages: after restart the tables equal those of an uninterrupted run. Test in Task 6.
4. API answers `429` with `Retry-After`, or is down for a whole cycle: the request is retried after the stated delay; a failed cycle is recorded and the loop goes on. Tests in Task 3 and Task 6.
5. First trade of a new month arrives before its partition exists: the insert succeeds. Test in Task 5.
6. An empty page that still has a `next_cursor`: the walk continues. Test in Task 6.

---

### Task 1: Project scaffold, settings, development database

**Files:**
- Create: `pyproject.toml`, `.gitignore`, `.env.example`, `Makefile`, `docker-compose.yml`, `scripts/dev_db.sh`
- Create: `src/polscan/__init__.py`, `src/polscan/config.py`, `src/polscan/cli.py`
- Test: `tests/test_config.py`, `tests/test_cli.py`

**Interfaces:**
- Produces: `polscan.config.Settings` (pydantic-settings, `env_prefix="POLSCAN_"`, reads `.env`, `extra="ignore"` so that keys of other settings classes in the same `.env` do not raise) with exactly these fields and defaults:
  - `database_url: str = "postgresql+psycopg://polscan:polscan@localhost:5432/polscan"`
  - `test_database_url: str = "postgresql+psycopg://polscan:polscan@localhost:5432/polscan_test"`
  - `data_api_base: str = "https://data-api.polymarket.com/v2"`
  - `gamma_api_base: str = "https://gamma-api.polymarket.com"`
  - `http_min_interval_seconds: float = 0.5` (each process throttles on its own; ingest and enrich both call `data-api.polymarket.com`, and 0.5 keeps their sum below 5 requests per second)
  - `http_max_retries: int = 6`
  - `ingest_poll_seconds: int = 30`
  - `ingest_overlap_seconds: int = 300`
  - `ingest_page_limit: int = 1000`
  - `retention_months: int | None = Field(default=None, ge=1)`
  - `web_host: str = "127.0.0.1"`, `web_port: int = 8000`
- Produces: `polscan.config.get_settings() -> Settings` (cached).
- Produces: `polscan.cli.app` (Typer) registered as console script `polscan`, with empty sub-apps `ingest`, `db`.
- Produces: `make check` runs ruff check, ruff format check and pytest; `make db` runs `scripts/dev_db.sh`.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_config.py
def test_defaults():
    s = Settings(_env_file=None)
    assert s.ingest_overlap_seconds == 300
    assert s.ingest_page_limit == 1000
    assert s.data_api_base.endswith("/v2")
    assert s.retention_months is None
    assert s.web_host == "127.0.0.1"

def test_env_override(monkeypatch):
    monkeypatch.setenv("POLSCAN_INGEST_POLL_SECONDS", "5")
    assert Settings(_env_file=None).ingest_poll_seconds == 5

# tests/test_cli.py
def test_help_lists_groups():
    result = CliRunner().invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "ingest" in result.output and "db" in result.output
```

- [x] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_config.py tests/test_cli.py -v`
Expected: FAIL (package `polscan` does not exist).

- [x] **Step 3: Create the project**

`pyproject.toml`: `src` layout, `requires-python = ">=3.12"`, runtime dependencies httpx, sqlalchemy, alembic, psycopg[binary], pydantic-settings, typer; dev group pytest, ruff. Pytest config: `testpaths = ["tests"]`, markers `live` and `db`, `addopts = "-m 'not live'"`. Ruff: line length 100, rule sets E, F, I, UP, B. Ruff format excludes `*.md` (ruff 0.17 also formats code blocks in Markdown, which would rewrite the plans). Pin dependency versions by committing `uv.lock`.

- [x] **Step 4: Write `scripts/dev_db.sh` and `docker-compose.yml`**

`docker-compose.yml`: service `db` (`postgres:16`, user, password and database `polscan`, named volume, port `127.0.0.1:5432:5432`, healthcheck with `pg_isready -h 127.0.0.1`: over TCP, because on its first start the image initializes the database on a temporary server that answers on the unix socket only; a socket check would report it ready and `migrate` would find port 5432 closed. Changed on 2026-12-21 after a first start failed that way).
`scripts/dev_db.sh` (idempotent, exit code 0 on success): if `docker compose` can reach a daemon, `docker compose up -d --wait db`; otherwise start the locally installed cluster (`service postgresql start`). In both cases ensure role `polscan` (password `polscan`, `CREATEDB`) and databases `polscan` and `polscan_test` owned by it exist, then print the two URLs.

- [x] **Step 5: Verify**

Run: `make db && make check`
Expected: both URLs printed; ruff clean; 3 tests pass.

- [x] **Step 6: Commit**

```bash
git add -A && git commit -m "Add project scaffold, settings and development database script"
```

---

### Task 2: Database schema, migrations, partitions, test fixtures

**Files:**
- Create: `src/polscan/db.py`, `src/polscan/schema.py`, `src/polscan/partitions.py`
- Create: `alembic.ini`, `migrations/env.py`, `migrations/versions/0001_initial.py`
- Modify: `src/polscan/cli.py` (command `polscan db upgrade`)
- Test: `tests/conftest.py`, `tests/factories.py`, `tests/helpers.py`, `tests/test_schema.py`, `tests/test_partitions.py`

**Interfaces:**
- Produces: `polscan.db.get_engine(url: str | None = None) -> sqlalchemy.Engine` (default `get_settings().database_url`). Every connection of the engine runs `SET TIME ZONE 'UTC'`, so casts of a `TIMESTAMPTZ` to `date`, `date_trunc` and the datetimes the driver returns are UTC whatever the server's default time zone is (added in review; all three plans bucket by UTC day or hour).
- Produces: `polscan.schema.metadata` and one `sqlalchemy.Table` per table of spec section 6, named exactly: `wallets`, `markets`, `tokens`, `tags`, `market_tags`, `trades`, `wallet_token_stats`, `pair_daily`, `wallet_deposits`, `signals`, `ingest_state`, `job_runs`. Columns and keys as in spec section 6.
- Produces: `polscan.partitions.ensure_month_partition(conn: Connection, table: str, month: datetime.date) -> None` (table is `"trades"` or `"pair_daily"`; partition name `<table>_yYYYYmMM`; no-op when it exists) and `drop_expired_partitions(conn: Connection, table: str, keep_months: int, today: datetime.date) -> list[str]` (drops partitions wholly older than `keep_months` full months before `today`'s month, returns their names). Also public in the same module: `PARTITIONED_TABLES = ("trades", "pair_daily")`, `partition_name(table: str, month: datetime.date) -> str` and `list_partitions(conn: Connection, table: str) -> list[str]` (sorted names). The month of a `trades` row is the month of its UTC date; partition bounds are written in UTC.
- Produces (tests): fixtures `engine` (session scope: refuses any database whose name does not start with `polscan_test`, then drops and recreates schema `public` in the test database, runs `alembic upgrade head`), `conn` (function scope: connection in a transaction that is rolled back), `clean_db` (function scope: truncates every table after the test, for tests that commit).
- Produces (tests): `tests/factories.py` with `make_trade_row(**overrides) -> TradeRow` (added in Task 3) and database helpers that insert one row with sensible defaults and return its id: `add_wallet(conn, **cols) -> int`, `add_market(conn, **cols) -> int`, `add_token(conn, market_id, **cols) -> int`, `add_trade(conn, wallet_id, token_id, **cols) -> None` (creates the partition when missing), `add_wallet_token_stats(conn, wallet_id, token_id, **cols) -> None`, `add_pair_daily(conn, **cols) -> None`, `add_signal(conn, wallet_id, **cols) -> int` (default `dedup_key` is a fresh UUID, default detector `insider`, score 50, severity `medium`), `add_job_run(conn, job, **cols) -> int`. Further helpers: `add_deposit(conn, wallet_id, **cols) -> None`, `add_tag(conn, market_id, **cols) -> int` (upserts the tag and links it to the market), `set_ingest_state(conn, stream, **cols) -> None`. Every helper generates unique values for unique columns that the caller does not pass.
- Produces (tests): `tests/helpers.py`, used by the tests of all three plans:
  - constants `T = 1_797_500_000` (epoch seconds), `NOW = datetime.fromtimestamp(T, UTC)`, timedeltas `SEC`, `MIN`, `HOUR`, `DAY`; wallet addresses `W1 < W2 < W3`; transaction hashes `TX0` to `TX5`; condition ids `C1` to `C3`.
  - `one(conn, sql, **params) -> tuple` (exactly one row), `all_rows(conn, sql, **params) -> list[tuple]`, `fetch_all(engine, sql, **params) -> list[tuple]`, `count(engine_or_conn, table) -> int`.
  - `require_test_database(url) -> None` (raises `RuntimeError` unless the database name starts with `polscan_test`; the `engine` fixture and `truncate_all` call it first).
  - `truncate_all(engine) -> None` (`TRUNCATE ... RESTART IDENTITY` on every table, then drops every partition of `trades` and `pair_daily`, so that the schema again equals the migration; `clean_db` calls it), `covered_until(engine) -> int` (epoch seconds of `ingest_state('live')`), `snapshot(engine) -> dict[str, list[tuple]]`: sorted rows of `trades`, `wallet_token_stats` (without `updated_at`) and `pair_daily` with wallet addresses, token id strings and condition ids in place of surrogate ids.
  - `row(ts: int, tx: str, wallet: str, **overrides) -> TradeRow` (added in Task 3, wraps `make_trade_row`).

Schema details the spec table does not fix:
- `trades` and `pair_daily` are declared with `postgresql_partition_by="RANGE (ts)"` and `"RANGE (day)"`; the migration creates no partitions.
- Extension `pg_trgm`; GIN trigram indexes on `wallets.name`, `wallets.pseudonym`, `markets.title`, `markets.slug`; btree `text_pattern_ops` index on `wallets.address`.
- Indexes: `trades (wallet_id, ts)`, `trades (token_id, ts)`, `wallet_token_stats (token_id)`, `wallet_token_stats (updated_at)`, `pair_daily (day, wallet_hi)`, `signals (detector, score DESC)`, `signals (wallet_id)`, `signals (market_id)`, `signals (created_at)`, `tokens (market_id)`, `job_runs (job, started_at DESC)`.
- `tokens.resolved_recorded_at` and `markets.last_trade_ts` are `TIMESTAMPTZ NULL`.
- `tokens.resolved` is `BOOLEAN NOT NULL DEFAULT false`; `markets.closed` is `BOOLEAN NOT NULL DEFAULT false`; the amount and count columns of `wallet_token_stats` and `pair_daily` are `NOT NULL DEFAULT 0`.
- `wallet_token_stats.updated_at TIMESTAMPTZ NOT NULL DEFAULT now()` (set to `now()` by every insert or update; plan 2 selects changed rows by it).
- `wallet_deposits.tx_hash` is `BYTEA`, like `trades.tx_hash`.
- `pair_daily.wallet_lo` and `wallet_hi` are wallet ids (`wallets.id`), ordered by id, not by address.
- `pair_daily` key is `(day, wallet_lo, wallet_hi, market_id)` with check `wallet_lo <= wallet_hi`.
- `signals.status` default `'new'` with a check constraint on the four values; `signals.severity` check on `low`, `medium`, `high`.
- Foreign keys from dimension to dimension tables only (`tokens.market_id`, `market_tags`, `signals.wallet_id`); none on `trades`, `wallet_token_stats`, `pair_daily`.

Column choices made while implementing (later tasks rely on them):
- Every money, price and share column is `NUMERIC` without precision or scale (exact; a price has up to 10 decimals, a size up to 6, their product up to 16). `tokens.token_id` is `NUMERIC(78, 0)`. `trades.price`, `size`, `cash_usd` and `wallet_deposits.usdc` are `NOT NULL`.
- `markets.condition_id` is `TEXT NOT NULL` with no length or format check: the 66-character and the 64-character form are both stored as received (lowercased by the reader).
- `ingest_state.covered_until` and `walk_stop_ts` are `TIMESTAMPTZ NULL` that hold whole seconds; `resume_cursor` is `TEXT NULL`; `updated_at` is `TIMESTAMPTZ NOT NULL DEFAULT now()`. Code that works in epoch seconds (Task 6) converts at the database boundary with `datetime.fromtimestamp(seconds, UTC)` and `int(value.timestamp())`; the round trip is exact.
- `markets.gamma_market_id` and `markets.event_id` are `BIGINT NULL`; `tags.id` is `INTEGER` (the Gamma id, not generated); `wallets.join_date` is `TIMESTAMPTZ NULL`; `wallets.distinct_markets` and `tokens.outcome_index` are `INTEGER NULL`.
- Text columns from the feed and from Gamma are nullable: `wallets.name`, `wallets.pseudonym`, `markets.title`, `slug`, `event_slug`, `resolution_status`, `tokens.outcome`, `tags.label`, `tags.slug`. `tokens.market_id` is `NOT NULL`.
- `signals`: `detector`, `dedup_key`, `wallet_id`, `score SMALLINT` (no range check) and `severity` are `NOT NULL`; `related_wallet_id`, `market_id`, `token_id`, `window_day`, `outcome` and `note` are nullable; `features JSONB NOT NULL DEFAULT '{}'`, `reasons JSONB NOT NULL DEFAULT '[]'`; `created_at` and `updated_at` are `TIMESTAMPTZ NOT NULL DEFAULT now()`. There is no `reviewed_at` column.
- `job_runs`: `job` and `started_at` are `NOT NULL`, `finished_at` and `error` nullable, `ok BOOLEAN NOT NULL` (the row is written once, when the job ends), `stats JSONB NOT NULL DEFAULT '{}'`.
- No triggers: an `updated_at` default applies to inserts only, so every `UPDATE` of `wallet_token_stats`, `signals` and `ingest_state` sets `updated_at` itself.
- Constraint names: `uq_wallets_address`, `uq_markets_condition_id`, `uq_tokens_token_id`, `uq_signals_detector_dedup_key`, `ck_signals_status`, `ck_signals_severity`, `ck_pair_daily_wallet_order`.
- `test_model_matches_migration` compares tables, columns, types, nullability, indexes, unique constraints and foreign keys. Primary keys, check constraints, server defaults and partitioning are outside what `compare_metadata` sees; change those in `schema.py` and in the migration together.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_schema.py
EXPECTED = {"wallets", "markets", "tokens", "tags", "market_tags", "trades", "wallet_token_stats",
            "pair_daily", "wallet_deposits", "signals", "ingest_state", "job_runs"}

def test_migration_creates_all_tables(engine):
    assert EXPECTED <= set(sqlalchemy.inspect(engine).get_table_names())

def test_model_matches_migration(engine):
    # alembic autogenerate against the migrated database finds nothing to do
    with engine.connect() as c:
        diff = compare_metadata(MigrationContext.configure(c), metadata)
    assert diff == []

def test_signal_status_is_constrained(conn):
    wallet_id = add_wallet(conn)
    with pytest.raises(sqlalchemy.exc.IntegrityError):
        add_signal(conn, wallet_id, status="bogus")

# tests/test_partitions.py
def test_ensure_is_idempotent(conn):
    ensure_month_partition(conn, "trades", date(2026, 12, 1))
    ensure_month_partition(conn, "trades", date(2026, 12, 17))
    names = conn.execute(text("SELECT relname FROM pg_class WHERE relname LIKE 'trades_y%' AND relkind = 'r'")).scalars().all()
    assert names == ["trades_y2026m12"]

def test_drop_expired_keeps_recent(conn):
    for m in (date(2026, 9, 1), date(2026, 10, 1), date(2026, 11, 1), date(2026, 12, 1)):
        ensure_month_partition(conn, "trades", m)
    dropped = drop_expired_partitions(conn, "trades", keep_months=2, today=date(2026, 12, 17))
    assert dropped == ["trades_y2026m09"]
```

- [x] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_schema.py tests/test_partitions.py -v`
Expected: FAIL (modules missing).

- [x] **Step 3: Implement `db.py`, `schema.py`, the migration, `partitions.py`, the fixtures and factories**

Write the migration by hand from `schema.py` (partitioned tables and the extension need explicit SQL); `test_model_matches_migration` keeps the two in step. Declare the trigram and pattern indexes in `schema.py` as well, so that the comparison comes back empty.

- [x] **Step 4: Verify**

Run: `make check`
Expected: all tests pass.

- [x] **Step 5: Commit**

```bash
git add -A && git commit -m "Add database schema, migration, partition helpers and test fixtures"
```

---

### Task 3: HTTP client and trade feed reader

**Files:**
- Create: `src/polscan/polymarket/__init__.py`, `src/polscan/polymarket/http.py`, `src/polscan/polymarket/types.py`, `src/polscan/polymarket/data_api.py`
- Create: `scripts/record_fixtures.py`, `tests/fixtures/data_api/trades_page_1.json`, `tests/fixtures/data_api/trades_page_2.json`
- Modify: `tests/factories.py` (`make_trade_row`), `tests/helpers.py` (`row`)
- Test: `tests/polymarket/test_http.py`, `tests/polymarket/test_data_api_trades.py`, `tests/live/test_trades_contract.py`

**Interfaces:**
- Produces: `class ApiError(Exception)` with `__init__(self, status: int, code: str | None, message: str)` and the same three attributes; `class CursorRejected(ApiError)`.
- Produces: `class ApiClient` with `__init__(self, base_url: str, *, min_interval: float = 0.2, max_retries: int = 6, transport: httpx.BaseTransport | None = None, sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic)`, `get_json(self, path: str, params: Sequence[tuple[str, str]] = ()) -> Any`, attribute `retries: int`. Sends `Accept-Encoding: gzip` and `User-Agent: polscan`. Decodes with `json.loads(text, parse_float=Decimal)`.
- Produces: `@dataclass(frozen=True, slots=True) class TradeRow` with fields `proxy_wallet: str` (lowercased), `side: str` (`"BUY"`/`"SELL"`), `token_id: str`, `condition_id: str` (lowercased), `size: Decimal`, `price: Decimal`, `timestamp: int`, `transaction_hash: str` (lowercased), `title: str`, `slug: str`, `event_slug: str`, `outcome: str`, `outcome_index: int`, `name: str`, `pseudonym: str`.
- Produces: `@dataclass(frozen=True) class TradePage` with `rows: list[TradeRow]`, `next_cursor: str | None`, `request_cursor: str | None`.
- Produces: `class DataApi` with `__init__(self, client: ApiClient, *, page_limit: int = 1000)` and `fetch_trades_page(self, cursor: str | None = None) -> TradePage` (always sends `taker_only=false`; sends `limit` only when `cursor` is `None`). A `400` answer to a request that carried a cursor raises `CursorRejected`.
- Produces: `make_trade_row(**overrides) -> TradeRow` with defaults: wallet `0x` + `"a" * 40`, side `BUY`, token `"1"`, condition `0x` + `"c" * 64`, size `Decimal("10")`, price `Decimal("0.5")`, timestamp `1_797_500_000`, transaction hash `0x` + `"1" * 64`, outcome `"Yes"`, index 0, empty strings elsewhere.

Retry rules (spec 7.1): `429` or `503` waits `Retry-After` seconds (5 when absent or not a finite number of seconds, for example an HTTP date) and retries; other `5xx` and `httpx.TransportError` retry after 1, 2, 4, 8, 16, 32 seconds; at most `max_retries` retries, then `ApiError` with the last HTTP status, or with status 0 when no response was received. Other `4xx` raise at once with `code` and `message` from the JSON error body. Before each request wait until `min_interval` has passed since the previous one.

- [x] **Step 1: Record fixtures**

`scripts/record_fixtures.py` fetches two consecutive pages of `/v2/trades?taker_only=false&limit=50` and writes them to the two fixture files through `ascii_json(body: bytes) -> bytes`, which leaves the content unchanged and only spells characters outside ASCII as `\uXXXX` escapes (repository rule: ASCII files only; number literals keep their exact text). Run it once: `uv run python scripts/record_fixtures.py`. If the network refuses `data-api.polymarket.com`, stop and report; do not hand-write fixtures.

- [x] **Step 2: Write the failing tests**

```python
# tests/polymarket/test_http.py  (transport = httpx.MockTransport, sleep recorded in a list)
def test_429_waits_retry_after_then_succeeds():
    # responses: 429 with Retry-After: 7, then 200 {"data": []}
    assert client.get_json("/x") == {"data": []}
    assert sleeps == [7.0] and client.retries == 1

def test_503_without_header_waits_default():
    assert sleeps == [5.0]

def test_500_backs_off_exponentially_then_raises():
    # always 500, max_retries=3
    with pytest.raises(ApiError) as e: client.get_json("/x")
    assert e.value.status == 500 and sleeps == [1.0, 2.0, 4.0]

def test_400_raises_immediately_with_code():
    # body {"error": "bad", "code": "invalid_request", "retryable": false, "trace_id": "t"}
    assert e.value.code == "invalid_request" and sleeps == []

def test_numbers_are_decimal():
    # body {"data": [{"price": 0.8200000001}]}
    assert client.get_json("/x")["data"][0]["price"] == Decimal("0.8200000001")

def test_min_interval_is_respected():
    # clock fake: two calls 0.05 s apart with min_interval=0.2
    assert sleeps == [pytest.approx(0.15)]

# tests/polymarket/test_data_api_trades.py  (fixtures served by MockTransport)
def test_first_page_parses_rows():
    page = api.fetch_trades_page()
    assert len(page.rows) == 50 and page.request_cursor is None and page.next_cursor
    r = page.rows[0]
    assert isinstance(r.price, Decimal) and r.side in {"BUY", "SELL"}
    assert r.proxy_wallet == r.proxy_wallet.lower() and len(r.transaction_hash) == 66

def test_first_request_params():
    assert sent_params == {"taker_only": "false", "limit": "1000"}

def test_cursor_request_omits_limit():
    api.fetch_trades_page("abc")
    assert sent_params == {"taker_only": "false", "cursor": "abc"}

def test_rejected_cursor_raises_cursor_rejected():
    # 400 invalid_request on a cursor request
    with pytest.raises(CursorRejected): api.fetch_trades_page("stale")

# tests/live/test_trades_contract.py  (@pytest.mark.live, real API, 3 pages of 1000)
def test_feed_is_sorted_descending(): ...
def test_every_transaction_with_more_than_two_rows_has_one_size_sum_taker():
    # share of such transactions with exactly one row r with
    # 0 <= r.size - sum(other sizes) <= 0.01 * (number of other rows) must be >= 0.99
    # (the pairing rule of Task 4; observed 2026-12-17: 1005 of 1005 and 304 of 304)
def test_condition_ids_are_hex_of_66_or_64_chars():
    # every id matches 0x + 64 hex or 0x + 62 hex (combo markets), and more than half of the
    # rows carry the 66-character form (observed 98.9 to 99.7 percent). Ingest stores the id
    # as opaque text; plan 2 leaves the 64-character ids out of /v2/resolutions.
```

- [x] **Step 3: Run to verify failure**

Run: `uv run pytest tests/polymarket -v`
Expected: FAIL (modules missing).

- [x] **Step 4: Implement `http.py`, `types.py`, `data_api.py`, `make_trade_row`**

- [x] **Step 5: Verify offline and live**

Run: `make check`
Expected: all pass.
Run: `uv run pytest -m live tests/live/test_trades_contract.py -v`
Expected: 3 passed. If a live test fails, stop and report the numbers; the pairing rule in Task 4 depends on it.

- [x] **Step 6: Commit**

```bash
git add -A && git commit -m "Add Polymarket HTTP client and trade feed reader"
```

---

### Task 4: Trade keys and counterparty pairing (pure functions)

**Files:**
- Create: `src/polscan/ingest/__init__.py`, `src/polscan/ingest/keys.py`, `src/polscan/ingest/pairing.py`
- Test: `tests/ingest/test_keys.py`, `tests/ingest/test_pairing.py`

**Interfaces:**
- Consumes: `TradeRow`, `make_trade_row`.
- Produces: `canonical_decimal(d: Decimal) -> str` (plain notation, no exponent, no trailing zeros, `"0"` for zero).
- Produces: `compute_trade_key(row: TradeRow, dup_seq: int) -> bytes`: first 16 bytes of SHA-256 of the UTF-8 text `"|".join([transaction_hash, proxy_wallet, token_id, side, canonical_decimal(price), canonical_decimal(size), str(dup_seq)])`.
- Produces: `@dataclass(frozen=True) class KeyedTrade` with `row: TradeRow`, `dup_seq: int`, `trade_key: bytes`; `key_trades(rows: Sequence[TradeRow]) -> list[KeyedTrade]` (same order as input; `dup_seq` counts earlier identical rows).
- Produces: `@dataclass(frozen=True) class Pair` with `wallet_lo: str`, `wallet_hi: str`, `condition_id: str`, `shares: Decimal`, `cash: Decimal`; `pair_transaction(rows: Sequence[TradeRow]) -> list[Pair] | None`.

Pairing rule (spec 7.1 step 5). `rows` are all rows of one transaction hash.
- Fewer than 2 rows: `None`.
- Exactly 2 rows: one pair. The "other" row is the one with the larger `(proxy_wallet, token_id)`.
- More than 2 rows: the taker is the row with `0 <= size - sum(remaining sizes) <= 0.01 * (len(rows) - 1)`. At most one row can satisfy this. No such row: `None`. One pair per remaining ("other") row. The bound is one-sided on purpose: the feed leaves out fills below 0.01 shares, so the served other rows can only fall short of the taker. A symmetric bound (`abs(...)`) also accepts the row next to a 0.01-share fill and returned two candidates for 3 of 1005 live transactions on 2026-12-17 (sizes 10.01, 0.01, 10.0); in all 1005 the taker's size equaled the sum exactly.
- For each pair: `wallet_lo, wallet_hi = sorted((taker_or_first.proxy_wallet, other.proxy_wallet))`, `condition_id = other.condition_id`, `shares = other.size`, `cash = other.size * other.price`.

- [x] **Step 1: Write the failing tests**

```python
# tests/ingest/test_keys.py
def test_canonical_decimal():
    assert canonical_decimal(Decimal("12.50")) == "12.5"
    assert canonical_decimal(Decimal("1E+2")) == "100"
    assert canonical_decimal(Decimal("0.0000001")) == "0.0000001"
    assert canonical_decimal(Decimal("0.0")) == "0"

def test_key_is_16_bytes_and_stable_across_number_spelling():
    a = make_trade_row(size=Decimal("12.5")); b = make_trade_row(size=Decimal("12.50"))
    assert len(compute_trade_key(a, 0)) == 16
    assert compute_trade_key(a, 0) == compute_trade_key(b, 0)

def test_identical_rows_get_increasing_dup_seq():
    rows = [make_trade_row(), make_trade_row(), make_trade_row(side="SELL")]
    keyed = key_trades(rows)
    assert [k.dup_seq for k in keyed] == [0, 1, 0]
    assert len({k.trade_key for k in keyed}) == 3

# tests/ingest/test_pairing.py   (W1 < W2 < W3 are wallet addresses)
def test_two_rows_make_one_pair():
    rows = [make_trade_row(proxy_wallet=W2, size=Decimal("10"), price=Decimal("0.3")),
            make_trade_row(proxy_wallet=W1, size=Decimal("10"), price=Decimal("0.7"), token_id="2")]
    assert pair_transaction(rows) == [Pair(W1, W2, rows[0].condition_id, Decimal("10"), Decimal("3.0"))]

def test_taker_is_row_equal_to_sum_of_others():
    rows = [make_trade_row(proxy_wallet=W1, size=Decimal("119"), price=Decimal("0.26")),
            make_trade_row(proxy_wallet=W2, size=Decimal("94"), price=Decimal("0.74"), token_id="2"),
            make_trade_row(proxy_wallet=W3, size=Decimal("25"), price=Decimal("0.74"), token_id="2")]
    pairs = pair_transaction(rows)
    assert [(p.wallet_lo, p.wallet_hi, p.shares) for p in pairs] == [(W1, W2, Decimal("94")), (W1, W3, Decimal("25"))]
    assert pairs[0].cash == Decimal("69.56")

def test_self_trade_pair_has_equal_wallets():
    rows = [make_trade_row(proxy_wallet=W1), make_trade_row(proxy_wallet=W1, side="SELL")]
    p = pair_transaction(rows)[0]
    assert p.wallet_lo == p.wallet_hi == W1

def test_small_fill_next_to_the_taker_is_not_a_second_taker():
    # seen live: with a symmetric tolerance the 10.0 row (10.0 vs 10.01 + 0.01) would qualify too
    rows = [make_trade_row(proxy_wallet=W1, size=Decimal("10.01"), price=Decimal("0.997")),
            make_trade_row(proxy_wallet=W2, size=Decimal("0.01"), price=Decimal("0.002"), token_id="2"),
            make_trade_row(proxy_wallet=W3, size=Decimal("10.0"), price=Decimal("0.003"), token_id="2")]
    pairs = pair_transaction(rows)
    assert [(p.wallet_lo, p.wallet_hi, p.shares) for p in pairs] == [(W1, W2, Decimal("0.01")), (W1, W3, Decimal("10.0"))]

def test_no_identifiable_taker_returns_none():
    rows = [make_trade_row(proxy_wallet=w, size=Decimal("5")) for w in (W1, W2, W3)]
    assert pair_transaction(rows) is None

def test_single_row_returns_none():
    assert pair_transaction([make_trade_row()]) is None
```

- [x] **Step 2: Run to verify failure**

Run: `uv run pytest tests/ingest/test_keys.py tests/ingest/test_pairing.py -v`
Expected: FAIL (modules missing).

- [x] **Step 3: Implement `keys.py` and `pairing.py`**

- [x] **Step 4: Verify**

Run: `make check`
Expected: all pass.

- [x] **Step 5: Commit**

```bash
git add -A && git commit -m "Add deterministic trade keys and counterparty pairing"
```

---

### Task 5: Batch store

**Files:**
- Create: `src/polscan/ingest/store.py`
- Test: `tests/ingest/test_store.py`

**Interfaces:**
- Consumes: `key_trades`, `pair_transaction`, `ensure_month_partition`, schema tables, fixtures `conn`.
- Produces: `@dataclass class BatchStats` with integer fields `rows`, `inserted`, `paired_tx`, `unpaired_tx`, `mixed_tx` (all default 0) and `__add__`.
- Produces: `store_batch(conn: Connection, rows: Sequence[TradeRow]) -> BatchStats`. `rows` must hold complete transactions. Runs inside the caller's transaction and performs steps 1 to 5 of spec 7.1: upsert wallets (`name`, `pseudonym`, `first_trade_ts` least, `last_trade_ts` greatest), markets (`condition_id`, `title`, `slug`, `event_slug`, `last_trade_ts` greatest), tokens (`token_id`, `market_id`, `outcome`, `outcome_index`), with the text rules below; ensure partitions for every month present; insert trades with `ON CONFLICT DO NOTHING RETURNING trade_key`; add only the inserted rows to `wallet_token_stats`; pair transactions whose rows were all inserted (`paired_tx`), count transactions where only some were inserted (`mixed_tx`) and those where `pair_transaction` returned `None` (`unpaired_tx`); add pairs to `pair_daily` (day is the UTC date of the timestamp; `wallet_lo` and `wallet_hi` are the two wallets' ids as `least(id_a, id_b)` and `greatest(id_a, id_b)`, whatever the order of their addresses; `market_id` is the id of the pair's `condition_id`). Every insert or update of `wallet_token_stats` sets `updated_at = now()`. `cash_usd = size * price`, `side` is 1 for `BUY` and -1 for `SELL`. Use one multi-row statement per table, not one statement per row.

Rules of the upserts (review of Task 5, 2026-12-17):
- An empty feed string is stored as `NULL` (wallet `name`, `pseudonym`; market `title`, `slug`, `event_slug`; token `outcome`). An empty value never replaces a stored one.
- Within one batch the value of the newest row with a non-empty value is used, per wallet, market and token.
- Wallet `name`/`pseudonym` and market `title`/`slug`/`event_slug`: the batch's value replaces the stored one only when the batch's newest timestamp for that wallet or market is at or after the stored `last_trade_ts`. An older batch fills a stored `NULL` and changes nothing else. A walk commits its newest page first and a backfill runs behind the live loop; without this rule the oldest rows would have the last word.
- Tokens: `market_id` is set on insert and never changed; a non-empty `outcome` and the `outcome_index` of the batch replace the stored ones.
- Each statement de-duplicates its keys before the upsert (one input row per wallet, market, token, `(wallet_id, token_id)` and `(day, wallet_lo, wallet_hi, market_id)`), because `ON CONFLICT DO UPDATE` cannot touch a row twice in one statement.
- A missing partition is created inside a savepoint. When another process creates the same partition at the same moment, the statement fails with SQLSTATE `42P07` (or `23505` from the catalog) after waiting; the savepoint is rolled back and the batch goes on, the partition being there now.
- Lock order, so that the live loop and a backfill cannot deadlock: wallets, markets, tokens, partitions, trades, `wallet_token_stats`, `pair_daily`, and inside each table in key order (`ORDER BY` of the `INSERT ... SELECT`). This holds for callers that call `store_batch` once per database transaction, as the walker of Task 6 does.
- A transaction of which some rows were stored by an earlier batch (`mixed_tx`): its new rows are added to `wallet_token_stats` once, and no pair is added or changed for it.
- Further tests in `tests/ingest/test_store.py` beyond the list below: trade columns, sell side stats, `updated_at`, taker pairs, summed pairs, pair market, unpaired counts, the text rules above, many rows of the same keys in one batch, a session time zone other than UTC, a mixed transaction, concurrent creation of one partition, and a comparison of `trades`, `wallet_token_stats`, `pair_daily` and the dimension timestamps with a reference written in plain Python (class `Reference`), for the two recorded feed pages and for seeded random batches stored whole, in small batches, twice, and with transactions stored in part first.

- [x] **Step 1: Write the failing tests**

```python
def _count(conn, table): return conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()

def test_stores_rows_dimensions_and_stats(conn):
    rows = [make_trade_row(proxy_wallet=W1, side="BUY", size=Decimal("10"), price=Decimal("0.3")),
            make_trade_row(proxy_wallet=W2, side="SELL", size=Decimal("10"), price=Decimal("0.3"))]
    stats = store_batch(conn, rows)
    assert (stats.rows, stats.inserted, stats.paired_tx) == (2, 2, 1)
    assert _count(conn, "trades") == 2 and _count(conn, "wallets") == 2
    assert _count(conn, "markets") == 1 and _count(conn, "tokens") == 1
    buy = conn.execute(text("SELECT buy_shares, buy_cash, n_fills FROM wallet_token_stats s "
                            "JOIN wallets w ON w.id = s.wallet_id WHERE w.address = :a"), {"a": W1}).one()
    assert buy == (Decimal("10"), Decimal("3.0"), 1)
    assert conn.execute(text("SELECT n_fills, cash_usd FROM pair_daily")).one() == (1, Decimal("3.0"))

def test_second_store_of_same_batch_changes_nothing(conn):
    rows = [make_trade_row(proxy_wallet=W1), make_trade_row(proxy_wallet=W2, side="SELL")]
    store_batch(conn, rows)
    stats = store_batch(conn, rows)
    assert (stats.inserted, stats.paired_tx, stats.mixed_tx) == (0, 0, 0)
    assert _count(conn, "trades") == 2
    assert conn.execute(text("SELECT sum(n_fills) FROM wallet_token_stats")).scalar_one() == 2
    assert conn.execute(text("SELECT sum(n_fills) FROM pair_daily")).scalar_one() == 1

def test_pair_is_ordered_by_wallet_id_not_address(conn):
    store_batch(conn, [make_trade_row(proxy_wallet=W2, transaction_hash=TX0)])       # W2 gets the smaller id
    store_batch(conn, [make_trade_row(proxy_wallet=W1), make_trade_row(proxy_wallet=W2, side="SELL")])
    lo, hi = conn.execute(text("SELECT wallet_lo, wallet_hi FROM pair_daily")).one()
    ids = dict(conn.execute(text("SELECT address, id FROM wallets")).all())
    assert (lo, hi) == (ids[W2], ids[W1]) and lo < hi

def test_identical_rows_are_both_stored(conn):
    rows = [make_trade_row(proxy_wallet=W1), make_trade_row(proxy_wallet=W1), make_trade_row(proxy_wallet=W2, size=Decimal("20"), side="SELL")]
    assert store_batch(conn, rows).inserted == 3
    assert store_batch(conn, rows).inserted == 0

def test_late_row_in_known_transaction_is_stored_but_not_paired(conn):
    first = [make_trade_row(proxy_wallet=W1), make_trade_row(proxy_wallet=W2, side="SELL")]
    store_batch(conn, first)
    stats = store_batch(conn, first + [make_trade_row(proxy_wallet=W3, side="SELL")])
    assert (stats.inserted, stats.mixed_tx, stats.paired_tx) == (1, 1, 0)
    assert conn.execute(text("SELECT sum(n_fills) FROM pair_daily")).scalar_one() == 1

def test_month_boundary_creates_partitions(conn):
    dec_31 = 1_798_761_599  # 2026-12-31 23:59:59 UTC
    rows = [make_trade_row(timestamp=dec_31, transaction_hash=TX1), make_trade_row(timestamp=dec_31 + 1, transaction_hash=TX2)]
    assert store_batch(conn, rows).inserted == 2
    assert _count(conn, "trades_y2026m12") == 1 and _count(conn, "trades_y2027m01") == 1

def test_wallet_times_and_names(conn):
    store_batch(conn, [make_trade_row(timestamp=200, name="old")])
    store_batch(conn, [make_trade_row(timestamp=100, name="", transaction_hash=TX2)])
    w = conn.execute(text("SELECT name, extract(epoch from first_trade_ts), extract(epoch from last_trade_ts) FROM wallets")).one()
    assert (w[0], int(w[1]), int(w[2])) == ("old", 100, 200)
    assert int(conn.execute(text("SELECT extract(epoch from last_trade_ts) FROM markets")).scalar_one()) == 200

def test_unlabeled_outcome_and_empty_title_are_accepted(conn):
    assert store_batch(conn, [make_trade_row(outcome="", outcome_index=999, title="")]).inserted == 1

def test_empty_batch(conn):
    assert store_batch(conn, []) == BatchStats()
```

- [x] **Step 2: Run to verify failure**

Run: `uv run pytest tests/ingest/test_store.py -v`
Expected: FAIL (`store` missing).

- [x] **Step 3: Implement `store_batch`**

- [x] **Step 4: Verify**

Run: `make check`
Expected: all pass.

- [x] **Step 5: Commit**

```bash
git add -A && git commit -m "Add idempotent batch store with wallet and pair aggregates"
```

---

### Task 6: Walker, ingest state, job log, CLI

**Files:**
- Create: `src/polscan/jobs.py`, `src/polscan/ingest/walker.py`, `src/polscan/ingest/runner.py`
- Modify: `src/polscan/cli.py` (`polscan ingest run`, `polscan ingest backfill --days N`, `polscan ingest backfill --resume`)
- Test: `tests/ingest_fakes.py`, `tests/test_jobs.py`, `tests/ingest/test_walker.py`, `tests/ingest/test_runner.py`

**Interfaces:**
- Consumes: `store_batch`, `BatchStats`, `TradePage`, `TradeRow`, `CursorRejected`, `DataApi`, fixtures `engine`, `clean_db`.
- Produces: `polscan.jobs.job_run(engine: Engine, job: str, *, now: datetime | None = None) -> ContextManager[dict]`: yields a mutable `stats` dict; `started_at` is `now` when given, else the wall clock (callers that receive a `now` pass it on, which keeps schedules testable); on exit inserts one `job_runs` row (`ok` true, or false with `error` set to the exception text, then re-raises). Every `BaseException` is recorded, so a stop by Ctrl-C or SIGTERM leaves a row too; a `KeyboardInterrupt` is recorded with the error text `interrupted`. `polscan.jobs.last_ok_start(conn: Connection, job: str) -> datetime | None`.
- Produces: `class TradeSource(Protocol)` with `fetch_trades_page(self, cursor: str | None = None) -> TradePage`.
- Produces: `@dataclass class WalkResult` with `pages: int`, `stats: BatchStats`, `top_ts: int | None`, `completed: bool` (false only when the walk ended at an unchanged head, see `unchanged_top_ts`).
- Produces: `run_walk(engine: Engine, source: TradeSource, *, stream: str, stop_ts: int, resume_cursor: str | None = None, unchanged_top_ts: int | None = None) -> WalkResult` and the constant `polscan.ingest.walker.HEAD = ""` (added in review). `HEAD` is the stored `resume_cursor` of an unfinished walk whose carried rows begin on the head page; the API answers an empty cursor with `400`, so the value cannot collide with a real cursor. `ingest_state.resume_cursor` is therefore `NULL` exactly when the stream's last walk ran to its end, and `run_walk` accepts `None` and `HEAD` alike as "start at the head". With `unchanged_top_ts`, a first page whose newest timestamp is not above it ends the walk at once: nothing is stored, the state row is not touched, and the result has `pages = 1`, `stats.rows` = rows of that page, `completed = False`.
- Produces: `run_live_cycle(engine: Engine, source: TradeSource, settings: Settings, now: int, *, retry_counter: Callable[[], int] = lambda: 0) -> WalkResult` (`retry_counter` returns the HTTP client's running retry total; the CLI passes `lambda: client.retries`), `run_backfill(engine: Engine, source: TradeSource, days: int, now: int, *, resume: bool = False) -> WalkResult`, `run_live_loop(engine, source, settings, *, sleep=time.sleep, clock=time.time, max_cycles: int | None = None, retry_counter: Callable[[], int] = lambda: 0) -> None` (`retry_counter` is passed on to every cycle; added while implementing, because the loop is how the CLI runs cycles).
- Produces (added while implementing): in `polscan.ingest.walker`, `@dataclass(frozen=True) class StreamState` (`covered_until`, `walk_stop_ts` in epoch seconds, `resume_cursor`), `read_state(conn, stream) -> StreamState | None` and `write_state(conn, stream, **cols)` (upsert; time columns in epoch seconds; columns not passed keep their value; sets `updated_at`). The runner and the CLI use them.
- Produces (tests): `FakeSource(pages: list[list[TradeRow]], *, fail_on_call: int | None = None, reject_cursors: set[str] = frozenset())`; page `i` is requested with cursor `None` for `i == 0` and `f"c{i}"` otherwise; `next_cursor` is `f"c{i + 1}"` or `None` on the last page; attribute `calls: list[str | None]`. `fail_on_call` is the zero-based index of the request that raises `ApiError(500, None, "fake")`; a cursor in `reject_cursors` raises `CursorRejected`.

Walk algorithm (`run_walk`):

```
carry = []; cursor = resume_cursor or None; carry_cursor = cursor; top_ts = None
loop:
    page = source.fetch_trades_page(cursor)
    if page.rows:
        top_ts = max(top_ts or 0, max(r.timestamp for r in page.rows))
        min_ts = min(r.timestamp for r in page.rows)
    if first page and unchanged_top_ts is not None and page.rows and top_ts <= unchanged_top_ts:
        return WalkResult(pages=1, stats=BatchStats(rows=len(page.rows)), top_ts=top_ts, completed=False)
    last = page.next_cursor is None or (page.rows and min_ts < stop_ts)
    rows = carry + page.rows
    if last:
        complete, carry = rows, []
    elif not page.rows:
        complete = []                      # empty page with a next cursor: keep carry, keep walking
    else:
        complete = [r for r in rows if r.timestamp > min_ts]
        if not (carry and carry[0].timestamp == min_ts):
            carry_cursor = page.request_cursor
        carry = [r for r in rows if r.timestamp == min_ts]
    complete = [r for r in complete if r.timestamp >= stop_ts]
    one transaction: store_batch(conn, complete); upsert ingest_state(stream) with
        walk_stop_ts = stop_ts, resume_cursor = None if last else (carry_cursor or HEAD)
    if last: return WalkResult(completed=True, ...)
    cursor = page.next_cursor
```

- `run_live_cycle`: reads `ingest_state('live')`; a missing row or a `NULL` `covered_until` means `covered_until = now`. That start value is written to the state row before the walk, together with `resume_cursor = HEAD`, so a failed first cycle does not move the start of coverage forward (spec 7.1: on first start `covered_until` is the start time) and the state says that no walk has run to its end yet. Walks with `stop_ts = covered_until - settings.ingest_overlap_seconds` and no resume cursor. On completion sets `covered_until = top_ts` (the newest timestamp the feed served, not the local clock, so a lagging feed is not skipped); when the feed was empty (`top_ts is None`) `covered_until` stays as it was. Wraps the cycle in `job_run(engine, "ingest_live", now=...)` with stats `pages`, `rows`, `inserted`, `paired_tx`, `unpaired_tx`, `mixed_tx`, `http_retries` (increase of `retry_counter()` during the cycle), `lag_seconds` (`now - top_ts`, `None` for an empty feed), `head_unchanged` (see the next item).
- Unchanged head (planner decision in review, 2026-12-17): the Data API serves every response from a cache for up to 300 seconds, so cycles 30 seconds apart see the same head page several times, and walking the overlap again reads the same cached pages. `run_live_cycle` therefore passes `unchanged_top_ts = covered_until` to `run_walk` when the stored `resume_cursor` is `NULL`, that is, when the last live walk ran to its end. A first page whose newest timestamp is not above `covered_until` then ends the cycle after that one request: nothing is stored, `covered_until` stays, and the job run is ok with `pages = 1`, `rows` as read, `inserted = 0`, `lag_seconds = now - top_ts` and `head_unchanged = true` (false in every other cycle). Why this is safe: `covered_until` moves only when a walk completed from its head down to `covered_until - overlap`, rows that become visible later come with a new head, and a new head has a newer top timestamp (about 20 rows per second). The skip never changes the state, so the next walk under a newer head still goes down to the old `covered_until` minus the overlap. The rule does not apply while `resume_cursor` is not `NULL`: after the first start (`covered_until` is then the local start time, not the top of a head that a walk covered) and after a walk that failed or was stopped midway. The marker is stored, so a restarted process decides the same way. One window remains: a process killed between the last page transaction (which clears the marker) and the `covered_until` update leaves the old `covered_until` with a cleared marker; the next walk then starts when the head is newer than that value and still goes down to it minus the overlap, so rows are stored later, not lost. Tests: `test_unchanged_head_ends_the_cycle_after_one_page`, `test_older_head_than_the_watermark_is_unchanged_too`, `test_new_head_is_walked_down_to_the_overlap`, `test_head_below_the_start_time_is_walked_until_a_walk_has_completed`, `test_first_cycle_that_fails_before_any_page_leaves_the_walk_unfinished`, `test_unfinished_walk_is_repeated_under_a_head_that_is_not_newer`.
- Partitions ahead of time: `run_live_cycle` calls `ensure_month_partition` for the current and the next UTC month of `now`, for `trades` and `pair_daily`, in a short transaction of its own before the walk. Creating a partition takes an ACCESS EXCLUSIVE lock on the parent table until commit; doing it ahead of time in an otherwise empty transaction keeps that lock out of the page transactions. Test: `test_live_cycle_creates_partitions_for_this_and_next_month`.
- Call `store_batch` at most once per database transaction (its lock order relies on that).
- Guards in `run_walk`: raise `RuntimeError` after 20 consecutive empty pages, and when a page's `next_cursor` equals the cursor it was requested with.
- `run_backfill`: with `resume=False` it first writes `walk_stop_ts = now - days * 86400` and `resume_cursor = HEAD` to `ingest_state('backfill')` (from then on `--resume` continues this walk, not an older unfinished one), then walks from the head. With `resume=True` it needs an `ingest_state('backfill')` row with a `resume_cursor` (otherwise it raises `ValueError`), ignores `days`, and continues from that cursor with the stored `walk_stop_ts`; the cursor `HEAD` (a walk stopped while rows of its first page were still carried, or before its first page) continues from the head. On `CursorRejected` it sets the cursor to `HEAD` and restarts from the head with the same stored `walk_stop_ts`, once: a cursor rejected during that second walk fails the job, and the stored cursor keeps the walk resumable. Job name `ingest_backfill`.
- A rejected cursor in a live walk fails the cycle like any other API error: the pages above it are stored (inserts are idempotent), `covered_until` does not move, and the next cycle starts at the head again.
- `run_live_loop`: runs cycles `ingest_poll_seconds` apart; an exception in a cycle is logged and the loop continues; `KeyboardInterrupt` is not caught and ends the loop after the job run of the interrupted cycle was recorded. Once per UTC day (and at every start), when `retention_months` is set, it calls `drop_expired_partitions` for `trades` and `pair_daily` in a transaction of its own before the cycle; a failure is logged and tried again in the next cycle.
- Stop signal (planner decision in review): `polscan ingest run` and `polscan ingest backfill` install a SIGTERM handler that raises `KeyboardInterrupt` (`cli._stop_on_sigterm`), so `docker compose stop` ends them the way Ctrl-C does: the open page transaction rolls back and the running job is recorded with `ok` false and the error `interrupted`. `ingest run` then logs `live ingest stopped` and exits with code 0; an interrupted backfill prints how to resume and exits with code 1.
- `ingest_state.covered_until` and `walk_stop_ts` are `TIMESTAMPTZ` columns (Task 2). The walker and the runner work in epoch seconds and convert when they read and write the state row: `datetime.fromtimestamp(seconds, UTC)` and `int(value.timestamp())`.

- [x] **Step 1: Write the failing tests**

```python
# tests/test_jobs.py
def test_job_run_records_success_and_failure(engine, clean_db):
    with job_run(engine, "x") as stats: stats["n"] = 3
    with pytest.raises(RuntimeError):
        with job_run(engine, "x"): raise RuntimeError("boom")
    rows = fetch_all(engine, "SELECT ok, stats->>'n', error FROM job_runs ORDER BY id")
    assert rows == [(True, "3", None), (False, None, "boom")]

# tests/ingest/test_walker.py   (T, W1.., TX0.., row, count, fetch_all, snapshot, truncate_all from tests/helpers.py)
def test_transaction_split_across_pages_is_stored_and_paired_once(engine, clean_db):
    pages = [[row(T + 2, TX1, W1), row(T + 1, TX2, W1)],
             [row(T + 1, TX2, W2), row(T, TX3, W1)],
             [row(T - 50, TX4, W1)]]
    result = run_walk(engine, FakeSource(pages), stream="backfill", stop_ts=T)
    assert result.completed and result.pages == 3 and result.top_ts == T + 2
    assert count(engine, "trades") == 4                       # TX4 is below stop_ts
    assert fetch_all(engine, "SELECT n_fills FROM pair_daily") == [(1,)]

def test_feed_end_commits_carry(engine, clean_db):
    pages = [[row(T + 1, TX1, W1), row(T, TX2, W1)]]          # single page, no next cursor
    assert run_walk(engine, FakeSource(pages), stream="backfill", stop_ts=0).stats.inserted == 2

def test_empty_page_with_next_cursor_does_not_stop_the_walk(engine, clean_db):
    pages = [[row(T + 1, TX1, W1)], [], [row(T, TX2, W1)]]
    result = run_walk(engine, FakeSource(pages), stream="backfill", stop_ts=0)
    assert result.pages == 3 and result.stats.inserted == 2

def test_one_second_spanning_three_pages_keeps_the_cursor_where_it_began(engine, clean_db):
    pages = [[row(T + 2, TX0, W1), row(T + 1, TX1, W1)],
             [row(T + 1, TX1, W2), row(T, TX2, W1)],          # second T begins here (cursor "c1")
             [row(T, TX2, W2)],
             [row(T, TX2, W3), row(T - 1, TX3, W1)],
             [row(T - 99, TX4, W1)]]
    src = FakeSource(pages, fail_on_call=3)                   # the fourth request raises
    with pytest.raises(ApiError): run_walk(engine, src, stream="backfill", stop_ts=T - 10)
    assert fetch_all(engine, "SELECT resume_cursor FROM ingest_state WHERE stream = 'backfill'") == [("c1",)]
    assert count(engine, "trades") == 3                       # TX0 and both TX1 rows; second T is still carried

def test_resume_after_crash_equals_uninterrupted_run(engine, clean_db):
    pages = [[row(T + 3, TX1, W1), row(T + 2, TX2, W1)], [row(T + 2, TX2, W2), row(T + 1, TX3, W1)],
             [row(T + 1, TX3, W2), row(T, TX4, W1)], [row(T - 99, TX5, W1)]]
    with pytest.raises(ApiError): run_walk(engine, FakeSource(pages, fail_on_call=2), stream="backfill", stop_ts=T)
    cursor = fetch_all(engine, "SELECT resume_cursor FROM ingest_state")[0][0]
    assert cursor == "c1"
    run_walk(engine, FakeSource(pages), stream="backfill", stop_ts=T, resume_cursor=cursor)
    interrupted = snapshot(engine)   # sorted rows of trades, wallet_token_stats, pair_daily
    truncate_all(engine)
    run_walk(engine, FakeSource(pages), stream="backfill", stop_ts=T)
    assert snapshot(engine) == interrupted

# Added in review, tests/ingest/test_walker.py: a three-row transaction over three pages
# (test_second_spanning_three_pages_is_stored_complete_and_paired_once), a page of one second
# (test_page_of_a_single_second_commits_nothing_and_keeps_the_cursor), an empty page inside a
# split transaction (test_empty_page_inside_a_split_transaction_keeps_the_carry), the head marker
# (test_walk_stopped_while_head_rows_are_carried_stores_the_head_marker), rows and state in one
# transaction (test_rows_and_state_of_a_page_are_one_transaction), and two tests that kill a walk
# of a 16-row feed at every request and inside every page transaction, resume it from the stored
# cursor and compare snapshot(engine) with the uninterrupted walk
# (test_kill_between_pages_at_every_page_equals_uninterrupted_run,
# test_kill_inside_a_page_transaction_equals_uninterrupted_run).

# tests/ingest/test_runner.py
def test_first_live_cycle_starts_at_now_minus_overlap(engine, clean_db):
    pages = [[row(T - 10, TX1, W1), row(T - 400, TX2, W1)]]
    run_live_cycle(engine, FakeSource(pages), Settings(_env_file=None), now=T)
    assert count(engine, "trades") == 1                       # overlap is 300 seconds
    assert covered_until(engine) == T - 10                  # newest feed timestamp, not the local clock

def test_watermark_advances_only_when_walk_completes(engine, clean_db):
    run_live_cycle(engine, FakeSource([[row(T - 5, TX1, W1), row(T - 999, TX0, W1)]]), settings, now=T)
    later = [[row(T + 60, TX2, W1), row(T + 50, TX3, W1)], [row(T - 999, TX0, W1)]]
    with pytest.raises(ApiError): run_live_cycle(engine, FakeSource(later, fail_on_call=1), settings, now=T + 61)
    assert covered_until(engine) == T - 5
    run_live_cycle(engine, FakeSource(later), settings, now=T + 62)
    assert covered_until(engine) == T + 60 and count(engine, "trades") == 3

def test_empty_feed_keeps_watermark_and_records_no_lag(engine, clean_db):
    set_ingest_state(engine, "live", covered_until=T - 100)
    run_live_cycle(engine, FakeSource([[]]), settings, now=T)
    assert covered_until(engine) == T - 100
    assert fetch_all(engine, "SELECT ok, stats->>'lag_seconds' FROM job_runs") == [(True, None)]

def test_lagging_feed_is_not_skipped(engine, clean_db):
    # first start at T while the feed's newest row is 20 minutes old
    run_live_cycle(engine, FakeSource([[row(T - 1200, TX1, W1)], [row(T - 5000, TX0, W1)]]), settings, now=T)
    assert covered_until(engine) == T - 1200
    run_live_cycle(engine, FakeSource([[row(T - 1100, TX2, W1), row(T - 1200, TX1, W1)], [row(T - 5000, TX0, W1)]]), settings, now=T + 30)
    assert count(engine, "trades") == 2                       # TX1 (inside the overlap) and TX2

def test_endless_empty_pages_raise(engine, clean_db):
    with pytest.raises(RuntimeError): run_walk(engine, FakeSource([[]] * 40 + [[row(T, TX1, W1)]]), stream="backfill", stop_ts=0)

def test_live_cycle_writes_job_run_with_stats(engine, clean_db):
    assert fetch_all(engine, "SELECT job, ok, (stats->>'inserted')::int FROM job_runs") == [("ingest_live", True, 1)]

def test_failed_cycle_is_recorded_and_loop_continues(engine, clean_db):
    # source fails on its first call only; run_live_loop(max_cycles=2, sleep=noop)
    assert fetch_all(engine, "SELECT ok FROM job_runs ORDER BY id") == [(False,), (True,)]

def test_backfill_restarts_from_head_when_cursor_is_rejected(engine, clean_db):
    # ingest_state('backfill') holds resume_cursor "c1" and walk_stop_ts = T; source rejects "c1"
    src = FakeSource(pages, reject_cursors={"c1"})
    result = run_backfill(engine, src, days=1, now=T, resume=True)
    assert result.completed and src.calls[:2] == ["c1", None]
    assert fetch_all(engine, "SELECT extract(epoch from walk_stop_ts)::bigint FROM ingest_state WHERE stream = 'backfill'") == [(T,)]

def test_backfill_resume_without_stored_cursor_is_an_error(engine, clean_db):
    with pytest.raises(ValueError): run_backfill(engine, FakeSource([[]]), days=1, now=T, resume=True)

# Added in review: the unchanged-head tests named above; interrupts
# (test_interrupted_cycle_is_recorded_and_ends_the_loop,
# test_interrupt_inside_a_page_transaction_rolls_the_page_back,
# test_interrupted_backfill_is_recorded_and_resumes_from_the_head,
# test_backfill_stopped_before_its_first_page_is_resumable_with_its_own_stop); rejected cursors
# (test_rejected_cursor_fails_the_live_cycle_and_the_next_starts_at_the_head,
# test_backfill_gives_up_when_the_restarted_walk_is_rejected_too,
# test_backfill_restart_that_fails_at_once_stays_resumable); the commands
# (test_sigterm_is_turned_into_keyboard_interrupt, test_ingest_run_cli_ends_with_exit_code_0_when_stopped,
# test_backfill_cli_ends_with_an_error_code_when_stopped,
# test_backfill_cli_resume_without_unfinished_walk_is_a_plain_error).
# tests/test_jobs.py: test_job_run_records_an_interrupt_and_raises_it_again.
```

- [x] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_jobs.py tests/ingest/test_walker.py tests/ingest/test_runner.py -v`
Expected: FAIL (modules missing).

- [x] **Step 3: Implement `jobs.py`, `walker.py`, `runner.py` and the two CLI commands**

The CLI commands build `ApiClient(settings.data_api_base, min_interval=..., max_retries=...)` and `DataApi(client, page_limit=settings.ingest_page_limit)`. `polscan ingest backfill --days N` (default 7) rejects `N` below 1 or above 62; `--resume` continues the stored walk and cannot be combined with `--days`. When a backfill is started without `--resume` while a stored cursor exists, print one line saying that an unfinished walk exists and how to resume it, then start the new walk. `--resume` without a stored cursor prints `Error: no unfinished backfill walk is stored` and exits with code 1. Both commands call `_stop_on_sigterm()` before they start (see "Stop signal" above).

- [x] **Step 4: Verify offline**

Run: `make check`
Expected: all pass.

- [x] **Step 5: Verify against the real API**

Run: `uv run polscan db upgrade && timeout 150 uv run polscan ingest run; uv run python -c "from polscan.db import get_engine; from sqlalchemy import text; c = get_engine().connect(); print(c.execute(text('select count(*) from trades')).scalar_one(), c.execute(text(\"select ok, stats from job_runs order by id desc limit 1\")).one())"`
Expected: a trade count in the thousands and a last job row with `ok` true. Run the same command again: the count grows and no error appears. If the network refuses the API host, report that instead of skipping silently.

- [x] **Step 6: Commit**

```bash
git add -A && git commit -m "Add resumable feed walker, live ingest loop and backfill command"
```

---

### Task 7: Container images and operator documentation

**Files:**
- Create: `Dockerfile`, `README.md`
- Modify: `docker-compose.yml`

**Interfaces:**
- Consumes: CLI commands `polscan db upgrade`, `polscan ingest run`.
- Produces: Compose services `migrate` (runs `polscan db upgrade` once, depends on healthy `db`) and `ingest` (runs `polscan ingest run`, `restart: unless-stopped`, depends on `migrate` completing). Plans 2 and 3 add the services `enrich`, `detect` and `web` to the same file.
- Constraint from Task 2: `polscan db upgrade` finds `alembic.ini` two directories above `src/polscan/cli.py`, and the wheel contains neither `alembic.ini` nor `migrations/`. The image must therefore hold the whole source tree (`alembic.ini`, `migrations/`, `src/`) in `/app` and keep the default editable project install of `uv sync` (no `--no-editable`, and no `.dockerignore` entry for those paths).

- [x] **Step 1: Write `Dockerfile`** (python 3.12 slim base, install with `uv sync --frozen --no-dev`, non-root user, entrypoint `polscan`) **and add the two services**, each with `POLSCAN_DATABASE_URL` pointing at the `db` service.

- [x] **Step 2: Write `README.md`**: what the tool does and the review-only disclaimer from spec section 1; quick start (`docker compose up -d`, `docker compose run --rm ingest ingest backfill --days 7`); development setup (`make db`, `make check`); settings table from Task 1; expected disk growth (about 1.9 million rows per day as measured on 2026-12-17); how to repair a gap (`polscan ingest backfill --days 1`).

- [x] **Step 3: Verify**

Run: `docker compose config --quiet && docker compose build ingest`
Expected: exit code 0. If no Docker daemon is reachable, run only `docker compose config --quiet` and state in the task report that the image build was not verified.

- [x] **Step 4: Commit**

```bash
git add -A && git commit -m "Add container image, compose services and README"
```

## Done when

- `make check` passes on a fresh clone after `make db`.
- `polscan ingest run` against the real API fills `trades`, `wallet_token_stats` and `pair_daily`, and a second start adds no duplicates.
- Every Review Focus line has its test.
