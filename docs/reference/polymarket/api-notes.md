# Polymarket API notes (verified 2026-12-17)

Everything in this file was read from the official docs or observed on the live
API on 2026-12-17. The API changes often (the predictions changelog had entries
on Dec 9, 11 and 15, 2026). Before relying on a detail, re-check it with the
live contract tests (`pytest -m live`) and the changelog:
https://docs.polymarket.com/changelog/predictions.md

Docs index for agents: https://docs.polymarket.com/llms.txt (every page is
available as Markdown by appending `.md` to its URL).

## Hosts

| Host | Use | Auth |
| - | - | - |
| `https://data-api.polymarket.com/v2` | trades, activity, tokens, resolutions, user stats | none |
| `https://gamma-api.polymarket.com` | market and event metadata, tags, public profiles | none |

Data API v1 (routes without `/v2`, offset pagination, camelCase) was retired on
2026-11-02. Do not use it. Older tutorials and most training data describe v1.

The vendored spec `data-api-v2.openapi.json` in this folder is the Data API v2
contract as served at `https://data-api.polymarket.com/v2/openapi.json`
(declared license: MIT).

## Data API v2 conventions

- Envelope: `{"data": ..., "pagination": {"limit", "offset", "has_more", "next_cursor"}}`.
- Pagination is cursor-only. Follow `pagination.next_cursor` until it is `null`.
  Sending `offset` is a `400`. `limit` applies to the first page only.
- Re-send identical filters on every page of `/v2/trades` and `/v2/activity`.
- Field names are snake_case. Amounts are JSON numbers. `size` is shares,
  fields ending in `_usdc` are USD.
- `outcome_index: 999` means the outcome could not be labeled.
- Errors are JSON: `{"error", "code", "retryable", "trace_id"}`. `429` and `503`
  carry `Retry-After` (seconds).
- 2026-12-17 (review probe on `/v2/trades`): a cursor the API cannot use
  (`cursor=abc`, an empty value, or a real cursor with an altered payload,
  that is a signature mismatch) is answered with `400` and
  `{"error": "invalid cursor", "code": "invalid_request", "retryable": false}`.
  Every other `400` probed (`offset=10`, `limit=5000`) carries the same `code`,
  so only the status and the `error` text tell them apart. A cursor is
  base64url JSON with a seek anchor (`ts`, `sq`), the page size and a
  signature. A 7-minute-old cursor still worked; whether cursors ever expire
  was not observed. Re-sending a cursor with another `taker_only` value or
  with `limit` is a `200` (the feed re-anchors silently, as the vendored spec
  warns), so the reader must keep its filters fixed itself.

- 2026-12-17 (plan 1 Task 6, live ingest run): responses carry
  `cache-control: public, max-age=300` and are served through CloudFront
  (`x-cache: Hit from cloudfront`, `age` up to 300). The head page of the bare
  feed (no cursor) is therefore up to 300 seconds stale: polling the same URL
  every 10 seconds returned the same newest timestamp with `age` 11, 21, 31,
  ... A request header `Cache-Control: no-cache` does not bypass the cache; a
  different query string (for example another `limit`) does. Cursor pages are
  cached the same way, but each cursor URL is new, so they are normally fresh.
  Consequence for the scanner: the measured feed lag moves between a few
  seconds and about 300 seconds (average around 100), and live cycles 30
  seconds apart see the same head for up to 5 minutes. No data is lost,
  because the watermark is the newest timestamp served and each walk goes
  down to it minus the overlap. Walking the overlap under an unchanged head
  (about 12 pages of 1000 rows per cycle, 0 rows inserted) repeats the same
  cursor URLs, so since the review of Task 6 a live cycle ends after its
  first page when that page's newest timestamp is not above the watermark
  (spec 7.1, "Unchanged head").
- 2026-12-17 (review of plan 1 Task 6, live loop 16:28 to 16:36 UTC with a
  30-second poll): the head page changed twice, about 300 seconds apart
  (measured lag 30 to 54 seconds on a new head, rising to 300 on the cached
  one). Each walk under a new head covered about 600 seconds of feed in 24
  and 27 pages (23,144 and 26,630 rows, 39 and 44 rows per second with
  `taker_only=false`, about twice the rate sampled at 11:00 UTC). All
  36,039 transactions in the 58,147 rows stored had at least two rows, and
  no transaction had rows with different timestamps.
- 2026-12-17 (same review): a feed cursor issued at about 12:24 UTC was still
  accepted at 16:37 UTC (`200`, 1000 rows continuing at the anchor), so
  cursors live for at least four hours. The decoded cursor also carries a
  row count `d` (the depth below the head: 335000) next to `ts`, `sq` and
  the page size.

## GET /v2/trades

Parameters used by this project: `limit` (max 1000), `cursor`, `taker_only`
(default `true`; `false` adds the maker rows), `user`, `condition`.
`filter_amount` defaults to 0.01 shares and 0 means the same, so fills
smaller than 0.01 shares are never served.

- No filter ("bare feed"): all trades on the platform, newest first, covering
  only the current month plus the previous month. `start` and `end` are ignored.
- `condition=` (up to 20 ids) or `event_id=`: fixed three-year window.
- `user=`: honors `start`/`end`; `start=1` asks for full history.

Row fields: `proxy_wallet`, `side` (`BUY`/`SELL`), `token_id`, `condition_id`,
`size`, `price`, `timestamp` (block time, epoch seconds), `title`, `slug`,
`icon`, `event_slug`, `outcome`, `outcome_index`, `name`, `pseudonym`, `bio`,
`profile_image`, `profile_image_optimized`, `transaction_hash`.

Observed on the live feed:

- Rows are sorted by `timestamp` descending.
- There is no trade id. With `taker_only=false`, fully identical rows occur
  (7 in a sample of 1000). A unique key needs an ordinal among identical rows.
- With `taker_only=false`, a sample of 90 transactions had exactly one taker
  row each, every taker row also appeared unchanged in the both-sides feed, and
  the taker row's `size` equaled the sum of the other rows' sizes.
- Rows carry no taker/maker flag. In a two-row transaction the taker cannot be
  told apart from the maker by size.
- `price` has up to 10 decimal places, `size` up to 6. Parse JSON numbers as
  `Decimal`, never as `float`.
- `token_id` is a decimal string of up to 78 digits.
- `condition_id` is normally 66 characters (`0x` + 64 hex). A 64-character
  value (`0x` + 62 hex) was seen once; `/v2/resolutions` rejects that form with
  a `400` for the whole batch, `/v2/tokens` accepts both.
- 2026-12-17 (live contract tests, 3 pages of 1000 rows with
  `taker_only=false`): 64-character condition ids are not rare. 23 of 3000
  rows (0.77%, 8 distinct ids) had them, all on combo markets (titles joined
  with " AND "). The contract test's 99% threshold for 66-character ids held
  with little margin (99.23%).
- 2026-12-17: most condition ids in the feed (2729 of 3000 rows) end in a long
  run of zeros, e.g. `0x01c3d5...c3` followed by 30 zero hex digits. These are
  polymarket-v2 markets (`/v2/tokens` reports `module: "binary"` and a
  `structural_condition_id` equal to `condition_id`); Gamma lists them under
  the same `conditionId`. Their token ids encode the condition id with the
  outcome index in the last byte. They are valid ids; do not treat them as
  malformed. `v1_ctf` markets carry ordinary hash ids.
- In 290 transactions with more than two rows (3000-row sample, 2026-12-17)
  every one had exactly one row whose size equaled the sum of the others.
- 2026-12-17 (review, 10,000 rows): 64-character condition ids were 106 rows
  (32 distinct ids). All had the prefix `0x03`, an empty `outcome`,
  `outcome_index` 999 and a title joined with " AND ". For such an id
  `/v2/tokens` (by `token_id` and by `condition`) and Gamma `/markets/keyset`
  return an empty list and `/v2/resolutions` answers `400`, so the scanner
  stores these markets but cannot enrich or resolve them. Every id in the
  sample was lowercase hex of 66 or 64 characters. The share of 66-character
  rows was 98.9, 99.1, 99.2 and 99.7 percent in four samples of 3,000 to
  10,000 rows, so a 99 percent threshold fails by chance; the live test now
  asserts the two forms and a majority of the 66-character form.
- 2026-12-17 (review, same sample, 1005 transactions with more than two rows):
  the taker's size equaled the sum of the other sizes exactly in every one.
  Fills of exactly 0.01 shares are served. A symmetric tolerance of 0.01
  shares per other row makes a second row qualify next to a 0.01-share fill
  (sizes 10.01, 0.01, 10.0: 3 of 1005 here; a 3000-row sample minutes earlier
  scored 284 of 286 under the symmetric bound, close to the test's 0.99).
  The pairing rule and its live test therefore use the one-sided bound
  `0 <= size - sum(others) <= tolerance`, which matched 1005 of 1005 and, in
  a later 3000-row sample, 304 of 304. All 2742 two-row transactions had the
  same size on both rows.
- Volume (single sample, Thursday 11:00 UTC): about 21.7 rows per second with
  `taker_only=false` (about 1.9 million rows per day), about 8.7 per second
  with `taker_only=true`. Median row value 4.80 USD. A 1000-row page is about
  790 KB raw and 94 KB gzip-compressed.
- 2026-12-17 (backfill of 2 days, 16:27 to 17:22 UTC): 6,496,063 rows with
  `taker_only=false` for the 48 hours before the start, 3,273,762 of them on
  the full UTC day 2026-12-16 (about 38 rows per second). The single sample
  above underestimates a full day; size disk and backfill time with about
  3.3 million rows per day.
- 2026-12-22 (what Gamma `volumeNum` counts): for 715 markets that started
  and closed inside the collected window (2026-12-15 18:00 UTC onward, volume
  above 1000), the sum of `size` over all rows with `taker_only=false`,
  divided by two, equals `volumeNum`: the ratio is 1.000 at the 10th, 50th
  and 90th percentile. Half of the summed `size * price` is only 0.51 of it at
  the median. So the reported volume is the number of shares matched (each
  share pays at most 1 USD), not the cash paid, and every fill appears in the
  both-sides feed with its size once on the taker row and once in total on
  the maker rows. The statistics pages use this definition.

## Other Data API v2 routes used

- `GET /v2/tokens?token_id=` (up to 50) or `?condition=` (up to 10): per token
  `condition_id` (66-character form), `outcome`, `outcome_index`, `resolved`,
  `final_price` (0 lost, 1 won, fractions for split payouts, `null` while
  unresolved), `closed`, `title`, `market_slug`, `event_id`, `event_slug`,
  `neg_risk`, `module`. Unknown ids are simply absent.
  Observed 2026-12-17: a resolved `binary` (polymarket-v2) token returned
  `"final_price": "0.0"`, a JSON string, although the vendored spec declares a
  number. Parse both forms. Rows also carry `structural_condition_id`,
  `opposite_token_id` and `clob_index` (not used).
- `GET /v2/resolutions?condition=` (up to 20): `status`, `resolved_at`
  (RFC 3339), `payouts`, `reporter`, `was_disputed`.
  Observed 2026-12-17 (recording plan 2 fixtures): `/v2/tokens` sent
  `final_price` as a JSON number (`1.0`, `0.0`) for `binary` tokens in the same
  hour in which it had sent the string `"0.0"`, so both forms occur. Neither
  `/v2/tokens` nor `/v2/resolutions` carries a `pagination` object; the body is
  only `{"data": [...]}`. A condition reported `status: "resolved"` without
  `resolved_at` (and without `payouts`) seconds after its market closed; a
  later request had both. A token can still have `final_price: null` while
  `/v2/resolutions` already reports its condition as resolved.
  Observed 2026-12-17 (review of the plan 2 readers; 500 markets Gamma lists
  as closed in the last two days and 250 conditions of the live feed):
  - Limits are enforced: 51 token ids and 21 conditions are a `400`
    (`accepts at most 50 distinct values`, `at most 20 distinct values`);
    50 and 20 return every row in one body. `token_id=abc` is a `400`
    (`invalid token id`); unknown numeric ids are absent.
  - `resolved_at` is missing on every resolved `v1_ctf` condition (33 of 33,
    also more than a day after the resolution). Such a row is shaped like a
    question-keyed one: no `resolved_at`, `payouts`, `reporter` or
    `market_type`, and `last_update_timestamp` is epoch seconds as a string
    (`"1797507987"`). Gamma `closedTime` was 4 to 50 seconds later than that
    value. Polymarket-v2 rows (`binary`, `neg_risk`) had `resolved_at` in 467
    of 467 rows of one pass and `last_update_timestamp` equal to it in 466
    (one was 105 minutes later). Four `binary` rows that had `resolved_at` and
    `payouts` two minutes after the resolution were served without both 15
    seconds later and with both again minutes after that, so the field can
    also disappear for a while. The reader therefore uses
    `last_update_timestamp` when a resolved row has no `resolved_at`.
  - Statuses seen on open conditions: `active`, `posed`, `proposed`.
  - `/v2/tokens` lags `/v2/resolutions`: 4 of the 100 newest closed markets
    were `resolved` with `resolved_at` there while both tokens still had
    `resolved: false` and `final_price: null` two minutes after the
    resolution. No token had `resolved: true` without a `final_price` (about
    1500 token rows). Split payouts are served as `0.5`.
  - `/v2/tokens` reports the on-chain `outcome_index` (0, 1) where the trade
    feed says 999 for the same token (6 of 457 tokens; the one inspected was
    a `neg_risk` market). `condition_id` and `outcome` agreed with the feed
    for all 457 tokens, `event_id` with Gamma for all 250 conditions.
- `GET /v2/user-stats?user=`: `join_date` (epoch seconds or `null`), `trades`
  (count of DISTINCT MARKETS, not fills), `biggest_win`, `all_time_pnl` object
  with `realized_pnl`, `volume_usdc`, `trade_count` and more; the spec allows
  `all_time_pnl` to be `null` for a known user. Unknown wallet: `data: null`.
- `GET /v2/activity?user=`: user-anchored feed. `type=DEPOSIT,WITHDRAWAL` rows
  are returned only with `exclude_deposits_withdrawals=false`. Deposit rows
  carry `timestamp`, `usdc_size`, `transaction_hash` but no sender address.
  Observed 2026-12-17 (review, deposits of 30 active wallets):
  - `usdc_size` is USD with up to 6 decimals (`2.49`, `300.0`,
    `250099.878744`), not base units, and equals `size` on deposit rows. Rows
    come newest first.
  - One transaction can have several DEPOSIT rows for the same wallet (5 of
    30 wallets, up to 8 rows per transaction), with different amounts or
    fully identical (`250099.878744` twice). Nothing on a row tells them
    apart. The reader sums the rows of a transaction.
  - A cursor request must repeat the filters: `cursor` alone is a `400`
    (`user` is required), `cursor` with `user` returns the wallet's TRADE and
    REDEEM rows, and without `exclude_deposits_withdrawals=false` the page is
    empty. `start` may be left out on the cursor request. Paging 32 deposits
    with `limit=10` gave the same rows as one request.
  - Without `start` the route returned the same rows for a wallet whose
    history is about 200 days long (the spec says the default window is
    three years).
- `GET /v2/status`: data freshness (`serving.lag_seconds`, about 5 seconds
  when probed). Not called in version 1; the scanner measures lag as the time
  since the newest row it received.

## Gamma API routes used

- `GET /markets/keyset?condition_ids=<id>&condition_ids=<id>...&closed=any&limit=100`
  returns `{"markets": [...], "next_cursor"?}`. At most 100 ids per filter,
  `limit` max 100. `closed=any` requires an identifier filter. Market fields
  used: `id`, `conditionId`, `question`, `slug`, `startDate`, `endDate`,
  `closed`, `closedTime`, `negRisk`, `volumeNum`, `liquidityNum`,
  `resolutionStatus` (`active`, `resolved`, ...), `events[0].id`,
  `events[0].slug`. Not every condition id seen in trades is listed in Gamma
  (4 of 5 in one probe).
  Observed 2026-12-17: market `id` and `events[].id` are JSON strings
  (`"7833505"`), `volumeNum` and `liquidityNum` are numbers or `null`;
  `startDate`/`endDate` use `2026-12-17T16:10:00Z`, `closedTime` uses
  `2026-12-17 12:00:38.270822+00`. Without `next_cursor` the key is absent.
  Observed 2026-12-17 (review):
  - A page that holds `limit` rows names a `next_cursor` even when nothing
    follows (50 ids with `limit=50`: 50 rows and a cursor, the next page is
    `{"markets": []}`). The cursor goes back as `after_cursor` together with
    the same filters; 60 ids with `limit=20` were served completely in three
    pages plus an empty one.
  - The URL is the practical limit for `condition_ids`: 100 ids of 66
    characters are 8168 bytes and work, 101 ids (8249 bytes) or 100 ids plus
    a cursor (218 characters) are a `414` HTML page from CloudFront, which
    never reaches Gamma. The reader sends 90 ids per request.
  - Each of 250 condition ids asked for had exactly one market, 500 listed
    closed markets had 500 distinct condition ids, and each of the 250
    markets had one event. The fraction of `startDate`, `endDate` and
    `closedTime` has 0, 3, 5 or 6 digits.
- `GET /events/keyset?id=<id>&closed=any&limit=100` returns
  `{"events": [...], "next_cursor"}`; each event has `tags` with `id`, `label`,
  `slug`. Gamma `category` fields were `null` in the probe; use tags.
  Observed 2026-12-17: event `id` and tag `id` are JSON strings (`"1312"`).
  The `id` filter takes up to 100 values (100 ids: 100 events; 120 ids: `422`
  `expected array length <= 100`); every event carried `tags`.
- `GET /public-profile?address=`: `createdAt`, `proxyWallet`, `name`,
  `pseudonym`, `verifiedBadge`. `404` when no profile exists.

## Rate limits (docs, Cloudflare, per IP)

| Route | Limit |
| - | - |
| all `/v2` Data API routes together | 800 requests / 10 s |
| `/v2/trades` | 300 requests / 10 s |
| `/v2/activity` | 200 requests / 10 s |
| Gamma `/markets` | 300 requests / 10 s |
| Gamma `/events` | 500 requests / 10 s |

The scanner needs a small fraction of these. Stay below 5 requests per second
per host anyway.

## Not used, and why

- WebSocket market channel: needs explicit token subscriptions; the bare trade
  feed lags the chain by about 5 seconds, which is enough.
- CLOB API: order books and authenticated account data only.
- On-chain indexing: the Data API already serves settled fills. Sender
  addresses of deposits would need it; that is out of scope for version 1.
