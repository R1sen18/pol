"""Store one batch of complete transactions (spec 7.1, steps 1 to 5).

Every table gets one set-based statement per batch. Concurrent callers (the live
loop and a backfill run in separate processes) take row locks in one global
order: wallets, markets, tokens, partitions, trades, wallet_token_stats,
market_daily, pair_daily, and inside each table in key order (the `ORDER BY`
of each `INSERT ... SELECT`). Two transactions that each call `store_batch`
once therefore wait for each other but cannot deadlock.
"""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, fields
from datetime import UTC, date, datetime

from sqlalchemy import Connection, text
from sqlalchemy.exc import DBAPIError

from polscan.ingest.keys import KeyedTrade, key_trades
from polscan.ingest.pairing import pair_transaction
from polscan.partitions import PARTITIONED_TABLES, ensure_month_partition, partition_name
from polscan.polymarket.types import TradeRow

# duplicate_table, unique_violation: another transaction created the partition first.
_PARTITION_RACE_SQLSTATES = {"42P07", "23505"}


@dataclass
class BatchStats:
    rows: int = 0
    inserted: int = 0
    paired_tx: int = 0
    unpaired_tx: int = 0
    mixed_tx: int = 0

    def __add__(self, other: "BatchStats") -> "BatchStats":
        return BatchStats(
            **{f.name: getattr(self, f.name) + getattr(other, f.name) for f in fields(self)}
        )


def _utc(seconds: int) -> datetime:
    return datetime.fromtimestamp(seconds, UTC)


def _text_or_none(value: str) -> str | None:
    return value or None


def _latest_non_empty(rows: Iterable[TradeRow], attr: str) -> str | None:
    """Value of `attr` in the newest row where it is not empty (rows are in time order)."""
    value = None
    for row in rows:
        value = getattr(row, attr) or value
    return value


def _group(rows: Sequence[TradeRow], attr: str) -> dict[str, list[TradeRow]]:
    groups: dict[str, list[TradeRow]] = defaultdict(list)
    for row in sorted(rows, key=lambda r: r.timestamp):
        groups[getattr(row, attr)].append(row)
    return groups


# Names and market texts: a batch whose newest row is older than the stored `last_trade_ts`
# only fills a stored NULL; any other batch overwrites with its non-empty values. Walks commit
# the newest page first, and a backfill runs behind the live loop, so the newest value stays.
_UPSERT_WALLETS = text(
    """
    INSERT INTO wallets AS w (address, name, pseudonym, first_trade_ts, last_trade_ts)
    SELECT * FROM unnest(
        CAST(:address AS text[]), CAST(:name AS text[]), CAST(:pseudonym AS text[]),
        CAST(:first_ts AS timestamptz[]), CAST(:last_ts AS timestamptz[])
    ) AS u(address, name, pseudonym, first_trade_ts, last_trade_ts)
    ORDER BY address
    ON CONFLICT ON CONSTRAINT uq_wallets_address DO UPDATE SET
        name = CASE WHEN EXCLUDED.last_trade_ts < w.last_trade_ts
            THEN coalesce(w.name, EXCLUDED.name) ELSE coalesce(EXCLUDED.name, w.name) END,
        pseudonym = CASE WHEN EXCLUDED.last_trade_ts < w.last_trade_ts
            THEN coalesce(w.pseudonym, EXCLUDED.pseudonym)
            ELSE coalesce(EXCLUDED.pseudonym, w.pseudonym) END,
        first_trade_ts = least(w.first_trade_ts, EXCLUDED.first_trade_ts),
        last_trade_ts = greatest(w.last_trade_ts, EXCLUDED.last_trade_ts)
    RETURNING address, id
    """
)


def _upsert_wallets(conn: Connection, rows: Sequence[TradeRow]) -> dict[str, int]:
    groups = _group(rows, "proxy_wallet")
    params: dict[str, list] = {
        k: [] for k in ("address", "name", "pseudonym", "first_ts", "last_ts")
    }
    for address, group in groups.items():
        params["address"].append(address)
        params["name"].append(_latest_non_empty(group, "name"))
        params["pseudonym"].append(_latest_non_empty(group, "pseudonym"))
        params["first_ts"].append(_utc(group[0].timestamp))
        params["last_ts"].append(_utc(group[-1].timestamp))
    return dict(conn.execute(_UPSERT_WALLETS, params).all())


_UPSERT_MARKETS = text(
    """
    INSERT INTO markets AS m (condition_id, title, slug, event_slug, last_trade_ts)
    SELECT * FROM unnest(
        CAST(:condition_id AS text[]), CAST(:title AS text[]), CAST(:slug AS text[]),
        CAST(:event_slug AS text[]), CAST(:last_ts AS timestamptz[])
    ) AS u(condition_id, title, slug, event_slug, last_trade_ts)
    ORDER BY condition_id
    ON CONFLICT ON CONSTRAINT uq_markets_condition_id DO UPDATE SET
        title = CASE WHEN EXCLUDED.last_trade_ts < m.last_trade_ts
            THEN coalesce(m.title, EXCLUDED.title) ELSE coalesce(EXCLUDED.title, m.title) END,
        slug = CASE WHEN EXCLUDED.last_trade_ts < m.last_trade_ts
            THEN coalesce(m.slug, EXCLUDED.slug) ELSE coalesce(EXCLUDED.slug, m.slug) END,
        event_slug = CASE WHEN EXCLUDED.last_trade_ts < m.last_trade_ts
            THEN coalesce(m.event_slug, EXCLUDED.event_slug)
            ELSE coalesce(EXCLUDED.event_slug, m.event_slug) END,
        last_trade_ts = greatest(m.last_trade_ts, EXCLUDED.last_trade_ts)
    RETURNING condition_id, id
    """
)


def _upsert_markets(conn: Connection, rows: Sequence[TradeRow]) -> dict[str, int]:
    groups = _group(rows, "condition_id")
    keys = ("condition_id", "title", "slug", "event_slug", "last_ts")
    params: dict[str, list] = {k: [] for k in keys}
    for condition_id, group in groups.items():
        params["condition_id"].append(condition_id)
        for attr in ("title", "slug", "event_slug"):
            params[attr].append(_latest_non_empty(group, attr))
        params["last_ts"].append(_utc(group[-1].timestamp))
    return dict(conn.execute(_UPSERT_MARKETS, params).all())


_UPSERT_TOKENS = text(
    """
    INSERT INTO tokens AS t (token_id, market_id, outcome, outcome_index)
    SELECT * FROM unnest(
        CAST(CAST(:token_id AS text[]) AS numeric[]), CAST(:market_id AS bigint[]),
        CAST(:outcome AS text[]), CAST(:outcome_index AS integer[])
    ) AS u(token_id, market_id, outcome, outcome_index)
    ORDER BY token_id
    ON CONFLICT ON CONSTRAINT uq_tokens_token_id DO UPDATE SET
        outcome = coalesce(EXCLUDED.outcome, t.outcome),
        outcome_index = EXCLUDED.outcome_index
    RETURNING CAST(token_id AS text), id
    """
)


def _token_text(token_id: str) -> str:
    """The token id as PostgreSQL prints the NUMERIC value."""
    return str(int(token_id))


def _upsert_tokens(
    conn: Connection, rows: Sequence[TradeRow], market_ids: dict[str, int]
) -> dict[str, int]:
    groups: dict[str, list[TradeRow]] = defaultdict(list)
    for row in sorted(rows, key=lambda r: r.timestamp):
        groups[_token_text(row.token_id)].append(row)
    params: dict[str, list] = {k: [] for k in ("token_id", "market_id", "outcome", "outcome_index")}
    for token_id, group in groups.items():
        params["token_id"].append(token_id)
        params["market_id"].append(market_ids[group[-1].condition_id])
        params["outcome"].append(_latest_non_empty(group, "outcome"))
        params["outcome_index"].append(group[-1].outcome_index)
    return dict(conn.execute(_UPSERT_TOKENS, params).all())


def _ensure_partitions(conn: Connection, months: list[date]) -> None:
    """Create missing month partitions of `trades` and `pair_daily`.

    A missing partition is created inside a savepoint: when another process creates the
    same partition at the same moment, our statement waits for its lock and then fails
    with "already exists"; rolling back to the savepoint keeps our transaction usable.
    """
    wanted = [(table, month) for table in PARTITIONED_TABLES for month in months]
    names = [partition_name(table, month) for table, month in wanted]
    missing = set(
        conn.execute(
            text("SELECT n FROM unnest(CAST(:names AS text[])) AS n WHERE to_regclass(n) IS NULL"),
            {"names": names},
        )
        .scalars()
        .all()
    )
    for (table, month), name in zip(wanted, names, strict=True):
        if name not in missing:
            continue
        try:
            with conn.begin_nested():
                ensure_month_partition(conn, table, month)
        except DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) not in _PARTITION_RACE_SQLSTATES:
                raise


_INSERT_TRADES = text(
    """
    INSERT INTO trades (ts, trade_key, tx_hash, wallet_id, token_id, side, price, size, cash_usd)
    SELECT ts, trade_key, tx_hash, wallet_id, token_id, side, price, size, size * price
    FROM unnest(
        CAST(:ts AS timestamptz[]), CAST(:trade_key AS bytea[]), CAST(:tx_hash AS bytea[]),
        CAST(:wallet_id AS bigint[]), CAST(:token_id AS bigint[]), CAST(:side AS smallint[]),
        CAST(:price AS numeric[]), CAST(:size AS numeric[])
    ) AS u(ts, trade_key, tx_hash, wallet_id, token_id, side, price, size)
    ORDER BY ts, trade_key
    ON CONFLICT DO NOTHING
    RETURNING trade_key
    """
)

_SIDE = {"BUY": 1, "SELL": -1}


def _trade_params(
    keyed: Sequence[KeyedTrade], wallet_ids: dict[str, int], token_ids: dict[str, int]
) -> dict[str, list]:
    return {
        "ts": [_utc(k.row.timestamp) for k in keyed],
        "trade_key": [k.trade_key for k in keyed],
        "tx_hash": [bytes.fromhex(k.row.transaction_hash.removeprefix("0x")) for k in keyed],
        "wallet_id": [wallet_ids[k.row.proxy_wallet] for k in keyed],
        "token_id": [token_ids[_token_text(k.row.token_id)] for k in keyed],
        "side": [_SIDE[k.row.side] for k in keyed],
        "price": [k.row.price for k in keyed],
        "size": [k.row.size for k in keyed],
    }


_ADD_WALLET_TOKEN_STATS = text(
    """
    INSERT INTO wallet_token_stats AS s (
        wallet_id, token_id, buy_shares, buy_cash, sell_shares, sell_cash, n_fills,
        first_ts, last_ts, updated_at
    )
    SELECT wallet_id, token_id,
        coalesce(sum(size) FILTER (WHERE side = 1), 0),
        coalesce(sum(size * price) FILTER (WHERE side = 1), 0),
        coalesce(sum(size) FILTER (WHERE side = -1), 0),
        coalesce(sum(size * price) FILTER (WHERE side = -1), 0),
        count(*), min(ts), max(ts), now()
    FROM unnest(
        CAST(:wallet_id AS bigint[]), CAST(:token_id AS bigint[]), CAST(:side AS smallint[]),
        CAST(:price AS numeric[]), CAST(:size AS numeric[]), CAST(:ts AS timestamptz[])
    ) AS u(wallet_id, token_id, side, price, size, ts)
    GROUP BY wallet_id, token_id
    ORDER BY wallet_id, token_id
    ON CONFLICT (wallet_id, token_id) DO UPDATE SET
        buy_shares = s.buy_shares + EXCLUDED.buy_shares,
        buy_cash = s.buy_cash + EXCLUDED.buy_cash,
        sell_shares = s.sell_shares + EXCLUDED.sell_shares,
        sell_cash = s.sell_cash + EXCLUDED.sell_cash,
        n_fills = s.n_fills + EXCLUDED.n_fills,
        first_ts = least(s.first_ts, EXCLUDED.first_ts),
        last_ts = greatest(s.last_ts, EXCLUDED.last_ts),
        updated_at = now()
    """
)

_ADD_MARKET_DAILY = text(
    """
    INSERT INTO market_daily AS d (day, market_id, n_rows, shares)
    SELECT day, market_id, count(*), sum(size)
    FROM unnest(
        CAST(:day AS date[]), CAST(:market_id AS bigint[]), CAST(:size AS numeric[])
    ) AS u(day, market_id, size)
    GROUP BY 1, 2
    ORDER BY 1, 2
    ON CONFLICT (day, market_id) DO UPDATE SET
        n_rows = d.n_rows + EXCLUDED.n_rows,
        shares = d.shares + EXCLUDED.shares
    """
)

_ADD_PAIR_DAILY = text(
    """
    INSERT INTO pair_daily AS p (day, wallet_lo, wallet_hi, market_id, n_fills, shares, cash_usd)
    SELECT day, least(wallet_a, wallet_b), greatest(wallet_a, wallet_b), market_id,
        count(*), sum(shares), sum(cash)
    FROM unnest(
        CAST(:day AS date[]), CAST(:wallet_a AS bigint[]), CAST(:wallet_b AS bigint[]),
        CAST(:market_id AS bigint[]), CAST(:shares AS numeric[]), CAST(:cash AS numeric[])
    ) AS u(day, wallet_a, wallet_b, market_id, shares, cash)
    GROUP BY 1, 2, 3, 4
    ORDER BY 1, 2, 3, 4
    ON CONFLICT (day, wallet_lo, wallet_hi, market_id) DO UPDATE SET
        n_fills = p.n_fills + EXCLUDED.n_fills,
        shares = p.shares + EXCLUDED.shares,
        cash_usd = p.cash_usd + EXCLUDED.cash_usd
    """
)


def store_batch(conn: Connection, rows: Sequence[TradeRow]) -> BatchStats:
    """Store `rows` (complete transactions only) inside the caller's transaction."""
    stats = BatchStats(rows=len(rows))
    if not rows:
        return stats
    keyed = key_trades(rows)

    # Step 1: dimensions.
    wallet_ids = _upsert_wallets(conn, rows)
    market_ids = _upsert_markets(conn, rows)
    token_ids = _upsert_tokens(conn, rows, market_ids)

    # Step 2: partitions (the month of a pair_daily day is the month of the trade).
    _ensure_partitions(conn, sorted({_utc(r.timestamp).date().replace(day=1) for r in rows}))

    # Step 3: trades.
    inserted_keys = set(
        conn.execute(_INSERT_TRADES, _trade_params(keyed, wallet_ids, token_ids)).scalars().all()
    )
    inserted = [k for k in keyed if k.trade_key in inserted_keys]
    stats.inserted = len(inserted)
    if not inserted:
        return stats

    # Step 4: wallet_token_stats and market_daily for the inserted rows only.
    params = _trade_params(inserted, wallet_ids, token_ids)
    del params["trade_key"], params["tx_hash"]
    conn.execute(_ADD_WALLET_TOKEN_STATS, params)
    conn.execute(
        _ADD_MARKET_DAILY,
        {
            "day": [_utc(k.row.timestamp).date() for k in inserted],
            "market_id": [market_ids[k.row.condition_id] for k in inserted],
            "size": [k.row.size for k in inserted],
        },
    )

    # Step 5: pairs of transactions whose rows were all inserted now.
    by_tx: dict[str, list[KeyedTrade]] = defaultdict(list)
    for k in keyed:
        by_tx[k.row.transaction_hash].append(k)
    pair_params: dict[str, list] = {
        k: [] for k in ("day", "wallet_a", "wallet_b", "market_id", "shares", "cash")
    }
    for tx_rows in by_tx.values():
        n_new = sum(1 for k in tx_rows if k.trade_key in inserted_keys)
        if n_new == 0:
            continue
        if n_new < len(tx_rows):
            stats.mixed_tx += 1
            continue
        pairs = pair_transaction([k.row for k in tx_rows])
        if pairs is None:
            stats.unpaired_tx += 1
            continue
        stats.paired_tx += 1
        day = _utc(tx_rows[0].row.timestamp).date()
        for pair in pairs:
            pair_params["day"].append(day)
            pair_params["wallet_a"].append(wallet_ids[pair.wallet_lo])
            pair_params["wallet_b"].append(wallet_ids[pair.wallet_hi])
            pair_params["market_id"].append(market_ids[pair.condition_id])
            pair_params["shares"].append(pair.shares)
            pair_params["cash"].append(pair.cash)
    if pair_params["day"]:
        conn.execute(_ADD_PAIR_DAILY, pair_params)
    return stats
