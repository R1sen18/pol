"""Market queries: metadata with tokens and tags, hourly prices, largest positions, signals."""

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
from polscan.web.queries.signals import _COLUMNS, _FROM, SignalRow, _row

# `0x` + 64 hex digits; combo markets carry `0x` + 62.
CONDITION_ID = re.compile(r"0[xX][0-9a-fA-F]{62,64}")
PRICE_STEP = Decimal("0.000001")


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
    conn: Connection, market_id: int, days: int = 30, *, now: datetime
) -> dict[str, list[tuple[datetime, Decimal]]]:
    """Per outcome: (UTC hour, `sum(cash_usd) / sum(size)`) for the trades in `(now - days, now]`.

    Outcomes come in token order; tokens without trades in the window are left out. A token
    without an outcome is named `Token <n>` as on the market page.
    """
    labels = {t.id: t.label for t in _tokens(conn, market_id)}
    if not labels:
        return {}
    hour = func.date_trunc("hour", trades.c.ts, literal("UTC")).label("hour")
    stmt = (
        select(
            trades.c.token_id,
            hour,
            (func.sum(trades.c.cash_usd) / func.nullif(func.sum(trades.c.size), 0)).label("price"),
        )
        .where(
            trades.c.token_id.in_(sorted(labels)),
            trades.c.ts > now - timedelta(days=days),
            trades.c.ts <= now,
        )
        .group_by(trades.c.token_id, hour)
        .order_by(trades.c.token_id, hour)
    )
    by_token: dict[int, list[tuple[datetime, Decimal]]] = {}
    for token_id, ts, price in conn.execute(stmt):
        if price is not None:
            by_token.setdefault(token_id, []).append((ts, price))
    return {labels[t]: by_token[t] for t in labels if t in by_token}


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
        select(*_COLUMNS)
        .select_from(_FROM)
        .where(signals.c.market_id == market_id)
        .order_by(signals.c.score.desc(), signals.c.id.desc())
        .limit(limit)
    )
    return [_row(r) for r in conn.execute(stmt)]
