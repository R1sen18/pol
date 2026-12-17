"""Typed rows parsed from Polymarket API answers."""

from dataclasses import dataclass
from decimal import Decimal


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
