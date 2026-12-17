from datetime import date
from decimal import Decimal

import pytest
from factories import add_market, add_pair_daily, add_wallet
from helpers import DAY, HOUR, NOW, all_rows, one
from sqlalchemy import event, text

from polscan.detect.config import DetectSettings
from polscan.detect.wash import run_wash, score_wash_pair, score_wash_self

CFG = DetectSettings(_env_file=None)
D = date(2026, 12, 15)


def wallets(conn, n: int) -> list[int]:
    return sorted(add_wallet(conn) for _ in range(n))


def pair(conn, a: int, b: int, market: int, n_fills: int, cash: str, day: date = D) -> None:
    lo, hi = sorted((a, b))
    add_pair_daily(
        conn,
        day=day,
        wallet_lo=lo,
        wallet_hi=hi,
        market_id=market,
        n_fills=n_fills,
        cash_usd=Decimal(cash),
    )


def stored(conn) -> list[tuple]:
    return all_rows(
        conn,
        "SELECT detector, dedup_key, wallet_id, related_wallet_id, score FROM signals "
        "ORDER BY detector, dedup_key",
    )


def test_self_score():
    assert [score_wash_self(Decimal(c), CFG) for c in ("1000", "10000", "20000", "90000")] == [
        62,
        80,
        100,
        100,
    ]


def test_pair_score():
    assert score_wash_pair(Decimal("0.5"), Decimal("5000"), CFG) == 53  # 50 + 0 + 2.5
    assert score_wash_pair(Decimal("1"), Decimal("50000"), CFG) == 100
    assert score_wash_pair(Decimal("0.75"), Decimal("25000"), CFG) == 75
    assert score_wash_pair(Decimal("1"), Decimal("900000"), CFG) == 100


def test_pair_that_mostly_trades_with_each_other_is_flagged(conn):
    # day D: A-B 30 fills 12000 cash over two markets (9000 on M1); A-C 2 fills 500; B-C 1 fill 300
    a, b, c = wallets(conn, 3)
    m1, m2, m3 = add_market(conn), add_market(conn), add_market(conn)
    pair(conn, a, b, m2, 10, "3000")
    pair(conn, a, b, m1, 20, "9000")
    pair(conn, a, c, m3, 2, "500")
    pair(conn, b, c, m3, 1, "300")
    result = run_wash(conn, CFG, D, NOW)
    assert (result.candidates, result.evaluated, result.signals.created) == (1, 1, 1)
    row = one(
        conn,
        "SELECT detector, wallet_id, related_wallet_id, market_id, window_day, "
        "(features->>'n_fills')::int FROM signals",
    )
    assert row == ("wash_pair", a, b, m1, D, 30)
    features, dedup_key, score = one(conn, "SELECT features, dedup_key, score FROM signals")
    assert dedup_key == f"{a}:{b}:{D}"
    assert features == {
        "n_fills": 30,
        "cash": "12000",
        "share_lo": "0.9600",  # 12000 / 12500
        "share_hi": "0.9756",  # 12000 / 12300
        "markets": 2,
    }
    # 50 + 25 * (0.96 - 0.5) / 0.5 + 25 * 12000 / 50000 = 50 + 23 + 6 = 79
    assert score == 79


def test_market_maker_pairs_are_not_flagged(conn):
    # MM trades 30 fills, 12000 cash with each of ten different wallets: share for MM is 0.1
    mm = add_wallet(conn)
    market = add_market(conn)
    for other in wallets(conn, 10):
        pair(conn, mm, other, market, 30, "12000")
    result = run_wash(conn, CFG, D, NOW)
    assert (result.candidates, result.evaluated) == (10, 10)
    assert result.signals.created == 0
    assert stored(conn) == []


def test_one_dominant_counterparty_is_flagged_spread_volume_is_not(conn):
    # A trades 8000 with B and 1000 each with C and E: B has 0.8 of A's paired cash.
    # F trades 6000 with G and 1000 each with seven others: share 6000 / 13000 < 0.5.
    a, b, c, e, f, g = wallets(conn, 6)
    market = add_market(conn)
    pair(conn, a, b, market, 25, "8000")
    pair(conn, a, c, market, 5, "1000")
    pair(conn, a, e, market, 5, "1000")
    pair(conn, f, g, market, 25, "6000")
    for other in wallets(conn, 7):
        pair(conn, f, other, market, 5, "1000")
    result = run_wash(conn, CFG, D, NOW)
    assert result.candidates == 2
    assert stored(conn) == [("wash_pair", f"{a}:{b}:{D}", a, b, 69)]  # 50 + 15 + 4


def test_share_is_checked_for_both_wallets(conn):
    # B trades only with A (share 1), but A's cash with B is 0.4 of A's paired cash.
    a, b, c = wallets(conn, 3)
    market = add_market(conn)
    pair(conn, a, b, market, 30, "6000")
    pair(conn, a, c, market, 2, "9000")
    assert run_wash(conn, CFG, D, NOW).signals.created == 0


def test_share_at_threshold_is_flagged_and_self_rows_count_once(conn):
    # A: self 4000 and 6000 with B, total 10000 (not 14000), share 0.6.
    # B: 6000 with A and 6000 with C, share exactly 0.5.
    a, b, c = wallets(conn, 3)
    market = add_market(conn)
    pair(conn, a, a, market, 3, "4000")
    pair(conn, a, b, market, 20, "6000")
    pair(conn, b, c, market, 2, "6000")
    run_wash(conn, CFG, D, NOW)
    assert stored(conn) == [
        ("wash_pair", f"{a}:{b}:{D}", a, b, 53),  # 50 + 0 + 3
        ("wash_self", f"{a}:{a}:{D}", a, a, 68),
    ]
    assert one(conn, "SELECT features FROM signals WHERE detector = 'wash_pair'")[0] == {
        "n_fills": 20,
        "cash": "6000",
        "share_lo": "0.6000",
        "share_hi": "0.5000",
        "markets": 1,
    }


def test_pair_below_fill_or_cash_minimum_is_not_a_candidate(conn):
    a, b, c, e = wallets(conn, 4)
    market = add_market(conn)
    pair(conn, a, b, market, 19, "20000")
    pair(conn, c, e, market, 40, "4999.99")
    result = run_wash(conn, CFG, D, NOW)
    assert (result.candidates, result.signals.created) == (0, 0)


def test_self_trade_is_flagged(conn):
    # A-A 3 fills 4000 cash
    (a,) = wallets(conn, 1)
    pair(conn, a, a, add_market(conn), 3, "4000")
    run_wash(conn, CFG, D, NOW)
    assert one(conn, "SELECT detector, wallet_id, related_wallet_id, score FROM signals") == (
        "wash_self",
        a,
        a,
        68,
    )
    assert one(conn, "SELECT window_day, features->>'cash', reasons FROM signals")[:2] == (
        D,
        "4000",
    )


def test_small_self_trade_is_ignored(conn):
    (a,) = wallets(conn, 1)
    pair(conn, a, a, add_market(conn), 3, "999.99")
    assert run_wash(conn, CFG, D, NOW).candidates == 0
    assert stored(conn) == []


def test_other_days_are_ignored_and_rerun_is_idempotent(conn):
    a, b = wallets(conn, 2)
    market = add_market(conn)
    pair(conn, a, a, market, 3, "4000")
    pair(conn, a, b, market, 30, "12000", day=D - DAY)
    pair(conn, a, b, market, 30, "12000", day=D + DAY)
    first = run_wash(conn, CFG, D, NOW)
    assert first.signals.created == 1
    before = all_rows(conn, "SELECT * FROM signals")
    second = run_wash(conn, CFG, D, NOW + HOUR)
    assert (second.signals.created, second.signals.updated, second.signals.deleted) == (0, 1, 0)
    after = all_rows(conn, "SELECT * FROM signals")
    updated_at = [c for c in conn.execute(text("SELECT * FROM signals")).keys()].index("updated_at")
    assert len(after) == 1
    assert [r[:updated_at] + r[updated_at + 1 :] for r in after] == [
        r[:updated_at] + r[updated_at + 1 :] for r in before
    ]
    assert after[0][updated_at] == NOW + HOUR
    assert stored(conn) == [("wash_self", f"{a}:{a}:{D}", a, a, 68)]


def test_days_are_separate_signals(conn):
    (a,) = wallets(conn, 1)
    market = add_market(conn)
    pair(conn, a, a, market, 3, "4000", day=D)
    pair(conn, a, a, market, 3, "4000", day=D + DAY)
    run_wash(conn, CFG, D, NOW)
    run_wash(conn, CFG, D + DAY, NOW)
    assert [r[1] for r in stored(conn)] == [f"{a}:{a}:{D}", f"{a}:{a}:{D + DAY}"]


@pytest.mark.parametrize(("status", "expected"), [("new", []), ("dismissed", [("low", 0)])])
def test_pair_that_no_longer_qualifies_is_scored_zero(conn, status, expected):
    a, b, c = wallets(conn, 3)
    market = add_market(conn)
    pair(conn, a, b, market, 30, "12000")
    run_wash(conn, CFG, D, NOW)
    conn.execute(text("UPDATE signals SET status = :s"), {"s": status})
    # Later rows of the same day: A trades much more with C, A's share drops to 12000 / 32000.
    pair(conn, a, c, add_market(conn), 5, "20000")
    result = run_wash(conn, CFG, D, NOW + HOUR)
    assert result.candidates == 1
    assert all_rows(conn, "SELECT severity, score FROM signals") == expected


def test_minimums_are_inclusive_and_apply_to_the_sum_over_markets(conn):
    # A-B: 10 fills and 2500 cash in each of two markets, exactly 20 fills and 5000 cash together.
    # C-C: 400 and 600 cash in two markets, exactly 1000 together.
    a, b, c = wallets(conn, 3)
    m1, m2 = add_market(conn), add_market(conn)
    pair(conn, a, b, m1, 10, "2500")
    pair(conn, a, b, m2, 10, "2500")
    pair(conn, c, c, m1, 1, "400")
    pair(conn, c, c, m2, 1, "600")
    assert run_wash(conn, CFG, D, NOW).candidates == 2
    assert stored(conn) == [
        ("wash_pair", f"{a}:{b}:{D}", a, b, 78),  # 50 + 25 + 2.5
        ("wash_self", f"{c}:{c}:{D}", c, c, 62),  # 60 + 2
    ]


def test_reasons_state_the_numbers_in_neutral_words(conn):
    a, b, c = wallets(conn, 3)
    m1, m2 = add_market(conn), add_market(conn)
    pair(conn, a, b, m1, 20, "9000.5")
    pair(conn, a, b, m2, 10, "3000")
    pair(conn, a, c, m1, 2, "500")
    pair(conn, c, c, m1, 1, "1234.5")
    run_wash(conn, CFG, D, NOW)
    reasons = dict(all_rows(conn, "SELECT detector, reasons FROM signals"))
    assert reasons == {
        "wash_pair": [
            "The two wallets were on opposite sides of 30 fills worth 12,000.50 USD"
            " on 2026-12-15 in 2 markets",
            "These fills were 0.96 of the first wallet's paired cash that day"
            " and 1.00 of the second wallet's",
        ],
        "wash_self": [
            "Wallet was on both sides of 1 fill worth 1,234.50 USD on 2026-12-15 in 1 market",
            "These fills were 0.71 of the wallet's paired cash that day",
        ],
    }
    words = " ".join(line for lines in reasons.values() for line in lines).lower()
    for banned in ("fraud", "insider", "manipulat", "suspicious", "cheat"):
        assert banned not in words


def test_candidates_that_do_not_qualify_and_have_no_signal_are_not_sent_to_the_store(conn):
    # Ten candidate pairs of a market maker, none qualifies: the candidate query is the only
    # statement of the run (the store would read one row per signal it is given).
    mm = add_wallet(conn)
    market = add_market(conn)
    for other in wallets(conn, 10):
        pair(conn, mm, other, market, 30, "12000")
    statements = []

    def record(conn_, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(conn, "before_cursor_execute", record)
    try:
        result = run_wash(conn, CFG, D, NOW)
    finally:
        event.remove(conn, "before_cursor_execute", record)
    assert (result.candidates, result.evaluated) == (10, 10)
    assert len(statements) == 1


def test_totals_count_only_the_rows_of_that_day(conn):
    # A and B trade 6000 with each other on D. Rows of the day before and the day after, with
    # A and B as the lower and as the higher wallet id, must not lower the shares of D.
    c, a, b, e = wallets(conn, 4)
    market = add_market(conn)
    pair(conn, a, b, market, 20, "6000")
    pair(conn, a, e, market, 2, "9000", day=D - DAY)
    pair(conn, b, e, market, 2, "9000", day=D + DAY)
    pair(conn, c, a, market, 2, "9000", day=D + DAY)
    pair(conn, c, b, market, 2, "9000", day=D - DAY)
    run_wash(conn, CFG, D, NOW)
    assert one(conn, "SELECT features->>'share_lo', features->>'share_hi', score FROM signals") == (
        "1.0000",
        "1.0000",
        78,
    )


def test_stored_signal_is_removed_when_the_pair_is_below_a_raised_minimum(conn):
    a, b = wallets(conn, 2)
    pair(conn, a, b, add_market(conn), 30, "12000")
    pair(conn, a, a, add_market(conn), 3, "4000")
    assert run_wash(conn, CFG, D, NOW).signals.created == 2
    stricter = CFG.model_copy(
        update={"wash_pair_min_fills": 40, "wash_self_min_cash": Decimal("5000")}
    )
    result = run_wash(conn, stricter, D, NOW + HOUR)
    assert (result.candidates, result.signals.deleted) == (2, 2)
    assert stored(conn) == []
