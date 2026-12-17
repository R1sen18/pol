from datetime import UTC, datetime, timedelta

from factories import make_trade_row

from polscan.polymarket.types import TradeRow

T = 1_797_500_000
NOW = datetime.fromtimestamp(T, UTC)
SEC = timedelta(seconds=1)
MIN = timedelta(minutes=1)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
W1 = "0x" + "11" * 20
W2 = "0x" + "22" * 20
W3 = "0x" + "33" * 20
TX0, TX1, TX2, TX3, TX4, TX5 = ("0x" + f"{n:02x}" * 32 for n in range(0xA0, 0xA6))
C1, C2, C3 = ("0x" + f"{n:02x}" * 32 for n in range(0xC1, 0xC4))


def row(ts: int, tx: str, wallet: str, **overrides) -> TradeRow:
    return make_trade_row(timestamp=ts, transaction_hash=tx, proxy_wallet=wallet, **overrides)
