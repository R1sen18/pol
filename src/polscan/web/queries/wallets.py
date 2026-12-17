"""Wallet page queries: profile, positions, daily cash, deposits, counterparties, signals.

Every query is bounded so that the page stays fast for a market maker with millions of trades:
positions come from `wallet_token_stats`, counterparties from `pair_daily` for a range of days,
and the daily cash series reads at most the newest `DAILY_CASH_MAX_TRADES` trades of the
window through the `(wallet_id, ts)` index.
"""

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

from sqlalchemy import Connection, Date, cast, func, or_, select, union_all

from polscan.enrich.wallets import request_wallet_stats
from polscan.schema import (
    markets,
    pair_daily,
    signals,
    tokens,
    trades,
    wallet_token_stats,
    wallets,
)
from polscan.schema import wallet_deposits as deposits_table
from polscan.web.queries.signals import SIGNAL_COLUMNS, SIGNAL_FROM, SignalRow, signal_row

ADDRESS = re.compile(r"0x[0-9a-fA-F]{40}")
DAILY_CASH_MAX_TRADES = 100_000
PRICE_STEP = Decimal("0.0001")


@dataclass
class WalletProfile:
    id: int
    address: str
    name: str | None
    pseudonym: str | None
    first_trade_ts: datetime | None
    last_trade_ts: datetime | None
    join_date: datetime | None
    distinct_markets: int | None
    realized_pnl: Decimal | None
    volume_usdc: Decimal | None
    stats: object
    stats_fetched_at: datetime | None
    stats_requested_at: datetime | None

    @property
    def stats_pending(self) -> bool:
        """True while a stats request waits for the enrich loop."""
        if self.stats_requested_at is None:
            return False
        return self.stats_fetched_at is None or self.stats_requested_at > self.stats_fetched_at


@dataclass
class PositionView:
    market_condition_id: str
    market_title: str | None
    outcome: str | None
    buy_shares: Decimal
    buy_cash: Decimal
    sell_shares: Decimal
    sell_cash: Decimal
    net_shares: Decimal
    avg_buy_price: Decimal | None
    final_price: Decimal | None
    first_ts: datetime | None
    last_ts: datetime | None


@dataclass
class DepositView:
    tx_hash: str
    ts: datetime
    usdc: Decimal


@dataclass
class CounterpartyView:
    address: str
    name: str | None
    n_fills: int
    cash_usd: Decimal


def normalize_address(address: str) -> str | None:
    """The lowercased address, or `None` unless it is `0x` and 40 hex digits."""
    if ADDRESS.fullmatch(address) is None:
        return None
    return address.lower()


def get_wallet(conn: Connection, address: str) -> WalletProfile | None:
    """The wallet with this address (any case); `None` if it is malformed or unknown."""
    normalized = normalize_address(address)
    if normalized is None:
        return None
    r = conn.execute(select(wallets).where(wallets.c.address == normalized)).first()
    return None if r is None else WalletProfile(**r._mapping)


def request_stats(conn: Connection, wallet_id: int, now: datetime) -> None:
    """Ask the enrich loop to fetch the wallet's stats and deposits.

    The loop serves the oldest request first; a wallet that is already waiting keeps its
    request time and so its place in the queue.
    """
    request_wallet_stats(conn, [wallet_id], now)


def wallet_positions(conn: Connection, wallet_id: int, limit: int = 100) -> list[PositionView]:
    """The wallet's positions per token, largest buy cash first."""
    s = wallet_token_stats
    stmt = (
        select(
            markets.c.condition_id.label("market_condition_id"),
            markets.c.title.label("market_title"),
            tokens.c.outcome,
            s.c.buy_shares,
            s.c.buy_cash,
            s.c.sell_shares,
            s.c.sell_cash,
            tokens.c.final_price,
            s.c.first_ts,
            s.c.last_ts,
        )
        .select_from(
            s.join(tokens, tokens.c.id == s.c.token_id).join(
                markets, markets.c.id == tokens.c.market_id
            )
        )
        .where(s.c.wallet_id == wallet_id)
        .order_by(s.c.buy_cash.desc(), s.c.token_id)
        .limit(limit)
    )
    out = []
    for r in conn.execute(stmt):
        values = dict(r._mapping)
        values["net_shares"] = values["buy_shares"] - values["sell_shares"]
        values["avg_buy_price"] = (
            (values["buy_cash"] / values["buy_shares"]).quantize(PRICE_STEP)
            if values["buy_shares"]
            else None
        )
        out.append(PositionView(**values))
    return out


def _day_start(d: date) -> datetime:
    return datetime.combine(d, time(0), tzinfo=UTC)


def wallet_daily_cash(
    conn: Connection,
    wallet_id: int,
    days: int = 90,
    *,
    now: datetime,
    max_trades: int = DAILY_CASH_MAX_TRADES,
) -> list[tuple[date, Decimal, Decimal]]:
    """Buy and sell cash per UTC day over the last `days` days up to `now`, oldest day first.

    Reads at most the newest `max_trades` trades of the window. When the window holds more, the
    oldest day of that sample is incomplete and left out, so the series is shorter than `days`;
    a sample that lies within one day keeps that day.
    """
    start = _day_start(now.date() - timedelta(days=days - 1))
    recent = (
        select(trades.c.ts, trades.c.side, trades.c.cash_usd)
        .where(trades.c.wallet_id == wallet_id, trades.c.ts >= start, trades.c.ts <= now)
        .order_by(trades.c.ts.desc())
        .limit(max_trades + 1)
        .subquery()
    )
    day = cast(func.timezone("UTC", recent.c.ts), Date).label("day")
    zero = Decimal("0")
    stmt = (
        select(
            day,
            func.coalesce(func.sum(recent.c.cash_usd).filter(recent.c.side == 1), zero),
            func.coalesce(func.sum(recent.c.cash_usd).filter(recent.c.side == -1), zero),
            func.count(),
        )
        .group_by(day)
        .order_by(day)
    )
    rows = list(conn.execute(stmt))
    if sum(r[3] for r in rows) > max_trades and len(rows) > 1:
        rows = rows[1:]
    return [(r[0], r[1], r[2]) for r in rows]


def wallet_deposits(conn: Connection, wallet_id: int, limit: int = 50) -> list[DepositView]:
    """The wallet's deposits, newest first."""
    d = deposits_table
    stmt = (
        select(d.c.tx_hash, d.c.ts, d.c.usdc)
        .where(d.c.wallet_id == wallet_id)
        .order_by(d.c.ts.desc(), d.c.tx_hash.desc())
        .limit(limit)
    )
    return [
        DepositView(tx_hash="0x" + bytes(r.tx_hash).hex(), ts=r.ts, usdc=r.usdc)
        for r in conn.execute(stmt)
    ]


def wallet_counterparties(
    conn: Connection, wallet_id: int, days: int = 30, *, now: datetime, limit: int = 20
) -> list[CounterpartyView]:
    """Other wallets this wallet traded with over the last `days` UTC days, most cash first.

    From `pair_daily`; self trades are left out. The days are listed one by one so that each
    partition is read through its `(day, wallet_lo)` and `(day, wallet_hi)` indexes.
    """
    p = pair_daily
    day_list = [now.date() - timedelta(days=n) for n in range(days)]
    as_lo = select(p.c.wallet_hi.label("other"), p.c.n_fills, p.c.cash_usd).where(
        p.c.day.in_(day_list), p.c.wallet_lo == wallet_id, p.c.wallet_hi != wallet_id
    )
    as_hi = select(p.c.wallet_lo.label("other"), p.c.n_fills, p.c.cash_usd).where(
        p.c.day.in_(day_list), p.c.wallet_hi == wallet_id, p.c.wallet_lo != wallet_id
    )
    both = union_all(as_lo, as_hi).subquery()
    totals = (
        select(
            both.c.other,
            func.sum(both.c.n_fills).label("n_fills"),
            func.sum(both.c.cash_usd).label("cash_usd"),
        )
        .group_by(both.c.other)
        .order_by(func.sum(both.c.cash_usd).desc(), both.c.other)
        .limit(limit)
        .subquery()
    )
    stmt = (
        select(wallets.c.address, wallets.c.name, totals.c.n_fills, totals.c.cash_usd)
        .select_from(totals.join(wallets, wallets.c.id == totals.c.other))
        .order_by(totals.c.cash_usd.desc(), totals.c.other)
    )
    return [
        CounterpartyView(
            address=r.address, name=r.name, n_fills=int(r.n_fills), cash_usd=r.cash_usd
        )
        for r in conn.execute(stmt)
    ]


def wallet_signals(conn: Connection, wallet_id: int, limit: int = 50) -> list[SignalRow]:
    """Signals of the wallet, also those where it is the related wallet, highest score first."""
    stmt = (
        select(*SIGNAL_COLUMNS)
        .select_from(SIGNAL_FROM)
        .where(or_(signals.c.wallet_id == wallet_id, signals.c.related_wallet_id == wallet_id))
        .order_by(signals.c.score.desc(), signals.c.id.desc())
        .limit(limit)
    )
    return [signal_row(r) for r in conn.execute(stmt)]
