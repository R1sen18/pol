"""Deterministic keys for trade rows, which carry no id of their own (spec 7.1)."""

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from polscan.polymarket.types import TradeRow


def canonical_decimal(d: Decimal) -> str:
    """Plain notation without exponent or trailing zeros; "0" for zero."""
    if d.is_zero():
        return "0"
    text = format(d, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def compute_trade_key(row: TradeRow, dup_seq: int) -> bytes:
    """First 16 bytes of SHA-256 over the row's identifying values and its dup_seq."""
    text = "|".join(
        [
            row.transaction_hash,
            row.proxy_wallet,
            row.token_id,
            row.side,
            canonical_decimal(row.price),
            canonical_decimal(row.size),
            str(dup_seq),
        ]
    )
    return hashlib.sha256(text.encode("utf-8")).digest()[:16]


@dataclass(frozen=True)
class KeyedTrade:
    row: TradeRow
    dup_seq: int
    trade_key: bytes


def key_trades(rows: Sequence[TradeRow]) -> list[KeyedTrade]:
    """Key rows in input order; dup_seq counts earlier identical rows."""
    seen: dict[tuple[str, str, str, str, str, str], int] = {}
    keyed: list[KeyedTrade] = []
    for row in rows:
        identity = (
            row.transaction_hash,
            row.proxy_wallet,
            row.token_id,
            row.side,
            canonical_decimal(row.price),
            canonical_decimal(row.size),
        )
        dup_seq = seen.get(identity, 0)
        seen[identity] = dup_seq + 1
        keyed.append(KeyedTrade(row, dup_seq, compute_trade_key(row, dup_seq)))
    return keyed
