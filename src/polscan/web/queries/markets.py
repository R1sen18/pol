"""Market queries: metadata with tokens and tags, hourly prices, largest positions, signals.

The hourly prices are the only query on `trades`: per token it reads a bounded time range
through the `(token_id, ts)` index and at most `HOURLY_PRICE_MAX_TRADES` rows.
"""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import Connection, Text, cast, func, literal, select

from polscan.schema import (
    market_tags,
    markets,
    signals,
    tags,
    tokens,
    trades,
    wallet_token_stats,
    wallets,
)
from polscan.web.queries.signals import SIGNAL_COLUMNS, SIGNAL_FROM, SignalRow, signal_row

# `0x` + 64 hex digits; combo markets carry `0x` + 62.
CONDITION_ID = re.compile(r"0[xX][0-9a-fA-F]{62,64}")
# Average buy prices have four decimals, as on the wallet page and in the chart.
PRICE_STEP = Decimal("0.0001")
# Trades per token that the hourly price series reads at most.
HOURLY_PRICE_MAX_TRADES = 100_000


@dataclass
class TokenView:
    id: int
    token_id: str
    outcome: str | None
    outcome_index: int | None
    resolved: bool
    final_price: Decimal | None
    position: int  # 1-based place in `MarketView.tokens`

    @property
    def label(self) -> str:
        """The outcome, or a stand-in while enrichment has not named it."""
        return self.outcome or f"Token {self.position}"


@dataclass
class MarketView:
    id: int
    condition_id: str
    title: str | None
    slug: str | None
    event_slug: str | None
    gamma_market_id: int | None
    event_id: int | None
    start_date: datetime | None
    end_date: datetime | None
    closed: bool
    closed_time: datetime | None
    neg_risk: bool | None
    volume_usd: Decimal | None
    liquidity_usd: Decimal | None
    resolution_status: str | None
    resolved_at: datetime | None
    last_trade_ts: datetime | None
    meta_fetched_at: datetime | None
    resolution_checked_at: datetime | None
    tags: list[str]
    tokens: list[TokenView]


@dataclass
class PositionView:
    """One wallet's position in one token of the market (from `wallet_token_stats`)."""

    wallet_address: str
    wallet_name: str | None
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


def _tokens(conn: Connection, market_id: int) -> list[TokenView]:
    stmt = (
        select(
            tokens.c.id,
            tokens.c.token_id,
            tokens.c.outcome,
            tokens.c.outcome_index,
            tokens.c.resolved,
            tokens.c.final_price,
        )
        .where(tokens.c.market_id == market_id)
        .order_by(tokens.c.outcome_index.asc().nulls_last(), tokens.c.id)
    )
    views = []
    for position, r in enumerate(conn.execute(stmt), start=1):
        values = dict(r._mapping)
        values["token_id"] = str(values["token_id"])
        views.append(TokenView(**values, position=position))
    return views


def get_market(conn: Connection, condition_id: str) -> MarketView | None:
    """The market with this condition id (any letter case) with its tags and tokens.

    `None` unless the text is `0x` (any case) and 62 to 64 hex digits, or when there is no such
    market.
    """
    if not CONDITION_ID.fullmatch(condition_id):
        return None
    r = conn.execute(select(markets).where(markets.c.condition_id == condition_id.lower())).first()
    if r is None:
        return None
    label = func.coalesce(tags.c.label, tags.c.slug, cast(tags.c.id, Text))
    labels = conn.execute(
        select(label)
        .select_from(market_tags.join(tags, tags.c.id == market_tags.c.tag_id))
        .where(market_tags.c.market_id == r.id)
        .order_by(label)
    ).scalars()
    return MarketView(**r._mapping, tags=list(labels), tokens=_tokens(conn, r.id))


def market_hourly_prices(
    conn: Connection,
    market_id: int,
    days: int = 30,
    *,
    now: datetime,
    max_trades: int = HOURLY_PRICE_MAX_TRADES,
) -> dict[str, list[tuple[datetime, Decimal]]]:
    """Per outcome: (UTC hour, `sum(cash_usd) / sum(size)`) for the trades in `(now - days, now]`.

    Outcomes come in token order; tokens without trades in the window are left out. A token
    without an outcome is named `Token <n>` as on the market page.

    Reads at most the newest `max_trades` trades of each token through `(token_id, ts)`. When
    a token has more in the window, the oldest hour of its sample is incomplete and left out,
    so its series starts later; a sample that lies within one hour keeps that hour.
    """
    out = {}
    # One statement per token: with the token id as a value the planner knows how many trades
    # the token has and stops the index scan at the limit. For a join over the market's tokens
    # it assumes an average token and reads and sorts every trade of the window (measured).
    for token in _tokens(conn, market_id):
        recent = (
            select(trades.c.ts, trades.c.cash_usd, trades.c.size)
            .where(
                trades.c.token_id == token.id,
                trades.c.ts > now - timedelta(days=days),
                trades.c.ts <= now,
            )
            .order_by(trades.c.ts.desc())
            .limit(max_trades + 1)
            .subquery()
        )
        hour = func.date_trunc("hour", recent.c.ts, literal("UTC")).label("hour")
        stmt = (
            select(
                hour,
                func.sum(recent.c.cash_usd) / func.nullif(func.sum(recent.c.size), 0),
                func.count(),
            )
            .group_by(hour)
            .order_by(hour)
        )
        rows = list(conn.execute(stmt))
        if sum(r[2] for r in rows) > max_trades and len(rows) > 1:
            rows = rows[1:]
        series = [(r[0], r[1]) for r in rows if r[1] is not None]
        if series:
            out[token.label] = series
    return out


def market_top_positions(conn: Connection, market_id: int, limit: int = 50) -> list[PositionView]:
    """The largest positions in the market's tokens by `buy_cash`, with wallet address and name."""
    stmt = (
        select(
            wallets.c.address.label("wallet_address"),
            wallets.c.name.label("wallet_name"),
            tokens.c.outcome,
            wallet_token_stats.c.buy_shares,
            wallet_token_stats.c.buy_cash,
            wallet_token_stats.c.sell_shares,
            wallet_token_stats.c.sell_cash,
            tokens.c.final_price,
            wallet_token_stats.c.first_ts,
            wallet_token_stats.c.last_ts,
        )
        .select_from(
            wallet_token_stats.join(tokens, tokens.c.id == wallet_token_stats.c.token_id).join(
                wallets, wallets.c.id == wallet_token_stats.c.wallet_id
            )
        )
        .where(tokens.c.market_id == market_id)
        .order_by(
            wallet_token_stats.c.buy_cash.desc(),
            wallet_token_stats.c.wallet_id,
            wallet_token_stats.c.token_id,
        )
        .limit(limit)
    )
    views = []
    for r in conn.execute(stmt):
        values = dict(r._mapping)
        buy_shares = values["buy_shares"]
        values["net_shares"] = buy_shares - values["sell_shares"]
        values["avg_buy_price"] = (
            (values["buy_cash"] / buy_shares).quantize(PRICE_STEP) if buy_shares > 0 else None
        )
        views.append(PositionView(**values))
    return views


def market_signals(conn: Connection, market_id: int, limit: int = 50) -> list[SignalRow]:
    """The signals of this market, highest score first."""
    stmt = (
        select(*SIGNAL_COLUMNS)
        .select_from(SIGNAL_FROM)
        .where(signals.c.market_id == market_id)
        .order_by(signals.c.score.desc(), signals.c.id.desc())
        .limit(limit)
    )
    return [signal_row(r) for r in conn.execute(stmt)]
