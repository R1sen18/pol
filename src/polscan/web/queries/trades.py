"""Trade explorer: trades filtered by wallet, market, side, cash and time, keyset paged.

`trades` grows by millions of rows per day, so every query here is bounded by an indexed
condition: the wallet (`(wallet_id, ts)`), the market's tokens (`(token_id, ts)`, one branch
per token), or, when neither is given, a time range of at most 24 hours on the primary key
`(ts, trade_key)`. There is no `OFFSET` and no `count(*)`.
"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Literal

from fastapi import HTTPException
from sqlalchemy import Connection, and_, select, tuple_, union_all

from polscan.schema import markets, tokens, trades, wallets
from polscan.web.paging import PAGE_SIZE, Page, encode_cursor
from polscan.web.queries.signals import TradeView

# Longest time range a query without a wallet or market filter may cover.
MAX_WINDOW = timedelta(hours=24)
_HEX = re.compile(r"^(?:[0-9a-f]{2})+$")
_SIDES = {"BUY": 1, "SELL": -1}


@dataclass
class TradeFilter:
    wallet: str | None = None
    market: str | None = None
    side: Literal["BUY", "SELL"] | None = None
    min_cash: Decimal | None = None
    ts_from: datetime | None = None
    ts_to: datetime | None = None


def time_window(f: TradeFilter, now: datetime) -> tuple[datetime | None, datetime | None]:
    """The time range `[from, to]` the query for `f` covers.

    With a wallet or market filter: `ts_from` and `ts_to` as given (either may be open).
    Without: at most 24 hours ending at `ts_to` (default `now`); a later `ts_from` narrows it.
    """
    if f.wallet or f.market:
        return f.ts_from, f.ts_to
    hi = f.ts_to if f.ts_to is not None else now
    try:
        lo = hi - MAX_WINDOW
    except OverflowError:
        lo = datetime.min.replace(tzinfo=UTC)
    if f.ts_from is not None and f.ts_from > lo:
        lo = f.ts_from
    return lo, hi


def _wallet_id(conn: Connection, address: str) -> int | None:
    stmt = select(wallets.c.id).where(wallets.c.address == address.strip().lower())
    return conn.execute(stmt).scalar_one_or_none()


def _market_token_ids(conn: Connection, condition_id: str) -> list[int] | None:
    """Row ids of the market's tokens; `None` if no market has this condition id."""
    market_id = conn.execute(
        select(markets.c.id).where(markets.c.condition_id == condition_id.strip().lower())
    ).scalar_one_or_none()
    if market_id is None:
        return None
    stmt = select(tokens.c.id).where(tokens.c.market_id == market_id).order_by(tokens.c.id)
    return list(conn.execute(stmt).scalars())


def unknown_filters(conn: Connection, f: TradeFilter) -> list[str]:
    """Which of `wallet` and `market` name nothing in the database (for the empty-state text)."""
    missing = []
    if f.wallet and _wallet_id(conn, f.wallet) is None:
        missing.append("wallet")
    if f.market and _market_token_ids(conn, f.market) is None:
        missing.append("market")
    return missing


def _bad_cursor() -> HTTPException:
    return HTTPException(status_code=400, detail="invalid cursor")


def _keyset(cursor: list):
    """The condition `(ts, trade_key) < cursor`; 400 unless the cursor is `[iso time, hex]`."""
    if len(cursor) != 2 or not all(isinstance(v, str) for v in cursor):
        raise _bad_cursor()
    raw_ts, raw_key = cursor
    try:
        ts = datetime.fromisoformat(raw_ts)
    except ValueError as exc:
        raise _bad_cursor() from exc
    if ts.tzinfo is None or not _HEX.match(raw_key):
        raise _bad_cursor()
    return tuple_(trades.c.ts, trades.c.trade_key) < tuple_(ts, bytes.fromhex(raw_key))


def _branch(conditions: list, limit: int):
    """The newest `limit` trades matching `conditions`, as a subquery."""
    return (
        select(trades)
        .where(and_(*conditions))
        .order_by(trades.c.ts.desc(), trades.c.trade_key.desc())
        .limit(limit)
        .subquery()
    )


def list_trades(
    conn: Connection,
    f: TradeFilter,
    cursor: list | None,
    now: datetime,
    limit: int = PAGE_SIZE,
) -> Page[TradeView]:
    """One page of trades matching `f`, newest first by `(ts, trade_key)`.

    An address or condition id that is not in the database gives an empty page.
    """
    empty = Page(rows=[], next_cursor=None)
    # First, so that a bad cursor is refused also when the wallet or market is unknown.
    conditions = [] if cursor is None else [_keyset(cursor)]
    if f.wallet:
        wallet_id = _wallet_id(conn, f.wallet)
        if wallet_id is None:
            return empty
        conditions.append(trades.c.wallet_id == wallet_id)
    token_ids = None
    if f.market:
        token_ids = _market_token_ids(conn, f.market)
        if not token_ids:
            return empty
    if f.side is not None:
        conditions.append(trades.c.side == _SIDES[f.side])
    if f.min_cash is not None:
        conditions.append(trades.c.cash_usd >= f.min_cash)
    lo, hi = time_window(f, now)
    if lo is not None:
        conditions.append(trades.c.ts >= lo)
    if hi is not None:
        conditions.append(trades.c.ts <= hi)

    n = limit + 1
    if token_ids is None:
        found = _branch(conditions, n)
    else:
        # One branch per token keeps each on the `(token_id, ts)` index in time order; an
        # `IN` list would have to sort every trade of the market first.
        branches = [_branch([*conditions, trades.c.token_id == t], n) for t in token_ids]
        found = branches[0] if len(branches) == 1 else union_all(*map(select, branches)).subquery()
    stmt = (
        select(
            found.c.ts,
            found.c.trade_key,
            found.c.tx_hash,
            wallets.c.address.label("wallet_address"),
            markets.c.condition_id.label("market_condition_id"),
            markets.c.title.label("market_title"),
            tokens.c.outcome,
            found.c.side,
            found.c.price,
            found.c.size,
            found.c.cash_usd,
        )
        .select_from(
            found.join(wallets, wallets.c.id == found.c.wallet_id)
            .join(tokens, tokens.c.id == found.c.token_id)
            .join(markets, markets.c.id == tokens.c.market_id)
        )
        .order_by(found.c.ts.desc(), found.c.trade_key.desc())
        .limit(n)
    )
    rows, keys = [], []
    for r in conn.execute(stmt):
        values = dict(r._mapping)
        keys.append(bytes(values.pop("trade_key")))
        values["tx_hash"] = "0x" + bytes(values["tx_hash"]).hex()
        values["side"] = "buy" if values["side"] == 1 else "sell"
        rows.append(TradeView(**values))
    next_cursor = None
    if len(rows) > limit:
        rows = rows[:limit]
        next_cursor = encode_cursor([rows[-1].ts.isoformat(), keys[limit - 1].hex()])
    return Page(rows=rows, next_cursor=next_cursor)
