from datetime import date

import pytest
from sqlalchemy import text

from polscan.partitions import drop_expired_partitions, ensure_month_partition, list_partitions


def test_ensure_is_idempotent(conn):
    ensure_month_partition(conn, "trades", date(2026, 12, 1))
    ensure_month_partition(conn, "trades", date(2026, 12, 17))
    names = (
        conn.execute(
            text("SELECT relname FROM pg_class WHERE relname LIKE 'trades_y%' AND relkind = 'r'")
        )
        .scalars()
        .all()
    )
    assert names == ["trades_y2026m12"]


def test_drop_expired_keeps_recent(conn):
    for m in (date(2026, 9, 1), date(2026, 10, 1), date(2026, 11, 1), date(2026, 12, 1)):
        ensure_month_partition(conn, "trades", m)
    dropped = drop_expired_partitions(conn, "trades", keep_months=2, today=date(2026, 12, 17))
    assert dropped == ["trades_y2026m09"]


def test_trades_bounds_are_utc_whatever_the_session_time_zone(conn):
    conn.execute(text("SET LOCAL TIME ZONE 'America/New_York'"))
    ensure_month_partition(conn, "trades", date(2026, 12, 1))
    ensure_month_partition(conn, "trades", date(2027, 1, 1))
    conn.execute(
        text(
            "INSERT INTO trades (ts, trade_key, tx_hash, wallet_id, token_id, side, price, size,"
            " cash_usd) VALUES ('2026-12-31 23:59:59+00', 'a', 'a', 1, 1, 1, 0.5, 1, 0.5),"
            " ('2027-01-01 00:00:00+00', 'b', 'b', 1, 1, 1, 0.5, 1, 0.5)"
        )
    )
    assert conn.execute(text("SELECT count(*) FROM trades_y2026m12")).scalar_one() == 1
    assert conn.execute(text("SELECT count(*) FROM trades_y2027m01")).scalar_one() == 1


def test_pair_daily_partitions(conn):
    ensure_month_partition(conn, "pair_daily", date(2026, 11, 30))
    ensure_month_partition(conn, "pair_daily", date(2026, 12, 1))
    assert list_partitions(conn, "pair_daily") == ["pair_daily_y2026m11", "pair_daily_y2026m12"]
    dropped = drop_expired_partitions(conn, "pair_daily", keep_months=1, today=date(2027, 1, 1))
    assert dropped == ["pair_daily_y2026m11"]
    assert list_partitions(conn, "pair_daily") == ["pair_daily_y2026m12"]


@pytest.mark.parametrize(
    ("keep_months", "today", "expected"),
    [
        (1, date(2027, 1, 1), ["trades_y2026m10", "trades_y2026m11"]),
        (1, date(2027, 1, 31), ["trades_y2026m10", "trades_y2026m11"]),
        (2, date(2027, 1, 31), ["trades_y2026m10"]),
        (3, date(2027, 1, 1), []),
        (2, date(2027, 2, 1), ["trades_y2026m10", "trades_y2026m11"]),
    ],
)
def test_drop_expired_boundaries_across_the_year_end(conn, keep_months, today, expected):
    # The month of `today` and `keep_months` full months before it stay; so do later months.
    for m in (date(2026, 10, 1), date(2026, 11, 1), date(2026, 12, 1), date(2027, 1, 1)):
        ensure_month_partition(conn, "trades", m)
    ensure_month_partition(conn, "trades", date(2027, 2, 1))
    assert drop_expired_partitions(conn, "trades", keep_months, today) == expected
    assert "trades_y2027m02" in list_partitions(conn, "trades")


def test_unknown_table_is_rejected(conn):
    with pytest.raises(ValueError):
        ensure_month_partition(conn, "wallets", date(2026, 12, 1))
