"""Typed rows parsed from Polymarket API answers."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any


@dataclass(frozen=True, slots=True)
class TradeRow:
    """One fill of the Data API v2 trade feed (`/v2/trades`)."""

    proxy_wallet: str
    side: str
    token_id: str
    condition_id: str
    size: Decimal
    price: Decimal
    timestamp: int
    transaction_hash: str
    title: str
    slug: str
    event_slug: str
    outcome: str
    outcome_index: int
    name: str
    pseudonym: str


@dataclass(frozen=True)
class TradePage:
    """One cursor page of the trade feed and the cursor that requested it."""

    rows: list[TradeRow]
    next_cursor: str | None
    request_cursor: str | None


@dataclass(frozen=True, slots=True)
class TokenInfo:
    """One outcome token from `/v2/tokens`. `final_price` is None while unresolved."""

    token_id: str
    condition_id: str
    outcome: str | None
    outcome_index: int
    resolved: bool
    final_price: Decimal | None
    event_id: int | None


@dataclass(frozen=True, slots=True)
class ResolutionInfo:
    """Resolution state of one condition from `/v2/resolutions`.

    `resolved_at` of a resolved row that carries none is its last update time.
    """

    condition_id: str
    status: str
    resolved_at: datetime | None


@dataclass(frozen=True, slots=True)
class UserStats:
    """Wallet statistics from `/v2/user-stats`. `distinct_markets` is the API's `trades`.

    `raw` is the answer as parsed, so its numbers are `Decimal`.
    """

    join_date: datetime | None
    distinct_markets: int
    realized_pnl: Decimal | None
    volume_usdc: Decimal | None
    raw: dict[str, Any]


@dataclass(frozen=True, slots=True)
class Deposit:
    """The DEPOSIT rows of one transaction from `/v2/activity`, amounts summed."""

    transaction_hash: str
    ts: datetime
    usdc: Decimal


@dataclass(frozen=True, slots=True)
class GammaMarket:
    """Market metadata from Gamma `/markets/keyset`."""

    condition_id: str
    gamma_market_id: int
    title: str
    slug: str
    start_date: datetime | None
    end_date: datetime | None
    closed: bool
    closed_time: datetime | None
    neg_risk: bool
    volume_usd: Decimal | None
    liquidity_usd: Decimal | None
    resolution_status: str | None
    event_id: int | None
    event_slug: str | None


@dataclass(frozen=True, slots=True)
class Tag:
    """One Gamma event tag."""

    id: int
    label: str
    slug: str
