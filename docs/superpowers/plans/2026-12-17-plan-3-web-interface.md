# Polymarket Scanner Plan 3: Web Interface

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. If the Superpowers plugin is not installed, follow `CLAUDE.md` in the repository root instead: one task at a time, test first, commit per task.

**Goal:** A local web interface to see ingest health and the detection funnel, filter and review signals, inspect wallets, markets and trades, and search.

**Architecture:** A FastAPI application renders Jinja2 templates on the server. Each page has a query module (SQL in, plain dataclasses out) and a route module. Filters and paging reload only the result table through HTMX. Charts are drawn by Chart.js from JSON embedded in the page. The application only reads and writes PostgreSQL; it never calls the Polymarket APIs.

**Tech Stack:** As plan 1, plus FastAPI, Uvicorn, Jinja2, python-multipart; HTMX 2.x and Chart.js 4.x as vendored static files (no Node toolchain).

**Spec:** `docs/superpowers/specs/2026-12-17-polymarket-scanner-design.md` (sections 6, 7.4, 8).

**Depends on:** plan 1 merged. Uses from plan 1: `Settings`, `get_engine`, schema tables, fixtures `engine`, `conn`, and the `add_*` helpers in `tests/factories.py`. All tests seed their own rows, so this plan can run in parallel with plan 2. The only import from plan 2 is `polscan.enrich.wallets.request_wallet_stats` in the wallet page (Task 4, added in the review after both plans were merged).

## Global Constraints

- All constraints of plan 1 apply (English and ASCII only, `Decimal`, offline default tests, real PostgreSQL in tests).
- The server binds to `settings.web_host` (default `127.0.0.1`). No authentication.
- Jinja2 autoescape stays on. No `|safe` on any value that originates from the database. Wallet names, pseudonyms, market titles and notes are untrusted text.
- No inline JavaScript and no inline event handlers. Every response carries `Content-Security-Policy: default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'` and the headers `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: same-origin`, `Cross-Origin-Opener-Policy: same-origin` and `Cross-Origin-Resource-Policy: same-origin` (constant `SECURITY_HEADERS` in `app.py`). The directives after `img-src` and the five headers were added by the security review of 2026-12-17: `default-src` does not cover framing, so another site could frame the interface and steer clicks onto the review form; the resource policy keeps another site from probing which wallet and signal pages exist. The referrer policy must not be `no-referrer`: browsers then send `Origin: null` with the interface's own form posts, which the cross-site rule below refuses.
- A request with any method other than `GET`, `HEAD` or `OPTIONS` whose `Origin` header is present and names another host or port than the request's `Host` (or is `null` or unparsable) is answered with `403`. A request without `Origin` is let through: browsers send the header with every cross-site `POST`, command line clients and the tests send none.
- A request whose `Host` header names anything but `localhost`, `127.0.0.1` or `settings.web_host` (any port) is answered with `400`. This stops a hostile page that points its own host name at `127.0.0.1` (DNS rebinding). Added in the review of Task 1; the spec does not ask for it. Consequence: the interface cannot be opened under another name (for example a LAN address) unless `POLSCAN_WEB_HOST` is set to that name.
- Route modules live in `src/polscan/web/routes/`; each defines `router = APIRouter()`, and `create_app` includes every module of that package. No task edits `app.py` to add a page. Route functions take the database connection as `conn: Conn` (`polscan.web.deps.Conn`) and render with `polscan.web.app.templates`.
- Every list query has a `LIMIT`. Lists page by keyset with 50 rows; no `OFFSET`, no `count(*)` over `trades`.
- Wording: "signal", "score", "reason". Never "fraud detected", "insider" as a label for a person, or similar. Every page that shows signals contains the sentence: `Signals are statistical indicators for manual review, not evidence of wrongdoing.`
- Routes: `/`, `/signals`, `/signals/{id}`, `/signals/{id}/review`, `/wallets/{address}`, `/wallets/{address}/request-stats`, `/markets/{condition_id}`, `/trades`, `/search`, `/healthz`, `/static/...`.
- A request with the header `HX-Request: true` to a list route returns only the list partial (no `<html>` element). Both answers of such a route carry `Vary: HX-Request`: the list forms push the URL of the partial into the browser history, and without the header a later full load of that URL (Back from a detail page) is answered from the cache with the partial, a page without navigation and styles (observed in Chromium in the review of Tasks 2 to 6).

## Review Focus

1. Empty database: every page answers `200` with an empty-state text. Tests in Tasks 2 to 8.
2. Unknown or malformed ids (`/wallets/xyz`, `/signals/999999`, `/markets/0x12`): `404`, never `500`. Tests in Tasks 3, 4, 5.
3. Hostile text in a wallet name, market title or note (`<script>alert(1)</script>`): rendered escaped. Tests in Tasks 2, 3, 4.
4. Garbage paging cursor or filter value: `400` or `422`, never `500`. Test in Task 2.
5. Search text containing `%`, `_` or a backslash: treated literally. Test in Task 7.
6. Cross-site `POST`: `403` and no change. Test in Task 3.

---

### Task 1: Application skeleton

**Files:**
- Modify: `pyproject.toml` (dependencies), `src/polscan/cli.py` (`polscan web`)
- Create: `src/polscan/web/__init__.py`, `app.py`, `deps.py`, `paging.py`, `formatting.py`, `routes/__init__.py`, `queries/__init__.py` (the two packages are empty; later tasks add modules to them)
- Create: `src/polscan/web/templates/base.html`, `templates/error.html`, `static/app.css`, `static/charts.js`, `static/vendor/htmx.min.js`, `static/vendor/chart.umd.js`, `static/vendor/VERSIONS.md`
- Test: `tests/web/conftest.py`, `tests/web/test_app.py`, `tests/web/test_paging.py`, `tests/web/test_formatting.py`

**Interfaces:**
- Produces: `create_app(engine: Engine | None = None) -> FastAPI`; `polscan.web.deps.get_conn` (FastAPI dependency yielding a `Connection` inside a transaction that commits on success and rolls back on error).
- Produces: `polscan.web.deps.Conn` = `Annotated[Connection, Depends(get_conn, scope="function")]`, the parameter type of every route function that uses the database. Scope `function` commits when the route function returns, before the response is sent. With a plain `Depends(get_conn)` FastAPI commits after the response, and the `GET` that follows a `303` can still read the old row (measured in the review of Task 1: 7 stale reads in 300 redirects).
- Produces: `create_app` includes the `router` of every module in `polscan.web.routes`, renders `error.html` for every `HTTPException` and, with status `500` and without the error text, for every unhandled exception, and exports `templates` (the shared `Jinja2Templates`) at module level.
- Produces (tests): fixture `client` = `TestClient(create_app(engine), base_url="http://localhost")` with `get_conn` overridden to yield the rolled-back `conn` fixture, so seeded rows are visible and nothing persists. A test that needs a `500` response builds its own `TestClient(..., raise_server_exceptions=False)`.
- Produces: `encode_cursor(values: Sequence[int | str]) -> str` (URL-safe base64 of JSON) and `decode_cursor(token: str | None) -> list | None` (`None` for `None`; raises `HTTPException(400)` for anything undecodable). A decoded cursor is a non-empty list of ints in the `bigint` range and strings without NUL or lone surrogates. The list query that receives it still checks its length and the type of each value for its sort order, parses timestamps itself, and raises `HTTPException(400)` on a mismatch (Review Focus 4).
- Produces: `@dataclass class Page[T]` with `rows: list[T]`, `next_cursor: str | None`.
- Produces Jinja filters registered in `create_app`: `usd` (`Decimal("1234.5")` to `$1,234.50`, `None` to `n/a`), `shares` (`1,234.57`), `pct` (`0.4567` to `45.7%`), `short_addr` (`0x1234...abcd`), `ts` (UTC `YYYY-MM-DD HH:MM`), `ago` (`3 min ago`, given `now`).
- Produces: `base.html` with navigation (Dashboard, Signals, Trades, a search box posting `GET /search`), a `content` block, a footer with the sentence `All times are UTC.` (the `ts` filter prints no zone), and script tags for the two vendored files and `charts.js` (all `defer`). It carries `<meta name="htmx-config" content='{"includeIndicatorStyles": false, "historyRestoreAsHxRequest": false}'>`: HTMX otherwise injects a `<style>` element that the Content-Security-Policy blocks, and otherwise reloads a page that has dropped out of its history cache (10 entries) with `HX-Request: true`, receives the list partial and replaces the whole body with it. No template uses a `style=` attribute; all styling is in `app.css`.
- Produces: `charts.js`: for every `<canvas data-chart="ID">` reads the JSON in `<script type="application/json" id="ID">` (`{"type", "labels", "datasets", "x_title", "y_title"}`) and renders a Chart.js chart with axis titles and, for more than one dataset, a legend. The canvas sits in `<div class="chart">` (fixed height in `app.css`) with the JSON element next to it. After an HTMX swap the script renders the charts of the new content and destroys the charts of removed canvases. `Decimal` values go into the JSON as strings (`tojson` cannot serialize `Decimal`; Chart.js converts numeric strings).
- Vendored files: take the minified HTMX 2.x build and the Chart.js 4.x UMD build from the packages' `dist` folders on `registry.npmjs.org` (`htmx.org`, `chart.js`); record exact versions and SHA-256 sums in `VERSIONS.md`.

- [x] **Step 1: Write the failing tests**

```python
# tests/web/test_app.py
def test_healthz(client):
    assert client.get("/healthz").json() == {"ok": True}

def test_static_vendor_files_are_served(client):
    assert client.get("/static/vendor/htmx.min.js").status_code == 200
    assert client.get("/static/vendor/chart.umd.js").status_code == 200

def test_csp_header_on_every_response(client):
    assert client.get("/healthz").headers["content-security-policy"] == CSP   # the policy of Global Constraints

def test_unknown_route_renders_404_page(client):
    r = client.get("/nope")
    assert r.status_code == 404 and "<nav" in r.text

def test_htmx_indicator_styles_are_disabled(client):
    assert "includeIndicatorStyles" in client.get("/nope").text and " style=" not in client.get("/nope").text

def test_base_template_has_no_inline_script(client):
    assert re.search(r"<script(?![^>]*\b(src|type=\"application/json\"))", client.get("/nope").text) is None

# tests/web/test_paging.py
def test_cursor_round_trip():
    assert decode_cursor(encode_cursor([95, "2026-12-17T10:00:00+00:00", 7])) == [95, "2026-12-17T10:00:00+00:00", 7]

def test_none_and_garbage():
    assert decode_cursor(None) is None
    with pytest.raises(HTTPException) as e: decode_cursor("%%%not-base64")
    assert e.value.status_code == 400

# tests/web/test_formatting.py
def test_filters():
    assert usd(Decimal("1234.5")) == "$1,234.50" and usd(None) == "n/a"
    assert pct(Decimal("0.4567")) == "45.7%"
    assert short_addr("0x" + "ab" * 20) == "0xabab...abab"
    assert ts(datetime(2026, 12, 17, 11, 4, 18, tzinfo=UTC)) == "2026-12-17 11:04"
```

- [x] **Step 2: Run to verify failure** (`uv run pytest tests/web -v`, expected FAIL: package missing)
- [x] **Step 3: Implement the skeleton and vendor the two files**
- [x] **Step 4: Verify** (`make check`, expected all pass; `uv run polscan web --help` prints usage)
- [x] **Step 5: Commit**

```bash
git add -A && git commit -m "Add web application skeleton with vendored HTMX and Chart.js"
```

---

### Task 2: Signal list

**Files:**
- Create: `src/polscan/web/queries/signals.py`, `routes/signals.py`, `templates/signals.html`, `templates/partials/signal_table.html` (the packages `queries` and `routes` exist since Task 1)
- Test: `tests/web/test_signals_list.py`

**Interfaces:**
- Produces: `@dataclass class SignalFilter` with `detector: str | None`, `severity: str | None`, `status: str | None`, `outcome: str | None`, `tag: str | None` (tag slug), `date_from: date | None`, `date_to: date | None` (on `created_at`, inclusive), `min_score: int = 0`, `sort: Literal["score", "time"] = "score"`.
- Produces: `@dataclass class SignalRow` with `id`, `detector`, `score`, `severity`, `status`, `outcome`, `created_at`, `updated_at`, `wallet_address`, `wallet_name`, `related_wallet_address`, `market_condition_id`, `market_title`, `reasons: list[str]`.
- Produces: `list_signals(conn: Connection, f: SignalFilter, cursor: list | None, limit: int = 50) -> Page[SignalRow]`. Sort `score`: `(score DESC, id DESC)`; sort `time`: `(created_at DESC, id DESC)`; the cursor holds the last row's sort values. The module also exports `SIGNAL_COLUMNS`, `SIGNAL_FROM` and `signal_row`, which the wallet and market queries use to return `SignalRow` lists.
- Produces: `GET /signals` with query parameters named like the filter fields plus `cursor`. Invalid enum or number values give `422` (FastAPI validation).
- Produces (review): migration `0003` and `schema.py` add the indexes `ix_signals_score_id` on `signals (score DESC, id DESC)`, `ix_signals_created_at_id` on `signals (created_at DESC, id DESC)` (it replaces `ix_signals_created_at`) and `ix_signals_related_wallet_id` on `signals (related_wallet_id)`. The first two serve the two sort orders of the list with keyset paging (about 100 ms without them on 50,000 signals, below 1 ms with them); the third serves "signals of this wallet" on the wallet page.

- [x] **Step 1: Write the failing tests**

```python
def test_empty_state(client):
    r = client.get("/signals")
    assert r.status_code == 200 and "No signals match" in r.text
    assert "Signals are statistical indicators for manual review, not evidence of wrongdoing." in r.text

def test_filters_combine(client, conn):
    w = add_wallet(conn, address=W1, name="alice")
    add_signal(conn, w, detector="insider", score=80, severity="high", dedup_key="a")
    add_signal(conn, w, detector="skill", score=55, severity="medium", dedup_key="b")
    add_signal(conn, w, detector="insider", score=35, severity="low", dedup_key="c", status="dismissed")
    text_ = client.get("/signals", params={"detector": "insider", "min_score": 50}).text
    assert text_.count('data-signal-id="') == 1 and "alice" in text_

def test_tag_filter(client, conn): ...           # signal on a market tagged "politics" is found with tag=politics only

def test_keyset_paging_covers_all_rows_once(client, conn):
    w = add_wallet(conn)
    for i in range(120): add_signal(conn, w, score=30 + i % 7, dedup_key=str(i))
    seen, cursor = [], None
    for _ in range(3):
        page = list_signals(conn, SignalFilter(), cursor)
        seen += [r.id for r in page.rows]; cursor = decode_cursor(page.next_cursor)
    assert len(seen) == len(set(seen)) == 120 and page.next_cursor is None

def test_htmx_request_returns_partial(client):
    r = client.get("/signals", headers={"HX-Request": "true"})
    assert "<html" not in r.text and "<table" in r.text

def test_hostile_wallet_name_is_escaped(client, conn):
    add_signal(conn, add_wallet(conn, name="<script>alert(1)</script>"), score=90, severity="high")
    body = client.get("/signals").text
    assert "<script>alert(1)</script>" not in body and "&lt;script&gt;alert(1)&lt;/script&gt;" in body

def test_bad_inputs(client):
    assert client.get("/signals", params={"min_score": "abc"}).status_code == 422
    assert client.get("/signals", params={"cursor": "garbage!"}).status_code == 400
```

- [x] **Step 2: Run to verify failure** (`uv run pytest tests/web/test_signals_list.py -v`, expected FAIL)
- [x] **Step 3: Implement query, route and templates.** The filter form uses `hx-get="/signals"`, `hx-target` on the table container and `hx-push-url="true"`; the "Next" link carries the cursor the same way.
- [x] **Step 4: Verify** (`make check`, expected all pass)
- [x] **Step 5: Commit**

```bash
git add -A && git commit -m "Add signal list with filters and keyset paging"
```

---

### Task 3: Signal detail and review

**Files:**
- Modify: `queries/signals.py`, `routes/signals.py`
- Create: `templates/signal_detail.html`, `templates/partials/review_form.html`, `templates/partials/trade_table.html`
- Test: `tests/web/test_signal_detail.py`

**Interfaces:**
- Produces: `get_signal(conn, signal_id: int) -> SignalDetail | None` (`SignalRow` fields plus `features: dict`, `note: str | None`, `window_day`, `token_outcome`; it also carries the row ids `wallet_id`, `related_wallet_id`, `market_id`, `token_id` that `signal_trades` needs). `TradeView` lives in `polscan.web.queries.signals`.
- Produces: `@dataclass class TradeView` with `ts`, `tx_hash: str` (hex with `0x`), `wallet_address`, `market_condition_id`, `market_title`, `outcome`, `side: str`, `price`, `size`, `cash_usd`; `signal_trades(conn, s: SignalDetail, limit: int = 200) -> list[TradeView]`: for `insider` the wallet's trades in the signal's token, newest first; for `wash_self` and `wash_pair` the trades of both wallets in the signal's market on `window_day`; for `skill` an empty list.
- Produces: `set_review(conn, signal_id: int, status: str, note: str) -> bool` (false when the id does not exist; an empty note is stored as `NULL`; `note` is cut at 2000 characters).
- Produces: `GET /signals/{id}`; `POST /signals/{id}/review` with form fields `status` (one of the four values, else `422`) and `note`. With `HX-Request` it returns the review partial, otherwise `303` to the detail page.
- Produces: `templates/partials/trade_table.html`, reused by Tasks 4, 5 and 6; each row links the transaction to `https://polygonscan.com/tx/<hash>`.

- [x] **Step 1: Write the failing tests**

```python
def test_detail_shows_features_reasons_and_trades(client, conn):
    # insider signal with features {"points": {"fresh": 25}}, reasons ["Wallet was 0.5 days old at its first fill"], two trades
    body = client.get(f"/signals/{sid}").text
    assert "Wallet was 0.5 days old at its first fill" in body and body.count("polygonscan.com/tx/0x") == 2
    assert "not evidence of wrongdoing" in body

def test_unknown_signal_is_404(client):
    assert client.get("/signals/999999").status_code == 404

def test_review_updates_status_and_note(client, conn):
    r = client.post(f"/signals/{sid}/review", data={"status": "watching", "note": "check again after resolution"}, follow_redirects=False)
    assert r.status_code == 303
    assert one(conn, "SELECT status, note FROM signals WHERE id = :i", i=sid) == ("watching", "check again after resolution")

def test_review_rejects_unknown_status(client, conn):
    assert client.post(f"/signals/{sid}/review", data={"status": "guilty", "note": ""}).status_code == 422
    assert one(conn, "SELECT status FROM signals WHERE id = :i", i=sid) == ("new",)

def test_cross_site_post_is_rejected(client, conn):
    r = client.post(f"/signals/{sid}/review", data={"status": "dismissed", "note": ""}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    assert one(conn, "SELECT status FROM signals WHERE id = :i", i=sid) == ("new",)

def test_note_is_escaped(client, conn): ...        # note "<img src=x onerror=1>" appears escaped on the detail page
def test_wash_pair_detail_lists_trades_of_both_wallets_on_that_day_only(client, conn): ...
```

- [x] **Step 2: Run to verify failure** (`uv run pytest tests/web/test_signal_detail.py -v`, expected FAIL)
- [x] **Step 3: Implement.** The origin check is an application middleware, so it covers every `POST` route.
- [x] **Step 4: Verify** (`make check`, expected all pass)
- [x] **Step 5: Commit**

```bash
git add -A && git commit -m "Add signal detail page and review form"
```

---

### Task 4: Wallet page

**Files:**
- Create: `queries/wallets.py`, `routes/wallets.py`, `templates/wallet.html`
- Test: `tests/web/test_wallet_page.py`

**Interfaces:**
- Produces: `get_wallet(conn, address: str) -> WalletProfile | None` (all `wallets` columns; lookup by lowercased address; `None` unless the text matches `^0x[0-9a-fA-F]{40}$`).
- Produces: `wallet_positions(conn, wallet_id, limit: int = 100) -> list[PositionView]` (per token: market title and condition id, outcome, `buy_shares`, `buy_cash`, `sell_shares`, `sell_cash`, `net_shares`, `avg_buy_price`, `final_price`, `first_ts`, `last_ts`; ordered by `buy_cash` descending).
- Produces: `wallet_daily_cash(conn, wallet_id, days: int = 90, *, now: datetime, max_trades: int = DAILY_CASH_MAX_TRADES) -> list[tuple[date, Decimal, Decimal]]` (UTC day, buy cash, sell cash, from `trades`). Reads at most the newest `max_trades` (100,000) trades of the window through `(wallet_id, ts)`; when the window holds more, the oldest day of that sample is incomplete and left out (unless it is the only day). Added in Task 4 so that the page stays fast for a market maker with millions of trades.
- Produces: `wallet_deposits(conn, wallet_id, limit: int = 50)`, `wallet_counterparties(conn, wallet_id, days: int = 30, *, now: datetime, limit: int = 20)` (other wallet address, fills, cash, from `pair_daily`; self trades left out), `wallet_signals(conn, wallet_id, limit: int = 50) -> list[SignalRow]`.
- Produces: `GET /wallets/{address}`; `POST /wallets/{address}/request-stats` (calls `polscan.enrich.wallets.request_wallet_stats`, redirects `303`). The enrich loop serves the oldest request first, so a wallet that is already waiting keeps its `stats_requested_at`; setting it to the current time again would move the wallet to the end of the queue and, during a running enrich pass, make the next pass fetch it a second time. Changed in the review of Tasks 2 to 6.
- The page links to `https://polymarket.com/profile/<address>`. This URL pattern was not verified on 2026-12-17 (host not reachable from the planning session); open it once by hand and correct the pattern if it does not resolve.

- [x] **Step 1: Write the failing tests**

```python
def test_wallet_page_sections(client, conn):
    # wallet W1 with stats, two positions, three trades on two days, one deposit, one signal, one counterparty
    body = client.get(f"/wallets/{W1}").text
    for needle in ("Positions", "Deposits", "Counterparties", "Signals", 'data-chart="wallet-daily-cash"'):
        assert needle in body

def test_daily_cash_series(conn):
    assert wallet_daily_cash(conn, w, days=90, now=NOW) == [(D1, Decimal("30"), Decimal("0")), (D2, Decimal("5"), Decimal("12"))]

def test_positions_are_capped_and_ordered(conn):
    # 130 positions
    rows = wallet_positions(conn, w)
    assert len(rows) == 100 and rows[0].buy_cash >= rows[-1].buy_cash

def test_address_is_case_insensitive(client, conn):
    assert client.get(f"/wallets/{W1.upper().replace('0X', '0x')}").status_code == 200

def test_unknown_and_malformed_addresses_are_404(client):
    assert client.get("/wallets/0x" + "9" * 40).status_code == 404
    assert client.get("/wallets/xyz").status_code == 404

def test_wallet_without_stats_shows_request_button_and_post_sets_flag(client, conn): ...
def test_empty_wallet_renders(client, conn): ...          # wallet row only: 200, empty-state texts
def test_hostile_pseudonym_is_escaped(client, conn): ...
```

- [x] **Step 2: Run to verify failure** (`uv run pytest tests/web/test_wallet_page.py -v`, expected FAIL)
- [x] **Step 3: Implement.** The chart JSON goes into `<script type="application/json" id="wallet-daily-cash">`, built with the `tojson` filter; below the canvas, the same numbers as a table inside `<details>`.
- [x] **Step 4: Verify** (`make check`, expected all pass)
- [x] **Step 5: Commit**

```bash
git add -A && git commit -m "Add wallet page"
```

---

### Task 5: Market page

**Files:**
- Create: `queries/markets.py`, `routes/markets.py`, `templates/market.html`
- Test: `tests/web/test_market_page.py`

**Interfaces:**
- Produces: `get_market(conn, condition_id: str) -> MarketView | None` (all `markets` columns, `tags: list[str]`, `tokens: list[TokenView]` with outcome, `resolved`, `final_price`; `None` unless the text matches `^0[xX][0-9a-fA-F]{62,64}$`; looked up lowercased).
- Produces: `market_hourly_prices(conn, market_id, days: int = 30, *, now: datetime, max_trades: int = HOURLY_PRICE_MAX_TRADES) -> dict[str, list[tuple[datetime, Decimal]]]` (per outcome: hour, cash-weighted average price `sum(cash_usd) / sum(size)`, trades in `(now - days, now]`). Reads at most the newest `max_trades` (100,000) trades of each token through `(token_id, ts)`; when a token has more in the window, the oldest hour of its sample is incomplete and left out (unless it is the only hour), and the page says so. Added in the review of Tasks 2 to 6: without the limit the page of a market with millions of trades in 30 days aggregated all of them (measured on PostgreSQL 16: 0.8 s for 600,000 trades; with the limit 0.2 to 0.3 s for 3,000,000). It runs one statement per token: with the token id as a value the planner stops the index scan at the limit, while in a join over the market's tokens it reads and sorts every trade of the window. The page passes `now = markets.last_trade_ts` (the current time when it is not set), so a market that stopped trading still shows its last 30 days.
- Produces: `market_top_positions(conn, market_id, limit: int = 50) -> list[PositionView]` (largest `buy_cash` first, with wallet address and name; `PositionView` here is its own dataclass in `queries/markets.py`, because Task 4 defines its `PositionView` in parallel and without wallet columns), `market_signals(conn, market_id, limit: int = 50) -> list[SignalRow]`.
- Produces: `GET /markets/{condition_id}`; link to `https://polymarket.com/event/<event_slug>` when `event_slug` is set (pattern not verified, same note as Task 4).

- [x] **Step 1: Write the failing tests**

```python
def test_market_page_sections(client, conn):
    body = client.get(f"/markets/{C1}").text
    for needle in ("Largest positions", "Signals", 'data-chart="market-prices"', "politics"):
        assert needle in body

def test_hourly_price_is_cash_weighted(conn):
    # same hour, outcome Yes: 10 shares at 0.20 and 30 shares at 0.40
    assert market_hourly_prices(conn, m, days=30, now=NOW)["Yes"] == [(HOUR_START, Decimal("0.35"))]

def test_resolved_market_shows_final_prices(client, conn): ...
def test_market_without_metadata_renders(client, conn): ...       # only condition_id and feed title
def test_unknown_and_malformed_ids_are_404(client):
    assert client.get("/markets/0x" + "0" * 64).status_code == 404
    assert client.get("/markets/0x12").status_code == 404
```

- [x] **Step 2: Run to verify failure** (`uv run pytest tests/web/test_market_page.py -v`, expected FAIL)
- [x] **Step 3: Implement**
- [x] **Step 4: Verify** (`make check`, expected all pass)
- [x] **Step 5: Commit**

```bash
git add -A && git commit -m "Add market page"
```

---

### Task 6: Trade explorer

**Files:**
- Create: `queries/trades.py`, `routes/trades.py`, `templates/trades.html`, `templates/partials/trade_results.html` (the result area that the page and its HTMX requests render)
- Test: `tests/web/test_trades.py`

**Interfaces:**
- Produces: `@dataclass class TradeFilter` with `wallet: str | None` (address), `market: str | None` (condition id), `side: Literal["BUY", "SELL"] | None`, `min_cash: Decimal | None`, `ts_from: datetime | None`, `ts_to: datetime | None`.
- Produces: `list_trades(conn, f: TradeFilter, cursor: list | None, now: datetime, limit: int = 50) -> Page[TradeView]`, ordered `(ts DESC, trade_key DESC)`. When neither `wallet` nor `market` is given, the time range is clamped to at most 24 hours ending at `ts_to` (default `now`), so the query never scans more than one day of `trades`. An address or condition id that is not in the database gives an empty page.
- Produces: `GET /trades` with the filter fields and `cursor` as query parameters; uses `partials/trade_table.html`; HTMX partial as in Task 2.

- [x] **Step 1: Write the failing tests**

```python
def test_filter_by_wallet_side_and_min_cash(conn):
    page = list_trades(conn, TradeFilter(wallet=W1, side="BUY", min_cash=Decimal("100")), None, now=NOW)
    assert [(t.side, t.cash_usd) for t in page.rows] == [("buy", Decimal("250")), ("buy", Decimal("100"))]  # TradeView spells the side in lower case

def test_unfiltered_query_is_clamped_to_24_hours(conn):
    # trades at NOW - 1 h and NOW - 30 h
    assert len(list_trades(conn, TradeFilter(), None, now=NOW).rows) == 1

def test_paging_over_identical_timestamps(conn):
    # 120 trades with the same ts
    ...  # three pages, 120 distinct rows

def test_unknown_wallet_gives_empty_page(client):
    r = client.get("/trades", params={"wallet": "0x" + "9" * 40})
    assert r.status_code == 200 and "No trades match" in r.text

def test_bad_filter_values(client):
    assert client.get("/trades", params={"side": "HOLD"}).status_code == 422
```

- [x] **Step 2: Run to verify failure** (`uv run pytest tests/web/test_trades.py -v`, expected FAIL)
- [x] **Step 3: Implement**
- [x] **Step 4: Verify** (`make check`, expected all pass)
- [x] **Step 5: Commit**

```bash
git add -A && git commit -m "Add trade explorer"
```

---

### Task 7: Search

**Files:**
- Create: `queries/search.py`, `routes/search.py`, `templates/search.html`
- Test: `tests/web/test_search.py`

**Interfaces:**
- Produces: `@dataclass class SearchResults` with `wallets: list[WalletHit]` (address, name, pseudonym), `markets: list[MarketHit]` (condition id, title, slug), `redirect: str | None`, `message: str | None`.
- Produces: `search(conn, q: str, limit: int = 20) -> SearchResults`, after trimming `q`:
  1. `^0x[0-9a-fA-F]{40}$`: `redirect` to the wallet page when the wallet exists, else no results.
  2. `^0x[0-9a-fA-F]{62,64}$`: `redirect` to the market page when it exists, else no results.
  3. `^0x[0-9a-fA-F]{4,39}$` (at least 6 characters in total): wallets whose address starts with it (`LIKE prefix || '%'`).
  4. Other text of at least 3 characters: wallets where `name` or `pseudonym` contains it and markets where `title` or `slug` contains it, case-insensitive (`ILIKE`, served by the trigram indexes), `%`, `_` and backslash escaped.
  5. Shorter text: `message = "Enter at least 3 characters."`.
- Produces: `GET /search?q=`: `303` to `redirect` when set, else the result page.

- [x] **Step 1: Write the failing tests**

```python
def test_full_address_redirects_to_wallet(client, conn):
    add_wallet(conn, address=W1)
    r = client.get("/search", params={"q": W1.upper().replace("0X", "0x")}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/wallets/{W1}"

def test_condition_id_redirects_to_market(client, conn): ...

def test_address_prefix(conn):
    add_wallet(conn, address="0xabc123" + "0" * 34); add_wallet(conn, address="0xabd999" + "0" * 34)
    assert [w.address[:8] for w in search(conn, "0xabc1").wallets] == ["0xabc123"]

def test_text_matches_names_and_titles_case_insensitively(conn):
    add_wallet(conn, name="AlphaRaccoon"); add_market(conn, title="Will the raccoon win?")
    r = search(conn, "RACCOON")
    assert len(r.wallets) == 1 and len(r.markets) == 1

def test_wildcards_are_literal(conn):
    add_market(conn, title="100% sure"); add_market(conn, title="1000 sure")
    assert [m.title for m in search(conn, "100%").markets] == ["100% sure"]
    assert search(conn, "a_b").markets == []

def test_short_query_message(client):
    assert "Enter at least 3 characters." in client.get("/search", params={"q": "ab"}).text

def test_no_results_page(client):
    assert "No results" in client.get("/search", params={"q": "zzzzzz"}).text
```

- [x] **Step 2: Run to verify failure** (`uv run pytest tests/web/test_search.py -v`, expected FAIL)
- [x] **Step 3: Implement**
- [x] **Step 4: Verify** (`make check`, expected all pass)
- [x] **Step 5: Commit**

```bash
git add -A && git commit -m "Add search for wallets and markets"
```

---

### Task 8: Dashboard, compose service, smoke check

**Files:**
- Create: `queries/dashboard.py`, `routes/dashboard.py`, `templates/dashboard.html`, `scripts/smoke_web.py`
- Modify: `docker-compose.yml` (service `web`, port `127.0.0.1:8000:8000`, `POLSCAN_WEB_HOST=0.0.0.0` inside the container only), `README.md`
- Test: `tests/web/test_dashboard.py`

**Interfaces:**
- Produces: `ingest_health(conn, now) -> IngestHealth` with `last_ok_at: datetime | None`, `lag_seconds: int | None` (from the newest successful `ingest_live` row's stats), `rows_per_hour: list[tuple[datetime, int]]` (sum of `stats.inserted` per hour, last 24 hours), `mixed_tx_24h: int`, `unpaired_tx_24h: int`, `stale: bool` (no successful `ingest_live` run in the last 5 minutes).
- Produces: `job_status(conn) -> list[JobStatus]` (per job name: last start, ok, error text; jobs: `ingest_live`, `ingest_backfill`, `enrich_markets`, `enrich_resolutions`, `enrich_wallets`, `detect_insider`, `detect_skill`, `detect_wash`; a job that never ran is listed as "never").
- Produces: `funnel(conn, now) -> list[tuple[str, int]]`, in this order: `("Trades ingested (24 h)", sum of inserted)`, `("Wallets active (24 h)", wallets with last_trade_ts in range)`, `("Positions evaluated (24 h)", sum of stats.evaluated of detect_insider)`, `("Open signals: low", n)`, `("Open signals: medium", n)`, `("Open signals: high", n)`, `("Signals reviewed", n)`. Open means status `new` or `watching`; reviewed means `dismissed` or `escalated`.
- Produces: `signals_per_day(conn, days: int = 30, now) -> dict[str, list[tuple[date, int]]]` (per detector, by `created_at`), `top_wallets(conn, limit: int = 20) -> list[TopWallet]` (address, name, highest open score, number of open signals; ordered by score then count).
- Produces: `GET /`.
- Produces: `scripts/smoke_web.py BASE_URL`: requests `/`, `/signals`, `/trades`, `/search?q=test`, `/healthz`, plus the first signal, wallet and market linked from `/signals` when there is one; exits non-zero on any status of 500 or above, printing the failing URL.

- [x] **Step 1: Write the failing tests**

```python
def test_empty_database_dashboard(client):
    body = client.get("/").text
    assert "No ingest run recorded yet" in body and "never" in body

def test_ingest_health_numbers(conn):
    add_job_run(conn, "ingest_live", started_at=NOW - 2 * MIN, ok=True, stats={"inserted": 500, "lag_seconds": 6, "mixed_tx": 1, "unpaired_tx": 4})
    add_job_run(conn, "ingest_live", started_at=NOW - 90 * MIN, ok=True, stats={"inserted": 300, "lag_seconds": 9, "mixed_tx": 0, "unpaired_tx": 2})
    h = ingest_health(conn, NOW)
    assert (h.lag_seconds, h.mixed_tx_24h, h.unpaired_tx_24h, h.stale) == (6, 1, 6, False)
    assert sum(n for _, n in h.rows_per_hour) == 800

def test_stale_ingest_is_flagged(client, conn):
    add_job_run(conn, "ingest_live", started_at=NOW - 20 * MIN, ok=True, stats={"inserted": 1, "lag_seconds": 5})
    assert ingest_health(conn, NOW).stale is True

def test_funnel_counts(conn):
    # 2 open high, 1 open low, 1 dismissed, 1 escalated
    f = dict(funnel(conn, NOW))
    assert (f["Open signals: high"], f["Open signals: low"], f["Open signals: medium"], f["Signals reviewed"]) == (2, 1, 0, 2)

def test_top_wallets_ignore_reviewed_signals(conn): ...
def test_failed_job_shows_error_text(client, conn): ...
def test_dashboard_has_both_charts(client, conn):
    body = client.get("/").text
    assert 'data-chart="ingest-rows-per-hour"' in body and 'data-chart="signals-per-day"' in body
```

- [x] **Step 2: Run to verify failure** (`uv run pytest tests/web/test_dashboard.py -v`, expected FAIL)
- [x] **Step 3: Implement dashboard, compose service, README section "Web interface", smoke script.** The README section says that the interface answers only under `localhost`, `127.0.0.1` and the value of `POLSCAN_WEB_HOST` (Global Constraints).
- [x] **Step 4: Verify offline** (`make check`, expected all pass; `docker compose config --quiet`, expected exit code 0)
- [x] **Step 5: Verify in a browser-like run**

Run: `uv run polscan web &` then `uv run python scripts/smoke_web.py http://127.0.0.1:8000`, then stop the server by its process id.
Expected: the script prints every URL with a status below 500 and exits 0. Where a headless browser is available (Claude Code cloud sessions ship Playwright with Chromium), also load `/` and one wallet page, confirm both canvases drew and the console shows no error and no CSP violation, and attach the screenshots to the task report.

- [x] **Step 6: Commit**

```bash
git add -A && git commit -m "Add dashboard, web compose service and smoke check"
```

## Done when

- `make check` passes.
- `scripts/smoke_web.py` exits 0 against an empty database and against a database filled by plans 1 and 2.
- Every Review Focus line has its test.
