from decimal import Decimal

from factories import make_trade_row
from helpers import W1, W2, W3

from polscan.ingest.pairing import Pair, pair_transaction


def test_two_rows_make_one_pair():
    rows = [
        make_trade_row(proxy_wallet=W2, size=Decimal("10"), price=Decimal("0.3")),
        make_trade_row(proxy_wallet=W1, size=Decimal("10"), price=Decimal("0.7"), token_id="2"),
    ]
    assert pair_transaction(rows) == [
        Pair(W1, W2, rows[0].condition_id, Decimal("10"), Decimal("3.0"))
    ]


def test_taker_is_row_equal_to_sum_of_others():
    rows = [
        make_trade_row(proxy_wallet=W1, size=Decimal("119"), price=Decimal("0.26")),
        make_trade_row(proxy_wallet=W2, size=Decimal("94"), price=Decimal("0.74"), token_id="2"),
        make_trade_row(proxy_wallet=W3, size=Decimal("25"), price=Decimal("0.74"), token_id="2"),
    ]
    pairs = pair_transaction(rows)
    assert [(p.wallet_lo, p.wallet_hi, p.shares) for p in pairs] == [
        (W1, W2, Decimal("94")),
        (W1, W3, Decimal("25")),
    ]
    assert pairs[0].cash == Decimal("69.56")


def test_self_trade_pair_has_equal_wallets():
    rows = [make_trade_row(proxy_wallet=W1), make_trade_row(proxy_wallet=W1, side="SELL")]
    p = pair_transaction(rows)[0]
    assert p.wallet_lo == p.wallet_hi == W1


def test_no_identifiable_taker_returns_none():
    rows = [make_trade_row(proxy_wallet=w, size=Decimal("5")) for w in (W1, W2, W3)]
    assert pair_transaction(rows) is None


def test_single_row_returns_none():
    assert pair_transaction([make_trade_row()]) is None
