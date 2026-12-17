# Polymarket Scanner Plan 2: Enrichment and Detection

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. If the Superpowers plugin is not installed, follow `CLAUDE.md` in the repository root instead: one task at a time, test first, commit per task.

**Goal:** Keep market metadata, tags, resolutions and wallet statistics current, and turn the ingested trades into scored, explained signals for insider-style positions, abnormally successful wallets, and wash or self trading.

**Architecture:** Two loops that talk only to PostgreSQL and the public APIs. `enrich` fills dimension tables from Gamma and Data API v2. `detect` selects candidates with SQL over the aggregates plan 1 maintains, scores them with pure functions, and upserts rows into `signals` without touching a reviewer's status or note.

**Tech Stack:** As plan 1. No new runtime dependencies. Test layout as in plan 1 ("Global Constraints"): shared test modules directly in `tests/`, plain-module imports, no `__init__.py` in test directories.

**Spec:** `docs/superpowers/specs/2026-12-17-polymarket-scanner-design.md` (sections 6, 7.2, 7.3). API facts: `docs/reference/polymarket/api-notes.md`.

**Depends on:** plan 1 merged. Uses from plan 1: `ApiClient`, `ApiError`, `DataApi`, `Settings`, `get_engine`, schema tables, `job_run`, `last_ok_start`, fixtures `engine`, `conn`, `clean_db`, and the helpers in `tests/factories.py`.

## Global Constraints

- All constraints of plan 1 apply (English and ASCII only, Data API v2 only, `Decimal` for numbers, offline default tests, real PostgreSQL in tests, below 5 requests per second per host).
- The thresholds, time windows and points of spec section 7.3 are never literals in detector code; they come from `DetectSettings`. The constants of the skill and wash score formulas (50, 10, 60, 40, 25) are named module constants.
- Scores are integers 0 to 100. Rounding is half up.
- Wording in `reasons` describes observations ("Wallet was 0.4 days old at its first fill"); it never states wrongdoing.
- A detector run is idempotent: running it twice on unchanged data changes no row except `updated_at`.

## Review Focus

1. A wallet the API does not know (`/v2/user-stats` answers `data: null`): its candidates are still evaluated, with fallbacks. Tests in Task 3 and Task 5.
2. A market Gamma does not list: enrichment marks it as tried and continues; detectors work without `end_date` and tags. Test in Task 2.
3. A 64-character condition id inside a resolutions batch: skipped, the rest of the batch is still fetched. Test in Task 1.
4. A signal a reviewer already set to `dismissed` with a note is re-evaluated: status and note stay. Test in Task 4.
5. A position with only sells, or a wallet whose positions all have price 0 or 1: no division by zero. Tests in Task 5 and Task 6.
6. A split payout (`final_price` 0.5): outcome `split` in the insider detector, ignored by the skill detector. Tests in Task 5 and Task 6.

---

### Task 1: API readers for tokens, resolutions, user stats, deposits, markets, tags

**Files:**
- Modify: `src/polscan/polymarket/types.py`, `src/polscan/polymarket/data_api.py`, `scripts/record_fixtures.py`
- Create: `src/polscan/polymarket/gamma_api.py`
- Create: `tests/fixtures/data_api/{tokens,resolutions,user_stats,user_stats_unknown,deposits}.json`, `tests/fixtures/gamma/{markets,events}.json`
- Test: `tests/polymarket/test_data_api_reads.py`, `tests/polymarket/test_gamma_api.py`, `tests/live/test_reads_contract.py`

**Interfaces:**
- Produces frozen dataclasses in `types.py`:
  - `TokenInfo(token_id: str, condition_id: str, outcome: str | None, outcome_index: int, resolved: bool, final_price: Decimal | None, event_id: int | None)`
  - `ResolutionInfo(condition_id: str, status: str, resolved_at: datetime | None)`
  - `UserStats(join_date: datetime | None, distinct_markets: int, realized_pnl: Decimal | None, volume_usdc: Decimal | None, raw: dict)`
  - `Deposit(transaction_hash: str, ts: datetime, usdc: Decimal)`
  - `GammaMarket(condition_id: str, gamma_market_id: int, title: str, slug: str, start_date: datetime | None, end_date: datetime | None, closed: bool, closed_time: datetime | None, neg_risk: bool, volume_usd: Decimal | None, liquidity_usd: Decimal | None, resolution_status: str | None, event_id: int | None, event_slug: str | None)`
  - `Tag(id: int, label: str, slug: str)`
- Produces on `DataApi`:
  - `get_tokens(self, token_ids: Sequence[str]) -> list[TokenInfo]`: `GET /tokens?token_id=<csv>`, 50 ids per request. The live API sends `final_price` as a JSON string (`"0.0"`) although the OpenAPI file says number: accept both and convert through `Decimal(str(value))`. Unknown fields are ignored. Token ids the API does not return (combo markets with 64-character condition ids) are simply missing from the result.
  - `get_resolutions(self, condition_ids: Sequence[str]) -> list[ResolutionInfo]`: `GET /resolutions?condition=<csv>`, 20 per request; ids not matching `^0x[0-9a-f]{64}$` are left out before batching. `resolved_at` is the row's `resolved_at`; a row with `status == "resolved"` that lacks it (every `v1_ctf` market, and polymarket-v2 markets at times) gets its `last_update_timestamp` instead, which is RFC 3339 or, on `v1_ctf` rows, epoch seconds as a string. Rows of any other status without `resolved_at` give `None`.
  - `get_user_stats(self, address: str) -> UserStats | None`: `GET /user-stats?user=`; `data: null` gives `None`. `distinct_markets` is the field `trades`; `realized_pnl` and `volume_usdc` come from `all_time_pnl`, which can be `null` for a known user: both are then `None`.
  - `get_deposits(self, address: str, *, max_pages: int = 5) -> list[Deposit]`: `GET /activity` with `user`, `type=DEPOSIT`, `exclude_deposits_withdrawals=false`, `start=1`, `limit=1000`, following cursors (the cursor request repeats the filters and replaces `limit` by `cursor`). The feed serves several DEPOSIT rows for one transaction at times: the result holds one `Deposit` per transaction hash with the summed amount, newest first, so that it fits the key of `wallet_deposits`. When `max_pages` pages do not reach the end, the older rows are left out and a warning is logged.
- Produces `class GammaApi` with `__init__(self, client: ApiClient)`:
  - `get_markets(self, condition_ids: Sequence[str]) -> list[GammaMarket]`: `GET /markets/keyset` with one `condition_ids` parameter per id (90 per request), `closed=any`, `limit=100`, following `next_cursor` (sent back as `after_cursor` with the same filters) until it is absent or a page is empty. 90 and not 100: 100 ids make a URL of 8168 bytes, the CDN answers `414` above 8192, and a cursor adds about 230; a page that is full names a cursor even when nothing follows.
  - `get_event_tags(self, event_ids: Sequence[int]) -> dict[int, list[Tag]]`: `GET /events/keyset` with one `id` parameter per id (50 per request), `closed=any`, `limit=100`.
- All datetimes are timezone-aware UTC. Gamma sends two formats: `2026-12-17T20:00:00Z` and `2026-12-17 11:09:37.221319+00`; parse both.

- [x] **Step 1: Extend `scripts/record_fixtures.py` and record** one real response per fixture file (the recorder replaces the values of the profile fields `bio` and `profile_image`/`profileImage`/`profile_image_optimized` with an empty string in every fixture it writes, the existing trade pages included, because the code never reads them; nothing else is altered), each written through the script's `ascii_json` helper so that the files stay ASCII (`tests/polymarket/test_data_api_trades.py::test_recorded_fixtures_are_ascii` checks every `tests/fixtures/**/*.json`) (tokens and resolutions for three condition ids taken from the recorded trade page plus one condition that is already resolved, taken from Gamma `/markets/keyset?closed=true&order=closedTime&ascending=false&limit=3`, so that the resolutions fixture holds at least one row with `resolved_at`; user stats for one wallet of that page, `user_stats_unknown` for `0x` + `"0" * 39 + "1"`, deposits for the same wallet, Gamma markets and events for the same conditions). If the network refuses a host, stop and report.

- [x] **Step 2: Write the failing tests** (fixtures served through `httpx.MockTransport`; `requests` is the list of URLs sent)

```python
def test_get_tokens_batches_by_50_and_parses():
    out = api.get_tokens([str(i) for i in range(120)])
    assert len(requests) == 3
    assert isinstance(out[0], TokenInfo) and len(out[0].condition_id) == 66

def test_get_resolutions_skips_malformed_ids_and_keeps_the_rest():
    good = "0x" + "a" * 64; short = "0x" + "b" * 62  # "a" * 62 would be a substring of good
    api.get_resolutions([good, short])
    assert len(requests) == 1 and short not in requests[0] and good in requests[0]

def test_resolved_at_is_aware_utc():
    r = next(x for x in api.get_resolutions(ids) if x.resolved_at)
    assert r.resolved_at.tzinfo is not None

def test_unknown_user_returns_none():
    assert api.get_user_stats("0x" + "0" * 39 + "1") is None

def test_user_stats_with_null_all_time_pnl():
    # fixture copy with "all_time_pnl": null
    s = api.get_user_stats(W)
    assert (s.realized_pnl, s.volume_usdc) == (None, None)

def test_user_stats_maps_trades_to_distinct_markets():
    s = api.get_user_stats(W)
    assert s.distinct_markets == fixture["data"]["trades"]
    assert s.realized_pnl == fixture["data"]["all_time_pnl"]["realized_pnl"]

def test_deposits_request_includes_deposit_rows():
    api.get_deposits(W)
    assert "exclude_deposits_withdrawals=false" in requests[0] and "type=DEPOSIT" in requests[0] and "start=1" in requests[0]

def test_gamma_markets_use_repeated_params_and_parse_both_date_formats():
    out = gamma.get_markets(ids)
    assert requests[0].count("condition_ids=") == len(ids) and "closed=any" in requests[0]
    assert all(m.end_date is None or m.end_date.tzinfo for m in out)

def test_gamma_event_tags():
    tags = gamma.get_event_tags([event_id])
    assert all(isinstance(t, Tag) for t in tags[event_id])

# added by the review of this task
def test_resolved_at_falls_back_to_last_update_of_a_resolved_row(): ...   # epoch string, RFC 3339; other statuses stay None
def test_resolved_at_is_preferred_over_last_update(): ...
def test_deposits_of_one_transaction_are_summed(): ...                   # also across two pages
def test_deposits_cut_off_by_max_pages_are_logged(caplog): ...
def test_gamma_markets_batch_by_90(): ...
def test_gamma_markets_follow_next_cursor_with_the_same_filters(): ...
def test_gamma_markets_stop_on_an_empty_page_that_still_names_a_cursor(): ...

# tests/live/test_reads_contract.py (@pytest.mark.live)
def test_events_keyset_accepts_several_ids(): ...      # two ids in, two events out
def test_tokens_returns_66_char_condition_ids(): ...
def test_markets_keyset_lists_at_most_one_market_per_condition_id(): ...
def test_resolved_conditions_have_a_resolution_time(): ...   # newest closed markets of Gamma, v1_ctf included
```

- [x] **Step 3: Run to verify failure**

Run: `uv run pytest tests/polymarket -v`
Expected: the new tests FAIL (methods missing).

- [x] **Step 4: Implement the readers**

- [x] **Step 5: Verify**

Run: `make check && uv run pytest -m live tests/live/test_reads_contract.py -v`
Expected: all pass. A failing live test means the API differs from `api-notes.md`: stop and report.

- [x] **Step 6: Commit**

```bash
git add -A && git commit -m "Add readers for tokens, resolutions, user stats, deposits and Gamma metadata"
```

---

### Task 2: Market and resolution enrichment

**Files:**
- Create: `src/polscan/enrich/__init__.py`, `src/polscan/enrich/markets.py`, `src/polscan/enrich/resolutions.py`
- Test: `tests/enrich_fakes.py`, `tests/enrich/test_markets.py`, `tests/enrich/test_resolutions.py`

**Interfaces:**
- Consumes: `markets.last_trade_ts`, which `store_batch` of plan 1 keeps as the greatest trade timestamp of the market.
- Produces in `src/polscan/enrich/__init__.py` (added by the review of Tasks 2 and 3): `class EnrichResult(NamedTuple)` with `done: int` and `failed: int`, the return type of the three enrich functions (`done` is what the function counts, `failed` the number of batches or wallets that failed; it compares equal to the pair `(done, failed)`); `lock_markets(conn: Connection, market_ids: Sequence[int]) -> None` and `lock_wallets(conn: Connection, wallet_ids: Sequence[int]) -> None`, which lock the rows `FOR NO KEY UPDATE` in the order in which `store_batch` upserts them (`condition_id`, `address`).
- Produces: `enrich_markets(conn: Connection, gamma: GammaApi, now: datetime, *, limit: int = 500) -> EnrichResult`. Due: `meta_fetched_at IS NULL`; or `meta_fetched_at <= now - 24 hours` and `last_trade_ts >= now - 30 days` and the market is unknown to Gamma so far (`gamma_market_id IS NULL`) or still unresolved (`resolved_at IS NULL`). The 30 days apply to both kinds (review, 2026-12-17: 740 of 5717 markets traded within 2.5 hours were combo markets, which Gamma never lists; without the bound each of them would be asked for again every day forever). The daily refresh keeps `end_date`, `closed_time`, volume and tags current until resolution. Stores every `GammaMarket` field, replaces the market's rows in `market_tags` (upserting `tags`), sets `meta_fetched_at = now` on every market it asked about, found or not. `done` is the number of markets found and stored.
- Produces: `enrich_resolutions(conn: Connection, data_api: DataApi, now: datetime, *, limit: int = 1000) -> EnrichResult`. Due tokens: `resolved = false`, the market's `condition_id` has 66 characters (`length(condition_id) = 66`; combo markets with 64-character ids are unknown to `/v2/tokens` and `/v2/resolutions` and are never polled; the length test replaces the pattern `^0x[0-9a-f]{64}$`, which cost 0.6 seconds per 100,000 market rows in every call, and the reader `get_resolutions` still applies the pattern), market `last_trade_ts >= now - 30 days`, and `resolution_checked_at IS NULL OR resolution_checked_at <= now - interval`, where interval is 10 minutes when `end_date IS NULL OR end_date <= now + 1 day`, else 6 hours; oldest check first. Calls `get_tokens`, then `get_resolutions` for the markets of the tokens it reports as resolved with a price. A token becomes resolved only when its `TokenInfo` has `resolved` true and a `final_price` that is not `None`; in every other case (row missing, `resolved` false, or `resolved` true without a price) the token row is left as it is, `resolved` stays false and the token is polled again after the interval. `/v2/resolutions` can report a condition as resolved minutes before `/v2/tokens` does, so only the token row decides. Sets `tokens.resolved`, `final_price`, `resolved_recorded_at = now` (only on the change to resolved), `markets.resolution_checked_at = now` (on every market asked about, changed or not), and for the markets that became resolved `markets.resolution_status` and `markets.resolved_at`. `markets.resolved_at` is `ResolutionInfo.resolved_at` when the reader returned one (it already falls back to the row's last update for `v1_ctf` markets, see Task 1); only when the row is missing or carries no time, and only while `markets.resolved_at IS NULL`, it is `closed_time`, else `now`. A stored `resolved_at` is never replaced by one of these two fallbacks (the tokens of one market can become resolved in different runs). `done` is the number of tokens newly resolved.
- Both functions (added while implementing, on the coordinator's robustness rule; changed by the review): work in batches of one request each (90 markets; whole markets up to 50 tokens) in the stable order of the due query. A batch whose requests or writes raise is logged and counted in `failed`, writes nothing (each batch is written inside a savepoint), and its markets still get `meta_fetched_at` / `resolution_checked_at = now` (so it is not selected again at once); the other batches run. The functions do not raise for a failed batch: the caller (Task 8) commits and then records the job as failed when `failed > 0`. `enrich_resolutions` does not split a market's tokens at the `limit` (unless one market alone exceeds it). Empty Gamma `title`, `slug`, `event_slug` and a `null` `resolution_status` do not overwrite stored values; a market that becomes resolved without a `/v2/resolutions` row gets `resolution_status` `resolved` unless it already has one.
- Both functions, and `enrich_wallets` of Task 3 (review): no row lock may be held while a request is in flight, because the ingest loop upserts the same `markets`, `tokens` and `wallets` rows and a lock lasts until the caller commits. Each function therefore reads what is due, sends all requests of all batches, and only then writes: first `lock_markets` (or `lock_wallets`) for every row it will touch, then the batches, then the marks. Markets are locked before tokens, as in `store_batch`. Tests `test_no_row_lock_is_held_while_a_request_is_in_flight` in all three test files.
- Produces (tests): `FakeGamma(markets: list[GammaMarket], tags: dict[int, list[Tag]])` and `FakeDataApi(tokens=..., resolutions=..., stats=..., deposits=...)` implementing the methods of Task 1 from in-memory data and recording their arguments in `market_calls`, `tag_calls`, `token_calls`, `resolution_calls`, `stats_calls`, `deposit_calls` (one list entry per call). Both fakes have an attribute `on_request` (default `None`), a callable they call at the start of every method; `LockProbe(engine)` is such a callable: each call tries `SELECT 1 FROM <table> FOR UPDATE NOWAIT` on `wallets`, `markets` and `tokens` from a second connection and collects the tables where that failed in `blocked` (`calls` counts the calls). Builders with defaults for every other field: `gm(condition_id, **overrides) -> GammaMarket`, `ti(token_id, condition_id, **overrides) -> TokenInfo`. Constants and query helpers (`NOW`, `HOUR`, `C1`, `W1`, `one`, `all_rows`, ...) come from `tests/helpers.py` of plan 1; `NOW` is a `datetime` there.

- [x] **Step 1: Write the failing tests**

```python
# tests/enrich/test_markets.py
def test_fills_metadata_and_tags(conn):
    m = add_market(conn, condition_id=C1)
    gamma = FakeGamma([gm(C1, event_id=7, end_date=NOW + DAY)], {7: [Tag(1, "Sports", "sports")]})
    assert enrich_markets(conn, gamma, NOW) == (1, 0)
    row = one(conn, "SELECT event_id, end_date, meta_fetched_at FROM markets WHERE id = :m", m=m)
    assert row == (7, NOW + DAY, NOW)
    assert all_rows(conn, "SELECT t.slug FROM market_tags mt JOIN tags t ON t.id = mt.tag_id") == [("sports",)]

def test_market_unknown_to_gamma_is_marked_and_not_retried_for_a_day(conn):
    add_market(conn, condition_id=C1, title="From feed", last_trade_ts=NOW)
    gamma = FakeGamma([], {})
    assert enrich_markets(conn, gamma, NOW) == (0, 0)
    assert enrich_markets(conn, gamma, NOW + HOUR) == (0, 0) and len(gamma.market_calls) == 1
    enrich_markets(conn, gamma, NOW + 25 * HOUR)
    assert len(gamma.market_calls) == 2
    assert one(conn, "SELECT title FROM markets") == ("From feed",)

def test_unresolved_market_metadata_is_refreshed_daily(conn):
    add_market(conn, condition_id=C1, gamma_market_id=5, meta_fetched_at=NOW - 25 * HOUR, last_trade_ts=NOW)
    add_market(conn, condition_id=C2, gamma_market_id=6, meta_fetched_at=NOW - 25 * HOUR, last_trade_ts=NOW, resolved_at=NOW - HOUR)
    gamma = FakeGamma([gm(C1, closed_time=NOW - MIN)], {})
    enrich_markets(conn, gamma, NOW)
    assert gamma.market_calls == [[C1]]

# added by the review of this task
def test_unknown_market_not_traded_for_30_days_is_not_asked_again(conn): ...
def test_failing_batch_is_counted_and_marked_and_the_other_batches_are_stored(conn, caplog): ...   # 91 markets, the first request fails: result (1, 1), all 91 marked
def test_batch_whose_write_fails_is_rolled_back_counted_and_marked(conn, caplog): ...
def test_no_row_lock_is_held_while_a_request_is_in_flight(engine, clean_db):
    # 91 committed markets (two batches), gamma.on_request = probe = LockProbe(engine)
    with engine.begin() as conn:
        result = enrich_markets(conn, gamma, NOW)
    assert probe.calls == 4 and probe.blocked == [] and result == (91, 0)

# tests/enrich/test_resolutions.py
def test_marks_token_resolved_once(conn):
    m = add_market(conn, condition_id=C1, end_date=NOW - HOUR, last_trade_ts=NOW - HOUR)
    t = add_token(conn, m, token_id=11)
    api = FakeDataApi(tokens=[ti("11", C1, resolved=True, final_price=Decimal("1"))],
                      resolutions=[ResolutionInfo(C1, "resolved", NOW - 60 * SEC)])
    assert enrich_resolutions(conn, api, NOW) == (1, 0)
    assert one(conn, "SELECT resolved, final_price, resolved_recorded_at FROM tokens WHERE id = :t", t=t) == (True, Decimal("1"), NOW)
    assert one(conn, "SELECT resolved_at FROM markets") == (NOW - 60 * SEC,)
    assert enrich_resolutions(conn, api, NOW + HOUR) == (0, 0)

def test_recheck_intervals(conn):
    near = add_market(conn, condition_id=C1, end_date=NOW + HOUR, last_trade_ts=NOW, resolution_checked_at=NOW - 11 * MIN)
    far = add_market(conn, condition_id=C2, end_date=NOW + 9 * DAY, last_trade_ts=NOW, resolution_checked_at=NOW - 11 * MIN)
    stale = add_market(conn, condition_id=C3, end_date=NOW - 90 * DAY, last_trade_ts=NOW - 40 * DAY)
    for market, token in ((near, 1), (far, 2), (stale, 3)): add_token(conn, market, token_id=token)
    api = FakeDataApi(tokens=[])
    enrich_resolutions(conn, api, NOW)
    assert api.token_calls == [["1"]]

def test_resolved_at_falls_back_to_closed_time_then_now(conn): ...   # ResolutionInfo(C1, "resolved", None), and no ResolutionInfo at all
def test_token_reported_resolved_without_final_price_stays_unresolved_and_due(conn): ...
    # ti("11", C1, resolved=True, final_price=None): returns 0, tokens.resolved false, final_price and
    # resolved_recorded_at NULL, markets.resolved_at NULL; 11 minutes later the
    # token is asked again and, now with final_price 1, becomes resolved
def test_fallback_time_does_not_replace_a_stored_resolved_at(conn): ...
    # second token of a market whose resolved_at is stored resolves later, resolutions=[]: resolved_at unchanged

# added by the review of this task
def test_failing_batch_is_counted_and_marked_and_the_other_batches_are_stored(conn, caplog): ...   # result (1, 1)
def test_failing_resolutions_request_leaves_the_batch_unresolved(conn, caplog): ...   # result (0, 1); resolved at the next check
def test_resolved_recorded_at_is_set_once(conn): ...   # a token resolved by someone else after the due query keeps its row
def test_no_row_lock_is_held_while_a_request_is_in_flight(engine, clean_db): ...
```

- [x] **Step 2: Run to verify failure**

Run: `uv run pytest tests/enrich -v`
Expected: FAIL (modules missing).

- [x] **Step 3: Implement both functions**

- [x] **Step 4: Verify**

Run: `make check`
Expected: all pass.

- [x] **Step 5: Commit**

```bash
git add -A && git commit -m "Add market metadata and resolution enrichment"
```

---

### Task 3: Wallet enrichment

**Files:**
- Create: `src/polscan/enrich/wallets.py`
- Create (review): `migrations/versions/0002_wallet_stats_queue_index.py`; modify `src/polscan/schema.py` to match
- Test: `tests/enrich/test_wallets.py`

**Interfaces:**
- Consumes: `FakeDataApi`, `UserStats`, `Deposit`.
- Produces: `STATS_MAX_AGE = timedelta(hours=24)`.
- Produces: `request_wallet_stats(conn: Connection, wallet_ids: Sequence[int], now: datetime) -> None` (sets `stats_requested_at = now` only for wallets without a pending request; pending means `stats_requested_at IS NOT NULL` and (`stats_fetched_at IS NULL` or `stats_requested_at > stats_fetched_at`), so that a wallet asked for repeatedly keeps its place in the queue; contract shared with the insider detector of Task 5, test `test_pending_request_keeps_its_queue_position`). The statement locks the rows in `address` order (`... WHERE id IN (SELECT id ... ORDER BY address FOR NO KEY UPDATE)`), the order of `store_batch`, so that a detector run and the ingest loop cannot deadlock on `wallets`. The ids are passed as one array parameter (`id = ANY(:ids)`), not as an expanded `IN` list: a statement takes at most 65535 parameters, a detector pass after a long backfill can have more waiting wallets, and splitting the list over several statements would give up the single lock order (review of Task 8, test `test_more_wallets_than_one_statement_has_parameters_can_be_requested`).
- Produces (review): partial index `ix_wallets_stats_pending` on `wallets (stats_requested_at, id)` with the predicate `stats_requested_at IS NOT NULL AND (stats_fetched_at IS NULL OR stats_fetched_at < stats_requested_at)`, in migration `0002` and `schema.py`. It holds only the pending wallets in queue order. Without it every call of `enrich_wallets` (up to 10 per cycle, Task 8) scans all of `wallets`: 77 ms with three processes on 1,000,000 synthetic rows in memory, against 0.1 ms with the index. The due query must keep exactly this predicate (test `test_due_query_reads_the_pending_index`).
- Produces: `enrich_wallets(conn: Connection, data_api: DataApi, now: datetime, *, limit: int = 200) -> EnrichResult`. Due: `stats_requested_at IS NOT NULL AND (stats_fetched_at IS NULL OR stats_fetched_at < stats_requested_at)`, oldest request first (ties by id). All requests of the call come before its first write (see Task 2); then `lock_wallets`, then each wallet is written inside a savepoint, so a failure rolls back that wallet's partial writes. For each: `get_user_stats` then `get_deposits`; stores `join_date`, `distinct_markets`, `realized_pnl`, `volume_usdc`, `stats` (the raw object), upserts `wallet_deposits` (`ts` and `usdc` are replaced on conflict; `get_deposits` returns one `Deposit` per transaction, so one statement never touches a key twice), sets `stats_fetched_at = now`. The numbers inside `UserStats.raw` are `Decimal` (the client parses JSON with `parse_float=Decimal`), which the JSONB serializer rejects with a `TypeError`: write `json.loads(json.dumps(stats.raw, default=str))`, which stores those numbers as strings. An unknown wallet (`None`) gets only `stats_fetched_at = now`. Any exception for one wallet, in its requests or its writes, is logged and counted in `failed`, that wallet's `stats_fetched_at` is set to `now` as well (so one bad wallet cannot block the queue), and the loop continues with the next. `done` is the number of wallets stored or found unknown; `done + failed` is the number of wallets that were due. The function makes two or more HTTP calls per wallet and writes only after the last one, so callers keep `limit` small (see Task 8).

- [x] **Step 1: Write the failing tests**

```python
def test_stores_stats_and_deposits(conn):
    w = add_wallet(conn, address=W1)
    request_wallet_stats(conn, [w], NOW)
    api = FakeDataApi(stats={W1: UserStats(NOW - 3 * DAY, 2, Decimal("10"), Decimal("900"), {"x": 1, "pnl": Decimal("-70.968521")})},
                      deposits={W1: [Deposit(TX1, NOW - 4 * HOUR, Decimal("5000"))]})
    assert enrich_wallets(conn, api, NOW + MIN) == (1, 0)
    assert one(conn, "SELECT join_date, distinct_markets, stats_fetched_at FROM wallets") == (NOW - 3 * DAY, 2, NOW + MIN)
    assert one(conn, "SELECT usdc FROM wallet_deposits") == (Decimal("5000"),)
    assert one(conn, "SELECT stats->>'x', stats->>'pnl' FROM wallets") == ("1", "-70.968521")   # Decimal inside raw
    assert enrich_wallets(conn, api, NOW + 2 * MIN) == (0, 0)     # nothing due

def test_unknown_wallet_is_marked_fetched(conn):
    w = add_wallet(conn, address=W1); request_wallet_stats(conn, [w], NOW)
    assert enrich_wallets(conn, FakeDataApi(stats={}), NOW + MIN) == (1, 0)
    assert one(conn, "SELECT join_date, stats_fetched_at FROM wallets") == (None, NOW + MIN)

def test_api_error_for_one_wallet_does_not_stop_the_others(conn): ...   # result (1, 1), both marked
def test_wallet_never_requested_is_not_fetched(conn): ...

# added by the review of this task
def test_wallet_whose_write_fails_is_rolled_back_counted_and_marked(conn, caplog): ...
def test_no_row_lock_is_held_while_a_request_is_in_flight(engine, clean_db): ...
def test_due_query_reads_the_pending_index(conn): ...   # EXPLAIN of the due query with enable_seqscan off names ix_wallets_stats_pending

# added by the review of Task 8
def test_more_wallets_than_one_statement_has_parameters_can_be_requested(conn): ...   # 70000 wallets in one call
```

- [x] **Step 2: Run to verify failure** (`uv run pytest tests/enrich/test_wallets.py -v`, expected FAIL)
- [x] **Step 3: Implement `wallets.py`**
- [x] **Step 4: Verify** (`make check`, expected all pass)
- [x] **Step 5: Commit**

```bash
git add -A && git commit -m "Add wallet statistics and deposit enrichment"
```

---

### Task 4: Detector settings and signal store

**Files:**
- Create: `src/polscan/detect/__init__.py`, `src/polscan/detect/config.py`, `src/polscan/detect/signals.py`
- Test: `tests/detect/test_signals.py`

**Interfaces:**
- Produces: `DetectSettings` (pydantic-settings, `env_prefix="POLSCAN_DETECT_"`, reads `.env`, `extra="ignore"`) and `get_detect_settings()`. Fields and defaults (spec 7.3):
  - loops: `enrich_poll_seconds = 60`, `detect_poll_seconds = 300`, `skill_interval_seconds = 3600`
  - insider: `insider_min_net_cash = 5000`, `insider_timing_hours = (24, 72)`, `insider_fresh_days = (1, 7, 30)`, `insider_fresh_points = (25, 18, 8)`, `insider_concentration_markets = (3, 10)`, `insider_concentration_points = (20, 10)`, `insider_longshot_prices = (0.20, 0.40, 0.60)`, `insider_longshot_points = (20, 12, 5)`, `insider_size_cash = (50000, 20000, 5000)`, `insider_size_points = (15, 10, 5)`, `insider_timing_share = 0.5`, `insider_timing_points = (10, 5)`, `insider_funding_hours = 48`, `insider_funding_share = 0.8`, `insider_funding_points = 10`, `insider_lost_factor = 0.25`
  - skill: `skill_min_positions = 20`, `skill_min_position_cash = 100`, `skill_min_z = 3.0`, `skill_min_profit = 5000`
  - wash: `wash_self_min_cash = 1000`, `wash_self_full_cash = 20000`, `wash_pair_min_fills = 20`, `wash_pair_min_cash = 5000`, `wash_pair_min_share = 0.5`, `wash_pair_full_cash = 50000`
  - Decimal-typed where they are compared with money or prices.
- Produces: `round_half_up(x: Decimal | float) -> int`; `severity_for(score: int) -> str | None` (`None` below 30, `low` 30 to 49, `medium` 50 to 69, `high` from 70).
- Produces: `@dataclass class Signal` with `detector: str`, `dedup_key: str`, `wallet_id: int`, `score: int`, `features: dict`, `reasons: list[str]`, and optional `related_wallet_id: int | None`, `market_id: int | None`, `token_id: int | None`, `window_day: date | None`, `outcome: str | None` (all default `None`). `features` and `reasons` are stored as given in `JSONB` columns, so every detector passes JSON values only: `Decimal` as `str`, dates and datetimes as ISO text (a `Decimal` or `datetime` inside `features` raises `TypeError`).
- Produces: `@dataclass class SignalCounts` with `created`, `updated`, `deleted` (ints, default 0) and `__add__`; `upsert_signals(conn: Connection, signals: Sequence[Signal], now: datetime) -> SignalCounts`. Rules (spec section 6): score at least 30 inserts or updates everything except `status`, `note`, `created_at`; score below 30 with no stored row does nothing; below 30 with a stored row deletes it when its status is `new`, otherwise updates it with severity `low`. The stored row is locked (`SELECT ... FOR UPDATE`) before that decision, so a review committed at the same moment is seen. The same `(detector, dedup_key)` twice in one call is not an error: the last one wins. `updated` counts every stored signal that was evaluated again, whether or not a value changed; `updated_at` is the time of the last evaluation. The store does not clamp scores; detectors deliver 0 to 100.
- Produces: `@dataclass class DetectorResult` with `candidates: int = 0`, `evaluated: int = 0`, `waiting: int = 0`, `signals: SignalCounts = field(default_factory=SignalCounts)`, and `as_stats() -> dict` with exactly the keys `candidates`, `evaluated`, `waiting`, `created`, `updated`, `deleted` (plan 3 reads `evaluated` from `job_runs.stats`).

- [x] **Step 1: Write the failing tests**

```python
def test_severity_bands():
    assert [severity_for(s) for s in (29, 30, 49, 50, 69, 70, 100)] == [None, "low", "low", "medium", "medium", "high", "high"]

def test_round_half_up():
    assert (round_half_up(52.5), round_half_up(Decimal("51.4"))) == (53, 51)

def test_insert_then_update_keeps_review(conn):
    w = add_wallet(conn)
    s = Signal("insider", "k1", w, 72, {"a": 1}, ["r"])
    assert upsert_signals(conn, [s], NOW).created == 1
    conn.execute(text("UPDATE signals SET status = 'dismissed', note = 'known market maker'"))
    counts = upsert_signals(conn, [dataclasses.replace(s, score=55, outcome="won")], NOW + HOUR)
    assert counts.updated == 1
    assert one(conn, "SELECT score, severity, outcome, status, note, created_at, updated_at FROM signals") == \
        (55, "medium", "won", "dismissed", "known market maker", NOW, NOW + HOUR)

def test_below_threshold_deletes_only_unreviewed(conn):
    w = add_wallet(conn)
    upsert_signals(conn, [Signal("insider", "a", w, 40, {}, []), Signal("insider", "b", w, 40, {}, [])], NOW)
    conn.execute(text("UPDATE signals SET status = 'watching' WHERE dedup_key = 'b'"))
    counts = upsert_signals(conn, [Signal("insider", "a", w, 10, {}, []), Signal("insider", "b", w, 10, {}, [])], NOW)
    assert (counts.deleted, counts.updated) == (1, 1)
    assert all_rows(conn, "SELECT dedup_key, score, severity FROM signals") == [("b", 10, "low")]

def test_low_score_without_stored_row_is_ignored(conn):
    assert upsert_signals(conn, [Signal("skill", "z", add_wallet(conn), 12, {}, [])], NOW) == SignalCounts()

def test_env_override(monkeypatch):
    monkeypatch.setenv("POLSCAN_DETECT_INSIDER_MIN_NET_CASH", "250")
    assert DetectSettings(_env_file=None).insider_min_net_cash == 250
```

- [x] **Step 2: Run to verify failure** (`uv run pytest tests/detect/test_signals.py -v`, expected FAIL)
- [x] **Step 3: Implement `config.py` and `signals.py`**
- [x] **Step 4: Verify** (`make check`, expected all pass)
- [x] **Step 5: Commit**

```bash
git add -A && git commit -m "Add detector settings and signal store"
```

---

### Task 5: Insider-style position detector

**Files:**
- Create: `src/polscan/detect/insider.py`
- Test: `tests/detect/test_insider_score.py`, `tests/detect/test_insider_run.py`

**Interfaces:**
- Consumes: `DetectSettings`, `Signal`, `upsert_signals`, `DetectorResult`, `request_wallet_stats`, `STATS_MAX_AGE`.
- Produces: `STATS_COMMIT_LAG = timedelta(minutes=15)` (see the candidates below).
- Produces: `@dataclass(frozen=True) class InsiderInput` with `net_cash: Decimal`, `buy_cash: Decimal`, `buy_shares: Decimal`, `first_fill_ts: datetime`, `wallet_origin_ts: datetime | None` (`None`: nothing says how old the wallet is), `distinct_markets: int`, `resolved_at: datetime | None`, `buy_cash_24h: Decimal`, `buy_cash_72h: Decimal`, `deposits_before: Decimal`, `final_price: Decimal | None`, `join_date_known: bool = True` (`False` when `wallet_origin_ts` is not a join date; the last field, added by the review of Task 8).
- Produces: `@dataclass(frozen=True) class InsiderScore` with `score: int`, `outcome: str`, `points: dict[str, int]` (keys `fresh`, `concentration`, `longshot`, `size`, `timing`, `funding`), `reasons: list[str]`; `score_insider(x: InsiderInput, cfg: DetectSettings) -> InsiderScore`.
- Produces: `run_insider(conn: Connection, cfg: DetectSettings, now: datetime, since: datetime | None) -> DetectorResult`.

`score_insider` follows the table in spec 7.3. Age in days is `(first_fill_ts - wallet_origin_ts)`, negative ages count as 0; with `wallet_origin_ts = None` the fresh wallet points are 0 and there is no reason for the feature. The fresh wallet reason states an age only for a join date ("Wallet was 12.0 hours old at its first fill in this market"); with `join_date_known = False` it says what is known: "No join date known; the wallet's first trade seen by polscan was 12.0 hours before its first fill in this market", or, at age 0, "No join date known; the first fill in this market is the wallet's first trade seen by polscan". Average buy price is `buy_cash / buy_shares`; with `buy_shares = 0` the long shot points are 0. Timing: 10 points when `buy_cash_24h / buy_cash >= 0.5`, else 5 when `buy_cash_72h / buy_cash >= 0.5`, else 0; 0 when `resolved_at` is `None`. `outcome`: `open` (`final_price is None`), `won` (1), `lost` (0), `split` (other). Final score is the sum, times `insider_lost_factor` for `lost`, rounded half up. One reason string per feature with points above 0.

`run_insider`:
- Candidates: `wallet_token_stats` rows that either have `buy_cash - sell_cash >= insider_min_net_cash` or already have an `insider` signal, and for which `since` is `None`, or `updated_at >= since` (change time, so rows written by a backfill or after downtime qualify too), or the token's `resolved_recorded_at >= since`, or the wallet's `stats_fetched_at >= since - STATS_COMMIT_LAG`. "Already has a signal" is matched through the signal's `wallet_id` and `token_id` columns, not by parsing `dedup_key`.
  Why the rule for wallets without a join date (review of Task 8, measured on real data on 2026-12-17): of 620 wallets with fetched statistics 25 had `join_date: null`; 24 of them had more distinct markets at the API (3 to 53,572, median 774) than in the scanner's two days of data, one had the same 4. With the plain fallback to `first_trade_ts` every position of these wallets got fresh wallet points: 61 of the first 162 signals, and none of the 61 reached the storage threshold of 30 without them. The 8 wallets whose join date lay inside the scanner's data all had an API count at or below the scanner's own (the API's statistics are a snapshot up to a few hours old), so the comparison keeps wallets that really are new.
  Why the lag: enrichment stamps `stats_fetched_at` before the HTTP calls of its chunk and commits after them, and one retried request can take longer than the 60 seconds the runner looks back (Task 8). Without the lag, statistics that become visible late would leave their waiting candidates unevaluated until the position changes or resolves. Evaluating a candidate again gives the same result.
- A candidate below `insider_min_net_cash` (the position was sold down) is passed to `upsert_signals` with score 0, which removes or downgrades its signal.
- A candidate whose wallet has `stats_fetched_at IS NULL` or older than `now - STATS_MAX_AGE` is counted in `waiting`, passed to `request_wallet_stats`, and not evaluated.
  `request_wallet_stats` (Task 3) owns the rule that a pending request (`stats_requested_at` set, and `stats_fetched_at` empty or older) keeps its time, so a wallet that keeps trading does not move to the back of the enrichment queue on every run; the detector passes every waiting wallet once per run. A candidate below `insider_min_net_cash` needs no fresh stats: it is scored 0 at once.
- Inputs: `wallet_origin_ts` is `join_date`. Without a join date it is `first_trade_ts`, else the first fill of the position, but `None` when the wallet's `distinct_markets` from the API is larger than the count of distinct markets in its `wallet_token_stats`: such a wallet has a history before the scanner's data, and its first trade there says nothing about its age. A wallet without statistics (`distinct_markets IS NULL`) keeps the fallback. `join_date_known` is `join_date IS NOT NULL`. `distinct_markets` is the wallet's value, else the count of distinct markets in its `wallet_token_stats` (computed once per wallet that lacks `distinct_markets` or `join_date`, not per candidate); `buy_cash_24h` and `buy_cash_72h` are sums of `cash_usd` of the wallet's buys of this token in `trades` within the 24 and 72 hours up to `resolved_at`; `deposits_before` is the sum of `wallet_deposits.usdc` in the `insider_funding_hours` before `first_ts`.
- Signal: `detector="insider"`, `dedup_key=f"{wallet_id}:{token_id}"`, `market_id` and `token_id` set, `features` holds every input (decimals as strings, datetimes ISO) plus `points`.

- [x] **Step 1: Write the failing tests**

```python
# tests/detect/test_insider_score.py     (CFG = DetectSettings(_env_file=None))
BASE = InsiderInput(net_cash=Decimal("60000"), buy_cash=Decimal("60000"), buy_shares=Decimal("400000"),
                    first_fill_ts=NOW, wallet_origin_ts=NOW - 12 * HOUR, distinct_markets=1, resolved_at=NOW + 10 * HOUR,
                    buy_cash_24h=Decimal("60000"), buy_cash_72h=Decimal("60000"), deposits_before=Decimal("60000"),
                    final_price=Decimal("1"))

def test_maximum_score():
    s = score_insider(BASE, CFG)
    assert s.points == {"fresh": 25, "concentration": 20, "longshot": 20, "size": 15, "timing": 10, "funding": 10}
    assert (s.score, s.outcome, len(s.reasons)) == (100, "won", 6)

def test_band_edges():
    s = score_insider(replace(BASE, wallet_origin_ts=NOW - 7 * DAY, distinct_markets=10,
                              buy_shares=Decimal("150000"), net_cash=Decimal("20000")), CFG)
    assert (s.points["fresh"], s.points["concentration"], s.points["longshot"], s.points["size"]) == (18, 10, 12, 10)

def test_old_diversified_wallet_scores_only_size():
    s = score_insider(replace(BASE, wallet_origin_ts=NOW - 400 * DAY, distinct_markets=500, buy_shares=Decimal("70000"),
                              net_cash=Decimal("5000"), buy_cash_24h=Decimal("0"), buy_cash_72h=Decimal("0"),
                              deposits_before=Decimal("0")), CFG)
    assert s.score == 5

def test_timing_72h_and_unresolved():
    assert score_insider(replace(BASE, buy_cash_24h=Decimal("100")), CFG).points["timing"] == 5
    s = score_insider(replace(BASE, resolved_at=None, final_price=None), CFG)
    assert (s.points["timing"], s.outcome) == (0, "open")

def test_lost_position_is_scaled_down():
    s = score_insider(replace(BASE, final_price=Decimal("0")), CFG)
    assert (s.score, s.outcome) == (25, "lost")

def test_split_payout_and_zero_shares():
    assert score_insider(replace(BASE, final_price=Decimal("0.5")), CFG).outcome == "split"
    assert score_insider(replace(BASE, buy_shares=Decimal("0")), CFG).points["longshot"] == 0

def test_wallet_origin_after_first_fill_counts_as_age_zero():
    assert score_insider(replace(BASE, wallet_origin_ts=NOW + HOUR), CFG).points["fresh"] == 25

# added by the review of Task 8
def test_unknown_wallet_age_gives_no_fresh_points_and_no_reason():
    s = score_insider(replace(BASE, wallet_origin_ts=None, join_date_known=False), CFG)
    assert (s.points["fresh"], s.score, len(s.reasons)) == (0, 75, 5)

def test_reason_states_a_wallet_age_only_when_the_join_date_is_known(): ...   # the three reason texts

# tests/detect/test_insider_run.py
def test_fresh_wallet_large_winning_position_becomes_high_signal(conn):
    # wallet joined 12 h before its first fill, 1 distinct market, stats fetched now;
    # token resolved (final_price 1), market resolved_at = first fill + 10 h;
    # wallet_token_stats: buy 400000 shares for 60000; matching buy rows in trades; deposit 60000 six hours before
    result = run_insider(conn, CFG, NOW, since=None)
    assert (result.candidates, result.evaluated, result.signals.created) == (1, 1, 1)
    assert one(conn, "SELECT detector, score, severity, outcome FROM signals") == ("insider", 100, "high", "won")

def test_candidate_without_stats_waits_and_requests_them(conn):
    result = run_insider(conn, CFG, NOW, since=None)
    assert (result.waiting, result.evaluated) == (1, 0)
    assert one(conn, "SELECT stats_requested_at FROM wallets") == (NOW,)

def test_unknown_wallet_uses_fallbacks(conn):
    # stats_fetched_at = NOW, join_date NULL, distinct_markets NULL, first_trade_ts = first fill - 2 days,
    # two rows in wallet_token_stats on different markets
    run_insider(conn, CFG, NOW, since=None)
    f = one(conn, "SELECT features FROM signals")[0]
    assert (f["points"]["fresh"], f["points"]["concentration"]) == (18, 20)

def test_below_minimum_net_cash_is_not_a_candidate(conn): ...
def test_position_sold_below_minimum_loses_its_unreviewed_signal(conn): ...   # signal exists, net cash now 100: deleted
def test_since_limits_candidates_to_changed_rows(conn): ...       # updated_at, resolved_recorded_at, stats_fetched_at each re-qualify; an old last_ts with a new updated_at qualifies
def test_second_run_changes_nothing(conn): ...                    # created 0, updated 1, same score

# added by the review of Task 8
def test_wallet_with_a_join_date_reports_its_age(conn): ...
def test_no_join_date_and_more_markets_than_the_scanner_has_seen_is_not_a_fresh_wallet(conn): ...   # API 2494 markets, scanner 1: fresh 0, wallet_origin_ts null, score 45
def test_no_join_date_counts_from_the_first_trade_only_when_the_scanner_saw_every_market(conn, api_markets, fresh): ...   # scanner 2 markets; API 1, 2: 18 points; API 3: 0
```

- [x] **Step 2: Run to verify failure** (`uv run pytest tests/detect/test_insider_score.py tests/detect/test_insider_run.py -v`, expected FAIL)
- [x] **Step 3: Implement `insider.py`**
- [x] **Step 4: Verify** (`make check`, expected all pass)
- [x] **Step 5: Commit**

```bash
git add -A && git commit -m "Add insider-style position detector"
```

---

### Task 6: Abnormally successful wallet detector

**Files:**
- Create: `src/polscan/detect/skill.py`
- Test: `tests/detect/test_skill.py`

**Interfaces:**
- Produces: `@dataclass(frozen=True) class SkillPosition` with `price: Decimal`, `won: bool`, `profit: Decimal`.
- Produces: `@dataclass(frozen=True) class SkillScore` with `score: int`, `z: float`, `positions: int`, `wins: int`, `expected_wins: float`, `profit: Decimal`; `score_skill(positions: Sequence[SkillPosition], cfg: DetectSettings) -> SkillScore | None` (`None` when a threshold of spec 7.3 is not met or the variance is 0).
- Produces: `run_skill(conn: Connection, cfg: DetectSettings, now: datetime) -> DetectorResult`.

`run_skill`: one SQL statement builds the positions: `wallet_token_stats` joined to resolved tokens with `final_price IN (0, 1)`, `buy_shares - sell_shares > 0`, `buy_cash >= skill_min_position_cash`; one position per wallet and event (`coalesce(markets.event_id, -markets.id)`), the one with the largest `buy_cash`; `price = buy_cash / buy_shares`, `profit = (buy_shares - sell_shares) * final_price - (buy_cash - sell_cash)`. The same statement sums the positions per wallet (positions, wins, `sum(price)`, `sum(price * (1 - price))`, `sum(profit)`), so that one row per wallet is read and memory does not grow with the number of positions; `score_skill` applies the same sums to a list of positions. Only wallets with at least `skill_min_positions` positions are scored. Signal: `detector="skill"`, `dedup_key=str(wallet_id)`, features from `SkillScore`. A wallet that had a `skill` signal and no longer qualifies is passed to `upsert_signals` with score 0; its features and reasons still hold its real sums (the statement also returns wallets that already have a signal, whatever their number of positions), or zeros when it has no position left. The score is `50 + 10 * (z - skill_min_z)`: a wallet exactly at the threshold scores 50 also when the setting is changed.

- [x] **Step 1: Write the failing tests**

```python
def pos(price, won, profit="300"): return SkillPosition(Decimal(price), won, Decimal(profit))

def test_all_longshots_won_scores_100():
    s = score_skill([pos("0.2", True)] * 25, CFG)          # expected 5, variance 4, z = 10
    assert (s.score, s.wins, s.positions) == (100, 25, 25) and s.z == pytest.approx(10.0)

def test_z_just_above_threshold():
    s = score_skill([pos("0.5", True)] * 17 + [pos("0.5", False)] * 3, CFG)   # z = 7 / sqrt(5) = 3.13
    assert s.score == 51

def test_z_below_threshold_is_none():
    assert score_skill([pos("0.5", True)] * 16 + [pos("0.5", False)] * 4, CFG) is None

def test_too_few_positions_or_too_little_profit_is_none():
    assert score_skill([pos("0.2", True)] * 19, CFG) is None
    assert score_skill([pos("0.2", True, profit="10")] * 25, CFG) is None

def test_zero_variance_is_none():
    assert score_skill([pos("1", True)] * 30, CFG) is None

def test_run_counts_one_position_per_event_and_skips_split_payouts(conn):
    # wallet A: 25 resolved winning positions at price 0.2 on 25 events, plus 5 more tokens on the first event,
    # plus one token with final_price 0.5; wallet B: 25 positions on a single event
    result = run_skill(conn, CFG, NOW)
    assert all_rows(conn, "SELECT wallet_id, score, (features->>'positions')::int FROM signals") == [(A, 100, 25)]

def test_wallet_that_stops_qualifying_loses_its_unreviewed_signal(conn): ...
```

- [x] **Step 2: Run to verify failure** (`uv run pytest tests/detect/test_skill.py -v`, expected FAIL)
- [x] **Step 3: Implement `skill.py`**
- [x] **Step 4: Verify** (`make check`, expected all pass)
- [x] **Step 5: Commit**

```bash
git add -A && git commit -m "Add abnormally successful wallet detector"
```

---

### Task 7: Wash and self trading detector

**Files:**
- Create: `src/polscan/detect/wash.py`
- Test: `tests/detect/test_wash.py`

**Interfaces:**
- Produces: `score_wash_self(cash: Decimal, cfg: DetectSettings) -> int` and `score_wash_pair(min_share: Decimal, cash: Decimal, cfg: DetectSettings) -> int` (formulas of spec 7.3, rounded half up; with `m = wash_pair_min_share` the share term is `25 * (min_share - m) / (1 - m)`, which is the spec's `25 * (min_share - 0.5) / 0.5` at the default 0.5).
- Produces: `run_wash(conn: Connection, cfg: DetectSettings, day: date, now: datetime) -> DetectorResult` for one UTC day of `pair_daily`, summed over markets per `(wallet_lo, wallet_hi)`.
  - Self (`wallet_lo = wallet_hi`, cash at least `wash_self_min_cash`): `detector="wash_self"`.
  - Pair (different wallets, fills at least `wash_pair_min_fills`, cash at least `wash_pair_min_cash`, and the pair's cash divided by each wallet's total paired cash that day at least `wash_pair_min_share`; a wallet's total is the sum over all `pair_daily` rows of that day containing it, self-trade rows counted once): `detector="wash_pair"`, `min_share` is the smaller of the two shares.
  - Both: `dedup_key=f"{wallet_lo}:{wallet_hi}:{day}"`, `wallet_id=wallet_lo`, `related_wallet_id=wallet_hi`, `window_day=day`, `market_id` is the market with the most cash for the pair that day, features `n_fills`, `cash`, `share_lo`, `share_hi`, `markets`.
  - A pair that already has a `wash_self` or `wash_pair` signal for the day stays a candidate; when it no longer meets the conditions it is scored 0 (deleted while `new`, kept with severity `low` once reviewed).
  - A candidate that does not meet the conditions and has no stored signal is counted in `candidates` and `evaluated` but is not passed to `upsert_signals` (the store reads one row for every signal below its minimum score, and most candidates fail the share condition).
  - The rule looks at concentration only: `pair_daily` holds no trade direction, so a buyer and a seller who simply trade a lot with each other and with nobody else that day meet it too (spec section 9).

- [x] **Step 1: Write the failing tests**

```python
def test_self_score():
    assert [score_wash_self(Decimal(c), CFG) for c in ("1000", "10000", "20000", "90000")] == [62, 80, 100, 100]

def test_pair_score():
    assert score_wash_pair(Decimal("0.5"), Decimal("5000"), CFG) == 53      # 50 + 0 + 2.5
    assert score_wash_pair(Decimal("1"), Decimal("50000"), CFG) == 100
    assert score_wash_pair(Decimal("0.75"), Decimal("25000"), CFG) == 75

def test_pair_that_mostly_trades_with_each_other_is_flagged(conn):
    # day D: A-B 30 fills 12000 cash over two markets (9000 on M1); A-C 2 fills 500; B-C 1 fill 300
    result = run_wash(conn, CFG, D, NOW)
    row = one(conn, "SELECT detector, wallet_id, related_wallet_id, market_id, window_day, (features->>'n_fills')::int FROM signals")
    assert row == ("wash_pair", A, B, M1, D, 30)

def test_market_maker_pairs_are_not_flagged(conn):
    # MM trades 30 fills, 12000 cash with each of ten different wallets: share for MM is 0.1
    assert run_wash(conn, CFG, D, NOW).signals.created == 0

def test_self_trade_is_flagged(conn):
    # A-A 3 fills 4000 cash
    assert one(conn, "SELECT detector, wallet_id, related_wallet_id, score FROM signals") == ("wash_self", A, A, 68)

def test_other_days_are_ignored_and_rerun_is_idempotent(conn): ...
```

- [x] **Step 2: Run to verify failure** (`uv run pytest tests/detect/test_wash.py -v`, expected FAIL)
- [x] **Step 3: Implement `wash.py`**
- [x] **Step 4: Verify** (`make check`, expected all pass)
- [x] **Step 5: Commit**

```bash
git add -A && git commit -m "Add wash and self trading detector"
```

---

### Task 8: Enrich and detect loops, CLI, compose services

**Files:**
- Create: `src/polscan/enrich/runner.py`, `src/polscan/detect/runner.py`
- Modify: `src/polscan/cli.py` (`polscan enrich run [--once]`, `polscan detect run [--once] [--full]`), `docker-compose.yml` (services `enrich`, `detect`), `README.md`
- Test: `tests/enrich/test_runner.py`, `tests/detect/test_runner.py`

**Interfaces:**
- Consumes: `EnrichResult(done, failed)` of Tasks 2 and 3. The enrich functions do not raise for a failed batch or wallet: they log it, count it in `failed`, and still write the "tried" marks (`meta_fetched_at`, `resolution_checked_at`, `stats_fetched_at`) that keep the failed rows from being selected again at once.
- Produces: `run_enrich_once(engine: Engine, gamma: GammaApi, data_api: DataApi, clock: Callable[[], datetime]) -> dict[str, int]`: runs `enrich_markets`, `enrich_resolutions`, `enrich_wallets`, each in its own `job_run` (`enrich_markets`, `enrich_resolutions`, `enrich_wallets`); a failing step does not stop the following ones. Each call of an enrich function has its own transaction (`with engine.begin() as conn:`) and its own `clock()` value, and that transaction is committed whatever `failed` says. Inside the `job_run` block, after the commits, the step puts its counts into the job's stats (`found`, `resolved`, `wallets`, each with `failed`) and then, when `failed > 0`, raises `RuntimeError(f"{failed} batches failed")` (`wallets failed` for the wallet step), which `job_run` records as `ok` false together with the stats; `run_enrich_once` catches `Exception` around each step and goes on with the next. An exception from the function itself (the database is down) rolls its transaction back and is recorded the same way. The result holds `found`, `resolved`, `wallets` and `failed` (the sum over the three steps).
- Every step calls its function several times within one pass (module constants of `enrich/runner.py`); the stats and `failed` of the job are the sums over its calls:
  - `enrich_markets`: up to `MARKET_CALLS = 5` calls with `limit=MARKETS_PER_CALL` (500); `enrich_resolutions`: up to `RESOLUTION_CALLS = 5` calls with `limit=TOKENS_PER_CALL` (1000). Both repeat while a call is productive: `done > 0 and failed == 0`. `done` of these two functions counts the markets Gamma listed and the tokens newly resolved, not the rows asked about, so a call with `done == 0` either had nothing due or asked only about markets Gamma does not list (combo markets) or tokens that are still open; the repetition ends there and the next pass goes on behind the rows now marked as tried. That is harmless for markets (measured: 28 percent of the markets of a 2-day backfill are combo markets, which Gamma does not list; the longest run of consecutive ones has 12 markets) and makes the resolution step poll as long as polling finds resolutions. A failed batch ends the repetition as well: while the API fails, further calls would mark more of the backlog as tried, and a market marked that way is asked again only after 24 hours.
  - `enrich_wallets`: up to `WALLET_CHUNKS = 10` calls with `limit=WALLET_CHUNK` (20), stopping at the first call with nothing due (`done + failed == 0`; here `done` counts every wallet asked about). A failed wallet does not end the repetition.
  - A later call of the same pass cannot select the rows of an earlier one: each call sets `meta_fetched_at`, `resolution_checked_at` or `stats_fetched_at` to its own `now` for every row it asked about, and the due queries need those marks to be empty or at least 10 minutes (resolutions) or 24 hours (markets) old, or older than the request (wallets).
  - Why these numbers (measured on 2026-12-17 at the default request interval of 0.5 seconds): one call takes about 17 seconds for 500 markets, 30 seconds for 1000 tokens and 20 to 50 seconds for 20 wallets. With one call per pass the 48,000 markets of a 2-day backfill needed 96 passes of up to 9 minutes. Five calls keep the two steps within about 4 minutes of a pass and work through markets, tokens and waiting wallets at about the same pace (about 2 hours for that backfill; README, "Enrich"). The request rate per host is unchanged: every request goes through the `ApiClient` of its host.
  - The enrich functions hold no row lock while they wait for the API (Task 2), so the small calls are not needed for the locks; they keep the stamps a call writes close to its commit time. A call stamps `stats_fetched_at` and `tokens.resolved_recorded_at` with the `now` it was given and its caller commits after the last request, about 20 seconds later for 20 wallets (two requests each, 0.5 seconds apart) and 10 seconds or more for 1000 tokens, and longer when requests are retried; the insider detector must look back further than that (next item).
- Produces: `run_detect_once(engine: Engine, cfg: DetectSettings, now: datetime, *, full: bool = False) -> dict[str, DetectorResult]`; every `job_run` gets `now=now`:
  - `detect_insider` every call, with `since = last_ok_start(conn, "detect_insider") - 10 minutes` (or `None`). Raised from 60 seconds by the review of Tasks 2 and 3: a row stamped more than the look-back before its commit is never evaluated, one retried request (back-off 1, 2, 4, ... seconds) can make an enrich call last longer than 60 seconds, and the detector is idempotent, so the wider overlap only costs repeated evaluations.
  - `detect_skill` when no successful run started within `skill_interval_seconds`.
  - `detect_wash` when `now` is at or after today's 00:10 UTC and no successful run started since then; it processes yesterday and the day before.
  - With `full=True` (CLI `polscan detect run --once --full`, to be run after a backfill): insider with `since=None`, skill regardless of its interval, wash for every completed UTC day that has rows in `pair_daily`.
  - Each in its own transaction and `job_run`, stats from `DetectorResult.as_stats()`.
- Produces: loops `run_enrich_loop(...)` and `run_detect_loop(...)` with `sleep`, `clock` and `max_cycles` parameters like `run_live_loop` in plan 1.
- Added while implementing: the loops are `run_enrich_loop(engine, gamma, data_api, cfg: DetectSettings, *, sleep, clock, max_cycles)` and `run_detect_loop(engine, cfg: DetectSettings, *, sleep, clock, max_cycles)`; their `clock` returns an aware `datetime` and their intervals are `cfg.enrich_poll_seconds` and `cfg.detect_poll_seconds`. A job's `started_at` is a `clock()` value of its own, taken before the call's. `run_detect_once` catches `Exception` around each detector, as `run_enrich_once` does around each step, so that one failing detector does not keep the others from running; its result holds the detectors that ran and succeeded. The CLI accepts `--full` only together with `--once`.

- [x] **Step 1: Write the failing tests**

```python
def test_enrich_once_runs_three_jobs_and_survives_one_failure(engine, clean_db):
    # one market is due; FakeGamma raises ApiError; FakeDataApi works
    run_enrich_once(engine, failing_gamma, data_api, clock=lambda: NOW)
    assert fetch_all(engine, "SELECT job, ok FROM job_runs ORDER BY id") == \
        [("enrich_markets", False), ("enrich_resolutions", True), ("enrich_wallets", True)]
    # the failed step was committed: its market is marked and is not asked for again in the next cycle
    assert fetch_all(engine, "SELECT meta_fetched_at FROM markets") == [(NOW,)]
    assert fetch_all(engine, "SELECT stats->>'failed' FROM job_runs WHERE job = 'enrich_markets'") == [("1",)]

def test_detect_schedule(engine, clean_db):
    run_detect_once(engine, CFG, NOON)
    run_detect_once(engine, CFG, NOON + 5 * MIN)
    jobs = [j for (j,) in fetch_all(engine, "SELECT job FROM job_runs WHERE ok ORDER BY id")]
    assert jobs == ["detect_insider", "detect_skill", "detect_wash", "detect_insider"]

def test_insider_since_comes_from_last_successful_run(engine, clean_db): ...
def test_wash_runs_again_after_midnight(engine, clean_db): ...
def test_wash_does_not_run_before_ten_past_midnight(engine, clean_db): ...
def test_full_run_covers_every_day_in_pair_daily(engine, clean_db): ...     # rows on three past days, full=True: signals for all three
def test_wallet_enrichment_runs_in_chunks_of_20(engine, clean_db): ...        # 45 due wallets: three chunks, 45 fetched

# added by the review of this task (MARKETS_PER_CALL and TOKENS_PER_CALL set to 1 or 2)
def test_market_enrichment_repeats_its_call_within_one_pass(engine, clean_db, monkeypatch): ...    # 5 markets: calls of 2, 2, 1, one job
def test_market_enrichment_stops_after_its_calls_per_pass(engine, clean_db, monkeypatch): ...
def test_a_call_that_finds_no_market_ends_the_repetition(engine, clean_db, monkeypatch): ...       # the next pass goes on
def test_a_failed_batch_ends_the_repetition_of_its_step(engine, clean_db, monkeypatch): ...        # one market marked, not three
def test_resolution_checks_repeat_while_tokens_resolve(engine, clean_db, monkeypatch): ...
def test_resolution_checks_stop_after_their_calls_per_pass(engine, clean_db, monkeypatch): ...
def test_the_default_calls_per_pass(): ...
def test_full_run_on_an_empty_database_records_three_successful_jobs(engine, clean_db): ...
```

- [x] **Step 2: Run to verify failure** (`uv run pytest tests/enrich/test_runner.py tests/detect/test_runner.py -v`, expected FAIL)
- [x] **Step 3: Implement the runners, CLI commands, compose services and the README section "Signals and their settings"** (the three detectors in one paragraph each, the settings table of Task 4, and the sentence that signals are indicators for manual review, not evidence).
- [x] **Step 4: Verify offline** (`make check`, expected all pass; `docker compose config --quiet`, expected exit code 0)
- [x] **Step 5: Verify against real data**

Run, with the database plan 1 filled: `uv run polscan enrich run --once && uv run polscan detect run --once && uv run python -c "from polscan.db import get_engine; from sqlalchemy import text; c = get_engine().connect(); print(c.execute(text('select job, ok, stats from job_runs order by id desc limit 6')).all()); print(c.execute(text('select detector, severity, count(*) from signals group by 1, 2')).all())"`
Expected: six job rows with `ok` true; markets with `meta_fetched_at` set. Zero signals is a valid result on a young database; report the counts as they are.

- [x] **Step 6: Commit**

```bash
git add -A && git commit -m "Add enrich and detect loops, CLI commands and compose services"
```

## Done when

- `make check` passes.
- After `enrich run --once` and `detect run --once` on real data, `job_runs` shows six successful jobs.
- Every Review Focus line has its test.
