"""Monthly range partitions of `trades` (on `ts`) and `pair_daily` (on `day`)."""

import datetime
import re

from sqlalchemy import Connection, text

PARTITIONED_TABLES = ("trades", "pair_daily")


def _check_table(table: str) -> None:
    if table not in PARTITIONED_TABLES:
        raise ValueError(f"not a partitioned table: {table!r}")


def _month_start(day: datetime.date) -> datetime.date:
    return datetime.date(day.year, day.month, 1)


def _add_months(month: datetime.date, n: int) -> datetime.date:
    index = month.year * 12 + month.month - 1 + n
    return datetime.date(index // 12, index % 12 + 1, 1)


def partition_name(table: str, month: datetime.date) -> str:
    return f"{table}_y{month.year:04d}m{month.month:02d}"


def _bound(table: str, month: datetime.date) -> str:
    # `trades.ts` is TIMESTAMPTZ: give the bound in UTC so the session time zone does not matter.
    return f"{month.isoformat()} 00:00:00+00" if table == "trades" else month.isoformat()


def ensure_month_partition(conn: Connection, table: str, month: datetime.date) -> None:
    """Create the partition of `table` that holds `month`; no-op when it exists."""
    _check_table(table)
    start = _month_start(month)
    end = _add_months(start, 1)
    conn.execute(
        text(
            f"CREATE TABLE IF NOT EXISTS {partition_name(table, start)} PARTITION OF {table} "
            f"FOR VALUES FROM ('{_bound(table, start)}') TO ('{_bound(table, end)}')"
        )
    )


def list_partitions(conn: Connection, table: str) -> list[str]:
    """Names of all partitions of `table`, sorted."""
    _check_table(table)
    return sorted(
        conn.execute(
            text(
                "SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
                "WHERE i.inhparent = CAST(:t AS regclass)"
            ),
            {"t": table},
        )
        .scalars()
        .all()
    )


def drop_expired_partitions(
    conn: Connection, table: str, keep_months: int, today: datetime.date
) -> list[str]:
    """Drop partitions wholly older than `keep_months` full months before `today`'s month."""
    _check_table(table)
    cutoff = _add_months(_month_start(today), -keep_months)
    pattern = re.compile(rf"^{table}_y(\d{{4}})m(\d{{2}})$")
    dropped = []
    for name in list_partitions(conn, table):
        match = pattern.match(name)
        if match is None:
            continue
        month = datetime.date(int(match[1]), int(match[2]), 1)
        if _add_months(month, 1) <= cutoff:
            conn.execute(text(f"DROP TABLE {name}"))
            dropped.append(name)
    return dropped
