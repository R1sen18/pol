from dataclasses import replace
from decimal import Decimal

from polscan.polymarket.types import TradeRow


def make_trade_row(**overrides) -> TradeRow:
    row = TradeRow(
        proxy_wallet="0x" + "a" * 40,
        side="BUY",
        token_id="1",
        condition_id="0x" + "c" * 64,
        size=Decimal("10"),
        price=Decimal("0.5"),
        timestamp=1_797_500_000,
        transaction_hash="0x" + "1" * 64,
        title="",
        slug="",
        event_slug="",
        outcome="Yes",
        outcome_index=0,
        name="",
        pseudonym="",
    )
    return replace(row, **overrides)
