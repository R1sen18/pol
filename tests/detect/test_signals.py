import dataclasses
from datetime import date
from decimal import Decimal

from factories import add_wallet
from helpers import HOUR, NOW, all_rows, one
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


def test_env_override(monkeypatch):
    monkeypatch.setenv("POLSCAN_DETECT_INSIDER_MIN_NET_CASH", "250")
    assert DetectSettings(_env_file=None).insider_min_net_cash == 250


def test_env_override_tuple(monkeypatch):
    monkeypatch.setenv("POLSCAN_DETECT_INSIDER_FRESH_DAYS", "[2, 8, 31]")
    assert DetectSettings(_env_file=None).insider_fresh_days == (2, 8, 31)
