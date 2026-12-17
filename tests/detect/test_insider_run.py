from decimal import Decimal

import pytest
from factories import (
    add_deposit,
    add_market,
    add_signal,
    add_token,
    add_trade,
    add_wallet,
    add_wallet_token_stats,
)
from helpers import DAY, HOUR, MIN, NOW, all_rows, one
from sqlalchemy import text

from polscan.detect.config import DetectSettings
from polscan.detect.insider import STATS_COMMIT_LAG, run_insider

CFG = DetectSettings(_env_file=None)
OLD = NOW - 10 * DAY  # a change time long before `since`


def _wallet(conn, **cols) -> int:
    cols.setdefault("join_date", NOW - 12 * HOUR)
    cols.setdefault("first_trade_ts", NOW - 12 * HOUR)
    cols.setdefault("distinct_markets", 1)
    cols.setdefault("stats_fetched_at", NOW)
    return add_wallet(conn, **cols)


def _position(conn, wallet_id: int, *, resolved: bool = True, net=Decimal("60000"), **stats):
    """A 60000 USDC buy of 400000 shares at NOW; resolves (won) 10 hours later when `resolved`."""
    market_cols = {"resolved_at": NOW + 10 * HOUR} if resolved else {}
    token_cols = (
        {"resolved": True, "final_price": Decimal("1"), "resolved_recorded_at": OLD}
        if resolved
        else {}
    )
    m = add_market(conn, **market_cols)
    t = add_token(conn, m, **token_cols)
    stats.setdefault("updated_at", OLD)
    add_wallet_token_stats(
        conn,
        wallet_id,
        t,
        buy_shares=Decimal("400000"),
        buy_cash=Decimal("60000"),
        sell_shares=Decimal("0") if net == Decimal("60000") else Decimal("1"),
        sell_cash=Decimal("60000") - net,
        n_fills=1,
        first_ts=NOW,
        last_ts=NOW,
        **stats,
    )
    add_trade(
        conn,
        wallet_id,
        t,
        ts=NOW,
        side=1,
        price=Decimal("0.15"),
        size=Decimal("400000"),
        cash_usd=Decimal("60000"),
    )
    return m, t


def test_fresh_wallet_large_winning_position_becomes_high_signal(conn):
    w = _wallet(conn)
    m, t = _position(conn, w)
    add_deposit(conn, w, ts=NOW - 6 * HOUR, usdc=Decimal("60000"))
    result = run_insider(conn, CFG, NOW, since=None)
    assert (result.candidates, result.evaluated, result.signals.created) == (1, 1, 1)
    assert one(conn, "SELECT detector, score, severity, outcome FROM signals") == (
        "insider",
        100,
        "high",
        "won",
    )
    dedup_key, wallet_id, market_id, token_id, features, reasons = one(
        conn, "SELECT dedup_key, wallet_id, market_id, token_id, features, reasons FROM signals"
    )
    assert (dedup_key, wallet_id, market_id, token_id) == (f"{w}:{t}", w, m, t)
    assert features["points"] == {
        "fresh": 25,
        "concentration": 20,
        "longshot": 20,
        "size": 15,
        "timing": 10,
        "funding": 10,
    }
    assert features["buy_cash_24h"] == "60000"
    assert features["deposits_before"] == "60000"
    assert features["first_fill_ts"] == NOW.isoformat()
    assert features["resolved_at"] == (NOW + 10 * HOUR).isoformat()
    assert len(reasons) == 6


def test_trades_and_deposits_outside_the_windows_are_not_counted(conn):
    w = _wallet(conn)
    m = add_market(conn, resolved_at=NOW + 100 * HOUR)
    t = add_token(conn, m, resolved=True, final_price=Decimal("1"), resolved_recorded_at=OLD)
    add_wallet_token_stats(
        conn,
        w,
        t,
        buy_shares=Decimal("400000"),
        buy_cash=Decimal("60000"),
        first_ts=NOW,
        updated_at=OLD,
    )
    # 72 hours and 24 hours before resolution are inside their windows; one hour after is not
    add_trade(conn, w, t, ts=NOW + 28 * HOUR, side=1, cash_usd=Decimal("20000"))
    add_trade(conn, w, t, ts=NOW + 76 * HOUR, side=1, cash_usd=Decimal("10000"))
    add_trade(conn, w, t, ts=NOW + 80 * HOUR, side=-1, cash_usd=Decimal("50000"))
    add_trade(conn, w, t, ts=NOW + 101 * HOUR, side=1, cash_usd=Decimal("99999"))
    add_trade(conn, w, t, ts=NOW, side=1, cash_usd=Decimal("30000"))
    add_trade(conn, add_wallet(conn), t, ts=NOW + 90 * HOUR, side=1, cash_usd=Decimal("50000"))
    # 48 hours before the first fill is inside the window, earlier and later deposits are not
    add_deposit(conn, w, ts=NOW - 48 * HOUR, usdc=Decimal("1000"))
    add_deposit(conn, w, ts=NOW - 49 * HOUR, usdc=Decimal("50000"))
    add_deposit(conn, w, ts=NOW + MIN, usdc=Decimal("50000"))
    add_deposit(conn, add_wallet(conn), ts=NOW - HOUR, usdc=Decimal("50000"))
    run_insider(conn, CFG, NOW, since=None)
    f = one(conn, "SELECT features FROM signals")[0]
    assert (f["buy_cash_24h"], f["buy_cash_72h"], f["deposits_before"]) == (
        "10000",
        "30000",
        "1000",
    )
    assert (f["points"]["timing"], f["points"]["funding"]) == (5, 0)


def test_candidate_without_stats_waits_and_requests_them(conn):
    w = _wallet(conn, stats_fetched_at=None)
    _position(conn, w)
    result = run_insider(conn, CFG, NOW, since=None)
    assert (result.candidates, result.waiting, result.evaluated) == (1, 1, 0)
    assert one(conn, "SELECT stats_requested_at FROM wallets") == (NOW,)
    assert one(conn, "SELECT count(*) FROM signals") == (0,)


def test_candidate_with_stale_stats_waits(conn):
    w = _wallet(conn, stats_fetched_at=NOW - 25 * HOUR)
    _position(conn, w)
    result = run_insider(conn, CFG, NOW, since=None)
    assert (result.waiting, result.evaluated) == (1, 0)
    assert one(conn, "SELECT stats_requested_at FROM wallets") == (NOW,)


def test_pending_request_is_not_moved_to_the_back_of_the_queue(conn):
    w = _wallet(conn, stats_fetched_at=None, stats_requested_at=NOW - HOUR)
    _position(conn, w)
    result = run_insider(conn, CFG, NOW, since=None)
    assert result.waiting == 1
    assert one(conn, "SELECT stats_requested_at FROM wallets") == (NOW - HOUR,)


def test_fulfilled_request_with_stale_stats_is_requested_again(conn):
    older = _wallet(conn, stats_fetched_at=NOW - 25 * HOUR, stats_requested_at=NOW - 26 * HOUR)
    equal = _wallet(conn, stats_fetched_at=NOW - 25 * HOUR, stats_requested_at=NOW - 25 * HOUR)
    _position(conn, older)
    _position(conn, equal)
    assert run_insider(conn, CFG, NOW, since=None).waiting == 2
    assert all_rows(conn, "SELECT DISTINCT stats_requested_at FROM wallets") == [(NOW,)]


def test_two_waiting_positions_of_one_wallet(conn):
    w = _wallet(conn, stats_fetched_at=None)
    _position(conn, w)
    _position(conn, w)
    result = run_insider(conn, CFG, NOW, since=None)
    assert (result.candidates, result.waiting, result.evaluated) == (2, 2, 0)
    assert one(conn, "SELECT stats_requested_at FROM wallets") == (NOW,)


def test_waiting_candidate_is_evaluated_once_its_stats_arrive(conn):
    # the three loops together: the position was written long ago, the wallet has no statistics
    w = _wallet(conn, stats_fetched_at=None, join_date=None, distinct_markets=None)
    _position(conn, w)
    first = run_insider(conn, CFG, NOW, since=None)
    assert (first.waiting, first.evaluated) == (1, 0)
    # the next run (since = start of this one minus 60 seconds) does not see it: nothing changed
    idle = run_insider(conn, CFG, NOW + 5 * MIN, since=NOW - MIN)
    assert (idle.candidates, idle.waiting) == (0, 0)
    assert one(conn, "SELECT stats_requested_at FROM wallets") == (NOW,)
    # enrichment answers the request
    conn.execute(
        text(
            "UPDATE wallets SET stats_fetched_at = :ts, join_date = :joined, distinct_markets = 1"
        ),
        {"ts": NOW + 6 * MIN, "joined": NOW - 12 * HOUR},
    )
    result = run_insider(conn, CFG, NOW + 10 * MIN, since=NOW + 4 * MIN)
    assert (result.candidates, result.waiting, result.evaluated) == (1, 0, 1)
    assert result.signals.created == 1
    assert one(conn, "SELECT stats_requested_at FROM wallets") == (NOW,)


def test_statistics_committed_late_are_still_picked_up(conn):
    # Enrichment stamps stats_fetched_at before its HTTP calls and commits after them, so a
    # stamp may be older than `since` when it becomes visible.
    since = NOW - HOUR
    late = _wallet(conn, stats_fetched_at=since - STATS_COMMIT_LAG)
    _position(conn, late)
    too_old = _wallet(conn, stats_fetched_at=since - STATS_COMMIT_LAG - MIN)
    _position(conn, too_old)
    result = run_insider(conn, CFG, NOW, since=since)
    assert (result.candidates, result.evaluated) == (1, 1)
    assert one(conn, "SELECT wallet_id FROM signals") == (late,)


def test_wallet_marked_fetched_without_statistics_is_evaluated(conn):
    # a failed or empty statistics fetch sets only stats_fetched_at; no first trade time either
    w = _wallet(conn, join_date=None, distinct_markets=None, first_trade_ts=None)
    _position(conn, w)
    result = run_insider(conn, CFG, NOW, since=None)
    assert (result.waiting, result.evaluated) == (0, 1)
    f = one(conn, "SELECT features FROM signals")[0]
    assert (f["wallet_origin_ts"], f["distinct_markets"]) == (NOW.isoformat(), 1)


def test_unknown_wallet_uses_fallbacks(conn):
    w = _wallet(conn, join_date=None, distinct_markets=None, first_trade_ts=NOW - 2 * DAY)
    _position(conn, w)
    _position(conn, w, net=Decimal("100"))  # a second market in the scanner's own data
    run_insider(conn, CFG, NOW, since=None)
    f = one(conn, "SELECT features FROM signals")[0]
    assert (f["points"]["fresh"], f["points"]["concentration"]) == (18, 20)
    assert (f["wallet_origin_ts"], f["distinct_markets"]) == ((NOW - 2 * DAY).isoformat(), 2)
    assert f["join_date_known"] is False
    assert one(conn, "SELECT reasons->>0 FROM signals") == (
        "No join date known; the wallet's first trade seen by polscan was 2.0 days before its "
        "first fill in this market",
    )


def test_wallet_with_a_join_date_reports_its_age(conn):
    w = _wallet(conn)
    _position(conn, w)
    run_insider(conn, CFG, NOW, since=None)
    f, reason = one(conn, "SELECT features, reasons->>0 FROM signals")
    assert (f["wallet_origin_ts"], f["join_date_known"]) == ((NOW - 12 * HOUR).isoformat(), True)
    assert reason == "Wallet was 12.0 hours old at its first fill in this market"


def test_no_join_date_and_more_markets_than_the_scanner_has_seen_is_not_a_fresh_wallet(conn):
    # Observed on real data: the API knows 2494 markets of a wallet without a join date and
    # the scanner has seen one of them. Its first trade in the scanner's data, an hour before
    # this fill, says nothing about its age.
    w = _wallet(conn, join_date=None, distinct_markets=2494, first_trade_ts=NOW - HOUR)
    _position(conn, w)
    run_insider(conn, CFG, NOW, since=None)
    score, f, reasons = one(conn, "SELECT score, features, reasons FROM signals")
    # long shot 20, size 15, timing 10; no fresh points, 2494 markets are not concentrated
    assert (score, f["points"]["fresh"], f["points"]["concentration"]) == (45, 0, 0)
    assert (f["wallet_origin_ts"], f["join_date_known"], f["distinct_markets"]) == (
        None,
        False,
        2494,
    )
    assert not [r for r in reasons if "old" in r or "first trade" in r]


@pytest.mark.parametrize(("api_markets", "fresh"), [(1, 18), (2, 18), (3, 0)])
def test_no_join_date_counts_from_the_first_trade_only_when_the_scanner_saw_every_market(
    conn, api_markets, fresh
):
    # the scanner has seen two markets of the wallet, the first trade two days before the fill
    w = _wallet(conn, join_date=None, distinct_markets=api_markets, first_trade_ts=NOW - 2 * DAY)
    _position(conn, w)
    _position(conn, w, net=Decimal("100"))
    run_insider(conn, CFG, NOW, since=None)
    f = one(conn, "SELECT features FROM signals")[0]
    assert (f["points"]["fresh"], f["distinct_markets"]) == (fresh, api_markets)
    origin = (NOW - 2 * DAY).isoformat() if fresh else None
    assert (f["wallet_origin_ts"], f["join_date_known"]) == (origin, False)


def test_unresolved_position_is_open(conn):
    w = _wallet(conn)
    _position(conn, w, resolved=False)
    run_insider(conn, CFG, NOW, since=None)
    score, outcome, f = one(conn, "SELECT score, outcome, features FROM signals")
    # 25 + 20 + 20 + 15, no timing, no deposits
    assert (score, outcome, f["points"]["timing"], f["resolved_at"]) == (80, "open", 0, None)


def test_below_minimum_net_cash_is_not_a_candidate(conn):
    w = _wallet(conn)
    _position(conn, w, net=Decimal("4999.99"))
    result = run_insider(conn, CFG, NOW, since=None)
    assert (result.candidates, result.evaluated) == (0, 0)
    assert one(conn, "SELECT count(*) FROM signals") == (0,)


def test_minimum_net_cash_is_a_candidate(conn):
    w = _wallet(conn)
    _position(conn, w, net=Decimal("5000"))
    assert run_insider(conn, CFG, NOW, since=None).candidates == 1


def test_position_sold_below_minimum_loses_its_unreviewed_signal(conn):
    w = _wallet(conn)
    _, t = _position(conn, w, net=Decimal("100"))
    add_signal(
        conn, w, detector="insider", dedup_key=f"{w}:{t}", token_id=t, score=80, severity="high"
    )
    result = run_insider(conn, CFG, NOW, since=None)
    assert (result.candidates, result.evaluated, result.signals.deleted) == (1, 1, 1)
    assert one(conn, "SELECT count(*) FROM signals") == (0,)


def test_position_sold_below_minimum_keeps_a_reviewed_signal_as_low(conn):
    w = _wallet(conn, stats_fetched_at=None)  # no stats needed to remove a signal
    _, t = _position(conn, w, net=Decimal("100"))
    add_signal(
        conn,
        w,
        detector="insider",
        dedup_key=f"{w}:{t}",
        token_id=t,
        score=80,
        severity="high",
        status="watching",
    )
    result = run_insider(conn, CFG, NOW, since=None)
    assert (result.waiting, result.signals.updated) == (0, 1)
    score, severity, status, reasons = one(
        conn, "SELECT score, severity, status, reasons FROM signals"
    )
    assert (score, severity, status, len(reasons)) == (0, "low", "watching", 1)


def test_signals_of_other_detectors_do_not_make_candidates(conn):
    w = _wallet(conn)
    _, t = _position(conn, w, net=Decimal("100"))
    add_signal(conn, w, detector="skill", dedup_key=f"{w}:{t}", token_id=t)
    assert run_insider(conn, CFG, NOW, since=None).candidates == 0


def test_since_limits_candidates_to_changed_rows(conn):
    since = NOW - HOUR
    unchanged = _wallet(conn, stats_fetched_at=NOW - 2 * HOUR)
    _position(conn, unchanged)
    # change time after `since` although the last fill is old
    by_update = _wallet(conn, stats_fetched_at=NOW - 2 * HOUR)
    _position(conn, by_update, updated_at=NOW - MIN)
    # token resolution recorded after `since`
    by_resolution = _wallet(conn, stats_fetched_at=NOW - 2 * HOUR)
    _, t = _position(conn, by_resolution)
    conn.execute(
        text("UPDATE tokens SET resolved_recorded_at = :ts WHERE id = :t"), {"ts": NOW, "t": t}
    )
    # wallet statistics fetched after `since`
    by_stats = _wallet(conn, stats_fetched_at=NOW - MIN)
    _position(conn, by_stats)
    result = run_insider(conn, CFG, NOW, since=since)
    assert (result.candidates, result.evaluated) == (3, 3)
    assert sorted(r[0] for r in all_rows(conn, "SELECT wallet_id FROM signals")) == sorted(
        [by_update, by_resolution, by_stats]
    )
    assert run_insider(conn, CFG, NOW, since=None).candidates == 4


def test_second_run_changes_nothing(conn):
    w = _wallet(conn)
    _position(conn, w)
    run_insider(conn, CFG, NOW, since=None)
    before = one(
        conn, "SELECT score, severity, outcome, features, reasons, created_at FROM signals"
    )
    result = run_insider(conn, CFG, NOW + MIN, since=None)
    assert (result.signals.created, result.signals.updated, result.signals.deleted) == (0, 1, 0)
    after = one(conn, "SELECT score, severity, outcome, features, reasons, created_at FROM signals")
    assert after == before
    assert one(conn, "SELECT updated_at FROM signals") == (NOW + MIN,)


def test_lost_position_is_not_stored(conn):
    w = _wallet(conn)
    _, t = _position(conn, w)
    conn.execute(text("UPDATE tokens SET final_price = 0 WHERE id = :t"), {"t": t})
    result = run_insider(conn, CFG, NOW, since=None)
    assert (result.evaluated, result.signals.created) == (1, 0)
    assert one(conn, "SELECT count(*) FROM signals") == (0,)


def test_lost_position_loses_its_unreviewed_signal(conn):
    w = _wallet(conn)
    _, t = _position(conn, w)
    add_signal(
        conn, w, detector="insider", dedup_key=f"{w}:{t}", token_id=t, score=90, severity="high"
    )
    conn.execute(text("UPDATE tokens SET final_price = 0 WHERE id = :t"), {"t": t})
    result = run_insider(conn, CFG, NOW, since=None)
    assert (result.evaluated, result.signals.deleted) == (1, 1)
    assert one(conn, "SELECT count(*) FROM signals") == (0,)


def test_lost_position_keeps_a_reviewed_signal_as_low(conn):
    w = _wallet(conn)
    _, t = _position(conn, w)
    add_signal(
        conn,
        w,
        detector="insider",
        dedup_key=f"{w}:{t}",
        token_id=t,
        score=90,
        severity="high",
        status="escalated",
        note="checked",
    )
    conn.execute(text("UPDATE tokens SET final_price = 0 WHERE id = :t"), {"t": t})
    result = run_insider(conn, CFG, NOW, since=None)
    assert (result.signals.updated, result.signals.deleted) == (1, 0)
    # 90 points without deposits, times 0.25, rounded half up
    assert one(conn, "SELECT score, severity, outcome, status, note FROM signals") == (
        23,
        "low",
        "lost",
        "escalated",
        "checked",
    )


def test_insider_signal_with_a_foreign_key_format_does_not_stop_the_run(conn):
    w = _wallet(conn)
    _position(conn, w)
    add_signal(conn, add_wallet(conn), detector="insider", dedup_key="not-a-position")
    result = run_insider(conn, CFG, NOW, since=None)
    assert (result.candidates, result.signals.created) == (1, 1)
    assert run_insider(conn, CFG, NOW + MIN, since=NOW - HOUR).candidates == 1
