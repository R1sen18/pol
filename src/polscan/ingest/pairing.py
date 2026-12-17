"""Counterparty pairs derived from the rows of one transaction (spec 7.1 step 5)."""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from polscan.polymarket.types import TradeRow

TAKER_TOLERANCE_PER_ROW = Decimal("0.01")


@dataclass(frozen=True)
class Pair:
    wallet_lo: str
    wallet_hi: str
    condition_id: str
    shares: Decimal
    cash: Decimal


def _pair(first: TradeRow, other: TradeRow) -> Pair:
    wallet_lo, wallet_hi = sorted((first.proxy_wallet, other.proxy_wallet))
    return Pair(
        wallet_lo=wallet_lo,
        wallet_hi=wallet_hi,
        condition_id=other.condition_id,
        shares=other.size,
        cash=other.size * other.price,
    )


def pair_transaction(rows: Sequence[TradeRow]) -> list[Pair] | None:
    """Pairs of one transaction's rows, or None if no taker can be identified."""
    if len(rows) < 2:
        return None
    if len(rows) == 2:
        a, b = rows
        if (b.proxy_wallet, b.token_id) > (a.proxy_wallet, a.token_id):
            return [_pair(a, b)]
        return [_pair(b, a)]

    total = sum((r.size for r in rows), Decimal(0))
    tolerance = TAKER_TOLERANCE_PER_ROW * (len(rows) - 1)
    # One-sided: the feed leaves out fills below 0.01 shares, so the other rows can only
    # fall short of the taker. A symmetric bound also accepts the row next to a small fill.
    takers = [i for i, r in enumerate(rows) if 0 <= r.size - (total - r.size) <= tolerance]
    if len(takers) != 1:
        return None
    taker_index = takers[0]
    taker = rows[taker_index]
    return [_pair(taker, other) for i, other in enumerate(rows) if i != taker_index]
