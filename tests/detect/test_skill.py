from decimal import Decimal

import pytest
from factories import add_market, add_signal, add_token, add_wallet, add_wallet_token_stats
from helpers import HOUR, NOW, all_rows, one
from sqlalchemy import text

from polscan.detect.config import DetectSettings
from polscan.detect.signals import SignalCounts
from polscan.detect.skill import SkillPosition, run_skill, score_skill

CFG = DetectSettings(_env_file=None)


def pos(price, won, profit="300"):
    return SkillPosition(Decimal(price), won, Decimal(profit))


# score_skill


def test_all_longshots_won_scores_100():
    # 25 positions at p = 0.2, all won:
    # expected = 25 * 0.2 = 5, variance = 25 * 0.2 * 0.8 = 4, z = (25 - 5) / sqrt(4) = 10,
    # score = 50 + 10 * (10 - 3) = 120, clamped to 100; profit 25 * 300 = 7500
    s = score_skill([pos("0.2", True)] * 25, CFG)
    assert (s.score, s.wins, s.positions) == (100, 25, 25) and s.z == pytest.approx(10.0)
    assert s.expected_wins == pytest.approx(5.0)
    assert s.profit == Decimal("7500")


def test_z_just_above_threshold():
    # 20 positions at p = 0.5, 17 won:
    # expected = 10, variance = 20 * 0.25 = 5, z = 7 / sqrt(5) = 3.1305,
    # score = 50 + 10 * 0.1305 = 51.3 -> 51
    s = score_skill([pos("0.5", True)] * 17 + [pos("0.5", False)] * 3, CFG)
    assert s.score == 51
    assert s.z == pytest.approx(3.1304951685)


def test_mixed_prices_hand_calculation():
    # 10 positions at p = 0.1 (all won) and 10 at p = 0.5 (8 won):
    # expected = 10 * 0.1 + 10 * 0.5 = 6, variance = 10 * 0.09 + 10 * 0.25 = 3.4,
    # z = (18 - 6) / sqrt(3.4) = 12 / 1.8439089 = 6.5079137,
    # score = 50 + 10 * 3.5079 = 85.08 -> 85
    positions = [pos("0.1", True)] * 10 + [pos("0.5", True)] * 8 + [pos("0.5", False)] * 2
    s = score_skill(positions, CFG)
    assert (s.score, s.positions, s.wins) == (85, 20, 18)
    assert s.expected_wins == pytest.approx(6.0)
    assert s.z == pytest.approx(6.5079137)


def test_z_below_threshold_is_none():
    # 16 of 20 at p = 0.5: z = 6 / sqrt(5) = 2.68 < 3
    assert score_skill([pos("0.5", True)] * 16 + [pos("0.5", False)] * 4, CFG) is None


def test_too_few_positions_or_too_little_profit_is_none():
    assert score_skill([pos("0.2", True)] * 19, CFG) is None
    assert score_skill([pos("0.2", True, profit="10")] * 25, CFG) is None


def test_profit_exactly_at_minimum_qualifies():
    assert score_skill([pos("0.2", True, profit="200")] * 25, CFG).profit == Decimal("5000")


def test_zero_variance_is_none():
    assert score_skill([pos("1", True)] * 30, CFG) is None
    assert score_skill([pos("0", False)] * 30, CFG) is None
    assert score_skill([pos("1", True)] * 15 + [pos("0", False)] * 15, CFG) is None


def test_negative_variance_is_none():
    # a price above 1 cannot occur on Polymarket; p * (1 - p) would be negative
    assert score_skill([pos("1.5", True)] * 25, CFG) is None


def test_single_position_is_guarded():
    one_position = DetectSettings(_env_file=None, skill_min_positions=1, skill_min_z=0.5)
    assert score_skill([pos("1", True, profit="9000")], one_position) is None
    # p = 0.5, won: expected 0.5, variance 0.25, z = 0.5 / 0.5 = 1
    s = score_skill([pos("0.5", True, profit="9000")], one_position)
    assert (s.positions, s.wins, s.z) == (1, 1, pytest.approx(1.0))


def test_empty_list_is_none():
    assert score_skill([], DetectSettings(_env_file=None, skill_min_positions=0)) is None


# run_skill


def position(conn, wallet_id, event_id, *, cash="100", shares="500", final="1", **cols):
    """One wallet_token_stats row on a new market of `event_id` (None: no Gamma event)."""
    market_id = add_market(conn, event_id=event_id)
    token_id = add_token(conn, market_id, resolved=True, final_price=Decimal(final))
    add_wallet_token_stats(
        conn, wallet_id, token_id, buy_cash=Decimal(cash), buy_shares=Decimal(shares), **cols
    )
    return token_id


def winner(conn, n, *, first_event=None):
    """A wallet with `n` winning positions at price 0.2 (100 cash for 500 shares), each on its
    own event; profit per position 500 - 100 = 400."""
    w = add_wallet(conn)
    for i in range(n):
        position(conn, w, None if first_event is None else first_event + i)
    return w


def test_run_counts_one_position_per_event_and_skips_split_payouts(conn):
    a = winner(conn, 25, first_event=1000)
    # five more tokens on the first event; the largest buy_cash (200 for 400 shares, p = 0.5) wins
    for cash, shares, final in [
        ("200", "400", "1"),
        ("150", "200", "0"),
        ("120", "200", "0"),
        ("110", "200", "1"),
        ("101", "200", "0"),
    ]:
        position(conn, a, 1000, cash=cash, shares=shares, final=final)
    position(conn, a, 9000, final="0.5")  # split payout: ignored
    position(conn, a, 9001, cash="99", final="0")  # below skill_min_position_cash: ignored
    position(conn, a, 9002, sell_shares=Decimal("500"), final="0")  # sold out: ignored
    unresolved = add_token(conn, add_market(conn, event_id=9003))
    add_wallet_token_stats(
        conn, a, unresolved, buy_cash=Decimal("100"), buy_shares=Decimal("500")
    )  # not resolved: ignored
    b = add_wallet(conn)
    for _ in range(25):
        position(conn, b, 2000)  # 25 tokens, one event: one position, too few
    result = run_skill(conn, CFG, NOW)
    assert (result.candidates, result.evaluated, result.signals) == (1, 1, SignalCounts(created=1))
    assert all_rows(
        conn, "SELECT wallet_id, score, (features->>'positions')::int FROM signals"
    ) == [(a, 100, 25)]
    f = one(conn, "SELECT features FROM signals")[0]
    # event 1000 is the 0.5 position: expected = 24 * 0.2 + 0.5 = 5.3, profit 24 * 400 + 200
    assert f["expected_wins"] == pytest.approx(5.3)
    assert (f["wins"], f["profit"]) == (25, "9800")
    assert one(conn, "SELECT detector, dedup_key, severity FROM signals") == (
        "skill",
        str(a),
        "high",
    )


def test_markets_without_event_count_as_their_own_event(conn):
    c = winner(conn, 20)  # event_id NULL on every market
    run_skill(conn, CFG, NOW)
    assert all_rows(conn, "SELECT wallet_id, (features->>'positions')::int FROM signals") == [
        (c, 20)
    ]


def test_positions_at_price_one_do_not_divide_by_zero(conn):
    w = add_wallet(conn)
    for i in range(25):
        position(conn, w, 3000 + i, cash="500", shares="500")
    result = run_skill(conn, CFG, NOW)
    assert (result.candidates, result.evaluated, result.signals) == (1, 1, SignalCounts())


def test_wallet_that_stops_qualifying_loses_its_unreviewed_signal(conn):
    winner(conn, 25, first_event=4000)  # unreviewed: its signal is deleted
    reviewed = winner(conn, 25, first_event=5000)
    assert run_skill(conn, CFG, NOW).signals == SignalCounts(created=2)
    conn.execute(
        text("UPDATE signals SET status = 'watching', note = 'n' WHERE wallet_id = :w"),
        {"w": reviewed},
    )
    # both wallets now hold losing positions only
    conn.execute(text("UPDATE tokens SET final_price = 0"))
    result = run_skill(conn, CFG, NOW + HOUR)
    assert result.signals == SignalCounts(updated=1, deleted=1)
    assert all_rows(conn, "SELECT wallet_id, score, severity, status, note FROM signals") == [
        (reviewed, 0, "low", "watching", "n")
    ]


def test_reviewed_signal_below_the_position_minimum_keeps_true_features(conn):
    w = winner(conn, 25, first_event=4500)
    run_skill(conn, CFG, NOW)
    conn.execute(text("UPDATE signals SET status = 'watching'"))
    stricter = DetectSettings(_env_file=None, skill_min_positions=30)
    result = run_skill(conn, stricter, NOW + HOUR)
    assert (result.candidates, result.signals) == (1, SignalCounts(updated=1))
    assert one(conn, "SELECT wallet_id, score, severity FROM signals") == (w, 0, "low")
    f, reasons = one(conn, "SELECT features, reasons FROM signals")
    # the 25 positions are still reported: expected = 25 * 0.2, z = 20 / sqrt(4), profit 25 * 400
    assert (f["positions"], f["wins"], f["profit"]) == (25, 25, "10000")
    assert (f["expected_wins"], f["z"]) == (pytest.approx(5.0), pytest.approx(10.0))
    assert reasons[0].startswith("25 of 25 resolved positions")


def test_largest_buy_cash_is_counted_also_when_it_lost(conn):
    # both outcomes of one market held: the larger buy_cash side counts, whatever its result
    w = winner(conn, 24, first_event=4600)
    market_id = add_market(conn, event_id=4700)
    for cash, final in [("300", "0"), ("100", "1")]:
        token_id = add_token(conn, market_id, resolved=True, final_price=Decimal(final))
        add_wallet_token_stats(conn, w, token_id, buy_cash=Decimal(cash), buy_shares=Decimal("500"))
    run_skill(conn, CFG, NOW)
    f = one(conn, "SELECT features FROM signals")[0]
    # 24 wins at 0.2 and one loss at 300 / 500 = 0.6: expected 5.4, profit 24 * 400 - 300
    assert (f["positions"], f["wins"], f["profit"]) == (25, 24, "9300")
    assert f["expected_wins"] == pytest.approx(5.4)


def test_signal_of_wallet_without_any_position_is_passed_with_score_zero(conn):
    gone, kept = add_wallet(conn), add_wallet(conn)
    add_signal(conn, gone, detector="skill", dedup_key=str(gone), score=80, severity="high")
    add_signal(conn, kept, detector="skill", dedup_key=str(kept), score=80, status="dismissed")
    result = run_skill(conn, CFG, NOW)
    assert (result.candidates, result.evaluated) == (2, 2)
    assert result.signals == SignalCounts(updated=1, deleted=1)
    assert all_rows(
        conn, "SELECT wallet_id, score, severity, features->>'positions' FROM signals"
    ) == [(kept, 0, "low", "0")]


def test_second_run_changes_nothing(conn):
    w = winner(conn, 25, first_event=6000)
    run_skill(conn, CFG, NOW)
    first = one(conn, "SELECT score, severity, features, reasons, created_at FROM signals")
    result = run_skill(conn, CFG, NOW + HOUR)
    assert result.signals == SignalCounts(updated=1)
    assert one(conn, "SELECT score, severity, features, reasons, created_at FROM signals") == first
    assert one(conn, "SELECT wallet_id, updated_at FROM signals") == (w, NOW + HOUR)


def test_reasons_are_neutral(conn):
    winner(conn, 25, first_event=7000)
    run_skill(conn, CFG, NOW)
    reasons = one(conn, "SELECT reasons FROM signals")[0]
    assert reasons and all(isinstance(r, str) for r in reasons)
    for word in ("fraud", "insider", "manipulat", "suspicious", "cheat"):
        assert all(word not in r.lower() for r in reasons)
