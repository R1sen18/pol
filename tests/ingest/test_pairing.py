import random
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


def test_small_fill_next_to_the_taker_is_not_a_second_taker():
    # seen live: with a symmetric tolerance the 10.0 row (10.0 vs 10.01 + 0.01) would qualify too
    rows = [
        make_trade_row(proxy_wallet=W1, size=Decimal("10.01"), price=Decimal("0.997")),
        make_trade_row(proxy_wallet=W2, size=Decimal("0.01"), price=Decimal("0.002"), token_id="2"),
        make_trade_row(proxy_wallet=W3, size=Decimal("10.0"), price=Decimal("0.003"), token_id="2"),
    ]
    pairs = pair_transaction(rows)
    assert [(p.wallet_lo, p.wallet_hi, p.shares) for p in pairs] == [
        (W1, W2, Decimal("0.01")),
        (W1, W3, Decimal("10.0")),
    ]


def test_small_fill_next_to_a_large_maker_row():
    # seen live: the 8.500639 row is 0.02 short of the sum of the others
    rows = [
        make_trade_row(proxy_wallet=W2, size=Decimal("8.500639"), price=Decimal("0.53")),
        make_trade_row(proxy_wallet=W3, size=Decimal("0.01"), price=Decimal("0.53")),
        make_trade_row(
            proxy_wallet=W1, size=Decimal("8.510639"), price=Decimal("0.47"), token_id="2"
        ),
    ]
    assert pair_transaction(rows) == [
        Pair(W1, W2, rows[0].condition_id, Decimal("8.500639"), Decimal("4.50533867")),
        Pair(W1, W3, rows[0].condition_id, Decimal("0.01"), Decimal("0.0053")),
    ]


def test_row_smaller_than_sum_of_others_is_not_a_taker():
    rows = [
        make_trade_row(proxy_wallet=W1, size=Decimal("9.99")),
        make_trade_row(proxy_wallet=W2, size=Decimal("6")),
        make_trade_row(proxy_wallet=W3, size=Decimal("4")),
    ]
    assert pair_transaction(rows) is None


def test_taker_may_exceed_sum_of_others_by_exactly_the_tolerance():
    def rows(taker_size: str):
        return [
            make_trade_row(proxy_wallet=W1, size=Decimal(taker_size)),
            make_trade_row(proxy_wallet=W2, size=Decimal("6")),
            make_trade_row(proxy_wallet=W3, size=Decimal("4")),
        ]

    pairs = pair_transaction(rows("10.02"))  # 0.01 * (3 - 1) above the sum of the others
    assert [(p.wallet_lo, p.wallet_hi, p.shares) for p in pairs] == [
        (W1, W2, Decimal("6")),
        (W1, W3, Decimal("4")),
    ]
    assert pair_transaction(rows("10.020001")) is None


def test_row_equal_to_sum_of_others_is_found_in_random_transactions():
    rnd = random.Random(20261217)
    for _ in range(300):
        sizes = [Decimal(rnd.randint(1, 10**8)).scaleb(-6) for _ in range(rnd.randint(2, 12))]
        rows = [make_trade_row(proxy_wallet=W2, size=s, price=Decimal("0.6")) for s in sizes]
        rows.append(make_trade_row(proxy_wallet=W1, size=sum(sizes), price=Decimal("0.4")))
        rnd.shuffle(rows)
        pairs = pair_transaction(rows)
        assert pairs is not None
        assert all((p.wallet_lo, p.wallet_hi) == (W1, W2) for p in pairs)
        assert sorted(p.shares for p in pairs) == sorted(sizes)
