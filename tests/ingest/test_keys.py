from decimal import Decimal

from factories import make_trade_row

from polscan.ingest.keys import canonical_decimal, compute_trade_key, key_trades


def test_canonical_decimal():
    assert canonical_decimal(Decimal("12.50")) == "12.5"
    assert canonical_decimal(Decimal("1E+2")) == "100"
    assert canonical_decimal(Decimal("0.0000001")) == "0.0000001"
    assert canonical_decimal(Decimal("0.0")) == "0"


def test_key_is_16_bytes_and_stable_across_number_spelling():
    a = make_trade_row(size=Decimal("12.5"))
    b = make_trade_row(size=Decimal("12.50"))
    assert len(compute_trade_key(a, 0)) == 16
    assert compute_trade_key(a, 0) == compute_trade_key(b, 0)


def test_identical_rows_get_increasing_dup_seq():
    rows = [make_trade_row(), make_trade_row(), make_trade_row(side="SELL")]
    keyed = key_trades(rows)
    assert [k.dup_seq for k in keyed] == [0, 1, 0]
    assert len({k.trade_key for k in keyed}) == 3
