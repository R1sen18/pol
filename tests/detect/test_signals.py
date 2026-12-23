import dataclasses
import threading
import time
from datetime import date
from decimal import Decimal

import pytest
from factories import add_wallet
from helpers import HOUR, NOW, all_rows, fetch_all, one
from sqlalchemy import text

from polscan.detect.config import DetectSettings
from polscan.detect.signals import (
    DetectorResult,
    Signal,
    SignalCounts,
    round_half_up,
    severity_for,
    upsert_signals,
)


def test_severity_bands():
    assert [severity_for(s) for s in (29, 30, 49, 50, 69, 70, 100)] == [
        None,
        "low",
        "low",
        "medium",
        "medium",
        "high",
        "high",
    ]


def test_round_half_up():
    assert (round_half_up(52.5), round_half_up(Decimal("51.4"))) == (53, 51)


def test_round_half_up_more():
    assert (round_half_up(17.5), round_half_up(Decimal("0.25") * 70), round_half_up(0)) == (
        18,
        18,
        0,
    )


def test_insert_then_update_keeps_review(conn):
    w = add_wallet(conn)
    s = Signal("insider", "k1", w, 72, {"a": 1}, ["r"])
    assert upsert_signals(conn, [s], NOW).created == 1
    conn.execute(text("UPDATE signals SET status = 'dismissed', note = 'known market maker'"))
    counts = upsert_signals(conn, [dataclasses.replace(s, score=55, outcome="won")], NOW + HOUR)
    assert counts.updated == 1
    assert one(
        conn, "SELECT score, severity, outcome, status, note, created_at, updated_at FROM signals"
    ) == (55, "medium", "won", "dismissed", "known market maker", NOW, NOW + HOUR)


def test_insert_stores_every_field(conn):
    w, w2 = add_wallet(conn), add_wallet(conn)
    s = Signal(
        "wash_pair",
        "k",
        w,
        80,
        {"cash": "100.5", "n": 3},
        ["Reason one", "Reason two"],
        related_wallet_id=w2,
        market_id=7,
        token_id=9,
        window_day=date(2026, 12, 16),
        outcome="open",
    )
    assert upsert_signals(conn, [s], NOW) == SignalCounts(created=1)
    assert one(
        conn,
        "SELECT detector, dedup_key, wallet_id, related_wallet_id, market_id, token_id, window_day,"
        " score, severity, outcome, features, reasons, status, note, created_at, updated_at"
        " FROM signals",
    ) == (
        "wash_pair",
        "k",
        w,
        w2,
        7,
        9,
        date(2026, 12, 16),
        80,
        "high",
        "open",
        {"cash": "100.5", "n": 3},
        ["Reason one", "Reason two"],
        "new",
        None,
        NOW,
        NOW,
    )


def test_update_replaces_features_and_reasons(conn):
    w = add_wallet(conn)
    upsert_signals(conn, [Signal("skill", "s", w, 60, {"a": 1, "b": 2}, ["old"])], NOW)
    upsert_signals(conn, [Signal("skill", "s", w, 61, {"c": 3}, ["new"])], NOW + HOUR)
    assert one(conn, "SELECT features, reasons FROM signals") == ({"c": 3}, ["new"])


def test_rerun_is_idempotent(conn):
    w = add_wallet(conn)
    s = Signal("insider", "k", w, 45, {"x": "1"}, ["r"], market_id=1, token_id=2, outcome="open")
    upsert_signals(conn, [s], NOW)
    sql = "SELECT * FROM signals"
    before = one(conn, sql)
    assert upsert_signals(conn, [s], NOW) == SignalCounts(updated=1)
    assert one(conn, sql) == before


def test_below_threshold_deletes_only_unreviewed(conn):
    w = add_wallet(conn)
    upsert_signals(
        conn, [Signal("insider", "a", w, 40, {}, []), Signal("insider", "b", w, 40, {}, [])], NOW
    )
    conn.execute(text("UPDATE signals SET status = 'watching' WHERE dedup_key = 'b'"))
    counts = upsert_signals(
        conn, [Signal("insider", "a", w, 10, {}, []), Signal("insider", "b", w, 10, {}, [])], NOW
    )
    assert (counts.deleted, counts.updated) == (1, 1)
    assert all_rows(conn, "SELECT dedup_key, score, severity FROM signals") == [("b", 10, "low")]


def test_below_threshold_keeps_review_and_updates_fields(conn):
    w = add_wallet(conn)
    upsert_signals(conn, [Signal("insider", "k", w, 90, {"a": 1}, ["old"])], NOW)
    conn.execute(text("UPDATE signals SET status = 'escalated', note = 'look again'"))
    s = Signal("insider", "k", w, 0, {"a": 2}, ["new"], outcome="lost")
    assert upsert_signals(conn, [s], NOW + HOUR) == SignalCounts(updated=1)
    assert one(
        conn,
        "SELECT score, severity, outcome, features, reasons, status, note, created_at, updated_at"
        " FROM signals",
    ) == (0, "low", "lost", {"a": 2}, ["new"], "escalated", "look again", NOW, NOW + HOUR)


def test_low_score_without_stored_row_is_ignored(conn):
    assert upsert_signals(conn, [Signal("skill", "z", add_wallet(conn), 12, {}, [])], NOW) == (
        SignalCounts()
    )
    assert one(conn, "SELECT count(*) FROM signals") == (0,)


def test_same_key_twice_in_one_call_last_one_wins(conn):
    w = add_wallet(conn)
    s = Signal("insider", "k", w, 40, {"n": 1}, ["first"])
    counts = upsert_signals(conn, [s, dataclasses.replace(s, score=80, reasons=["second"])], NOW)
    assert counts == SignalCounts(created=1, updated=1)
    assert all_rows(conn, "SELECT score, severity, reasons FROM signals") == [
        (80, "high", ["second"])
    ]


def _wait_for_blocked_session(engine) -> None:
    """Return once a session of this database waits for a lock (fail after 10 seconds)."""
    sql = (
        "SELECT count(*) FROM pg_stat_activity"
        " WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    deadline = time.monotonic() + 10
    while fetch_all(engine, sql) == [(0,)]:
        assert time.monotonic() < deadline, "no session blocked on a lock"
        time.sleep(0.01)


@pytest.mark.parametrize(
    ("before", "review", "counts", "rows"),
    [
        # The reviewer picks the signal up: it is kept, with the review.
        ("new", "watching", SignalCounts(updated=1), [(10, "low", "watching", "checked")]),
        ("watching", "escalated", SignalCounts(updated=1), [(10, "low", "escalated", "checked")]),
        # The reviewer hands it back: it is an unreviewed signal below the threshold.
        ("watching", "new", SignalCounts(deleted=1), []),
    ],
)
def test_review_committed_while_the_store_waits_decides(
    engine, clean_db, before, review, counts, rows
):
    w = add_wallet(engine)
    with engine.begin() as c:
        upsert_signals(c, [Signal("insider", "k", w, 80, {}, [])], NOW)
        c.execute(text("UPDATE signals SET status = :s"), {"s": before})
    result = []

    def detect():
        with engine.begin() as c:
            result.append(upsert_signals(c, [Signal("insider", "k", w, 10, {}, [])], NOW + HOUR))

    thread = threading.Thread(target=detect)
    with engine.connect() as reviewer:
        reviewer.execute(text("UPDATE signals SET status = :s, note = 'checked'"), {"s": review})
        thread.start()
        try:
            _wait_for_blocked_session(engine)
            reviewer.commit()
        finally:
            reviewer.rollback()
            thread.join(10)
    assert result == [counts]
    assert fetch_all(engine, "SELECT score, severity, status, note FROM signals") == rows


def test_review_committed_while_an_update_waits_is_kept(engine, clean_db):
    w = add_wallet(engine)
    s = Signal("insider", "k", w, 80, {}, [])
    with engine.begin() as c:
        upsert_signals(c, [s], NOW)
    result = []

    def detect():
        with engine.begin() as c:
            result.append(upsert_signals(c, [dataclasses.replace(s, score=55)], NOW + HOUR))

    thread = threading.Thread(target=detect)
    with engine.connect() as reviewer:
        reviewer.execute(text("UPDATE signals SET status = 'dismissed', note = 'checked'"))
        thread.start()
        try:
            _wait_for_blocked_session(engine)
            reviewer.commit()
        finally:
            reviewer.rollback()
            thread.join(10)
    assert result == [SignalCounts(updated=1)]
    assert fetch_all(engine, "SELECT score, severity, status, note FROM signals") == [
        (55, "medium", "dismissed", "checked")
    ]


def test_same_key_in_other_detector_is_separate(conn):
    w = add_wallet(conn)
    upsert_signals(conn, [Signal("wash_self", "k", w, 70, {}, [])], NOW)
    counts = upsert_signals(conn, [Signal("wash_pair", "k", w, 50, {}, [])], NOW)
    assert counts == SignalCounts(created=1)
    assert all_rows(conn, "SELECT detector, score FROM signals ORDER BY detector") == [
        ("wash_pair", 50),
        ("wash_self", 70),
    ]


def test_counts_add():
    assert SignalCounts(1, 2, 3) + SignalCounts(10, 20, 30) == SignalCounts(11, 22, 33)


def test_detector_result_stats():
    r = DetectorResult(candidates=5, evaluated=4, waiting=1, signals=SignalCounts(2, 1, 1))
    assert r.as_stats() == {
        "candidates": 5,
        "evaluated": 4,
        "waiting": 1,
        "created": 2,
        "updated": 1,
        "deleted": 1,
    }
    assert DetectorResult().as_stats() == dict.fromkeys(
        ("candidates", "evaluated", "waiting", "created", "updated", "deleted"), 0
    )


def test_defaults():
    s = DetectSettings(_env_file=None)
    assert s.insider_min_net_cash == Decimal("5000")
    assert isinstance(s.insider_min_net_cash, Decimal)
    assert s.insider_longshot_prices == (Decimal("0.20"), Decimal("0.40"), Decimal("0.60"))
    assert s.insider_fresh_points == (25, 18, 8)
    assert s.insider_timing_hours == (24, 72)
    assert s.insider_lost_factor == Decimal("0.25")
    assert (s.skill_min_positions, s.skill_min_z, s.skill_min_profit) == (20, 3.0, 5000)
    assert (s.wash_pair_min_fills, s.wash_pair_min_share, s.wash_pair_full_cash) == (
        20,
        Decimal("0.5"),
        50000,
    )
    assert (s.enrich_poll_seconds, s.detect_poll_seconds, s.skill_interval_seconds) == (
        60,
        300,
        3600,
    )


def test_every_default_matches_the_spec():
    """Spec section 7.3, value by value; a wrong default would change every score."""
    d = Decimal
    assert DetectSettings(_env_file=None).model_dump() == {
        "enrich_poll_seconds": 60,
        "detect_poll_seconds": 300,
        "skill_interval_seconds": 3600,
        "insider_min_net_cash": d("5000"),
        "insider_timing_hours": (24, 72),
        "insider_timing_lifetime_share": (d("0.1"), d("0.3")),
        "insider_fresh_days": (1, 7, 30),
        "insider_fresh_points": (25, 18, 8),
        "insider_concentration_markets": (3, 10),
        "insider_concentration_points": (20, 10),
        "insider_longshot_prices": (d("0.20"), d("0.40"), d("0.60")),
        "insider_longshot_points": (20, 12, 5),
        "insider_size_cash": (d("50000"), d("20000"), d("5000")),
        "insider_size_points": (15, 10, 5),
        "insider_timing_share": d("0.5"),
        "insider_timing_points": (10, 5),
        "insider_funding_hours": 48,
        "insider_funding_share": d("0.8"),
        "insider_funding_points": 10,
        "insider_lost_factor": d("0.25"),
        "skill_min_positions": 20,
        "skill_min_position_cash": d("100"),
        "skill_min_z": 3.0,
        "skill_min_profit": d("5000"),
        "skill_excluded_tags": ("up-or-down", "crypto-prices", "5M", "15M", "1H"),
        "wash_self_min_cash": d("1000"),
        "wash_self_full_cash": d("20000"),
        "wash_pair_min_fills": 20,
        "wash_pair_min_cash": d("5000"),
        "wash_pair_min_share": d("0.5"),
        "wash_pair_full_cash": d("50000"),
    }


def test_only_the_z_threshold_is_a_float():
    values = DetectSettings(_env_file=None).model_dump()
    flat = {
        (name, i): v
        for name, value in values.items()
        for i, v in enumerate(value if isinstance(value, tuple) else (value,))
    }
    assert [name for (name, _), v in flat.items() if isinstance(v, float)] == ["skill_min_z"]


def test_env_override(monkeypatch):
    monkeypatch.setenv("POLSCAN_DETECT_INSIDER_MIN_NET_CASH", "250")
    assert DetectSettings(_env_file=None).insider_min_net_cash == 250


def test_env_override_tuple(monkeypatch):
    monkeypatch.setenv("POLSCAN_DETECT_INSIDER_FRESH_DAYS", "[2, 8, 31]")
    assert DetectSettings(_env_file=None).insider_fresh_days == (2, 8, 31)
