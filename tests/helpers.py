"""Constants and query helpers shared by the tests of all plans."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import URL, Connection, Engine, make_url, text

from polscan.partitions import PARTITIONED_TABLES, list_partitions
from polscan.polymarket.types import TradeRow
from polscan.schema import metadata

T = 1_797_500_000
NOW = datetime.fromtimestamp(T, UTC)
SEC = timedelta(seconds=1)
MIN = timedelta(minutes=1)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
W1 = "0x" + "11" * 20
W2 = "0x" + "22" * 20
W3 = "0x" + "33" * 20
TX0, TX1, TX2, TX3, TX4, TX5 = ("0x" + f"{n:02x}" * 32 for n in range(0xA0, 0xA6))
C1, C2, C3 = ("0x" + f"{n:02x}" * 32 for n in range(0xC1, 0xC4))


def require_test_database(url: str | URL) -> None:
    """Raise unless the database name starts with `polscan_test`.

    The fixtures drop schema `public` and truncate every table; this keeps them
    away from the real database when POLSCAN_TEST_DATABASE_URL is set wrongly.
    """
    name = make_url(url).database or ""
    if not name.startswith("polscan_test"):
        raise RuntimeError(
            f"refusing to use database {name!r} for tests: its name must start with 'polscan_test'"
        )


def one(conn: Connection, sql: str, **params) -> tuple:
    """The single row of a query (fails unless there is exactly one)."""
    return tuple(conn.execute(text(sql), params).one())


def all_rows(conn: Connection, sql: str, **params) -> list[tuple]:
    return [tuple(r) for r in conn.execute(text(sql), params)]


def fetch_all(engine: Engine, sql: str, **params) -> list[tuple]:
    with engine.connect() as c:
        return all_rows(c, sql, **params)


def count(engine_or_conn: Engine | Connection, table: str) -> int:
    sql = text(f"SELECT count(*) FROM {table}")
    if isinstance(engine_or_conn, Engine):
        with engine_or_conn.connect() as c:
            return c.execute(sql).scalar_one()
    return engine_or_conn.execute(sql).scalar_one()


def truncate_all(engine: Engine) -> None:
    """Empty every table and drop all partitions, so the schema equals the migration again."""
    require_test_database(engine.url)
    names = ", ".join(t.name for t in metadata.sorted_tables)
    with engine.begin() as c:
        c.execute(text(f"TRUNCATE {names} RESTART IDENTITY CASCADE"))
        for table in PARTITIONED_TABLES:
            for partition in list_partitions(c, table):
                c.execute(text(f"DROP TABLE {partition}"))


def covered_until(engine: Engine) -> int:
    """`covered_until` of stream 'live' in epoch seconds."""
    with engine.connect() as c:
        return c.execute(
            text(
                "SELECT CAST(extract(epoch FROM covered_until) AS bigint) "
                "FROM ingest_state WHERE stream = 'live'"
            )
        ).scalar_one()


_SNAPSHOT_SQL = {
    "trades": """
        SELECT t.ts, t.trade_key, t.tx_hash, w.address, CAST(k.token_id AS text), t.side,
               t.price, t.size, t.cash_usd
        FROM trades t JOIN wallets w ON w.id = t.wallet_id JOIN tokens k ON k.id = t.token_id
        ORDER BY 1, 2, 3, 4, 5, 6, 7, 8, 9
    """,
    "wallet_token_stats": """
        SELECT w.address, CAST(k.token_id AS text), s.buy_shares, s.buy_cash, s.sell_shares,
               s.sell_cash, s.n_fills, s.first_ts, s.last_ts
        FROM wallet_token_stats s
        JOIN wallets w ON w.id = s.wallet_id JOIN tokens k ON k.id = s.token_id
        ORDER BY 1, 2, 3, 4, 5, 6, 7, 8, 9
    """,
    # wallet_lo/wallet_hi are ordered by id; ids may differ between runs, so order by address.
    "pair_daily": """
        SELECT p.day, least(lo.address, hi.address), greatest(lo.address, hi.address),
               m.condition_id, p.n_fills, p.shares, p.cash_usd
        FROM pair_daily p
        JOIN wallets lo ON lo.id = p.wallet_lo JOIN wallets hi ON hi.id = p.wallet_hi
        JOIN markets m ON m.id = p.market_id
        ORDER BY 1, 2, 3, 4, 5, 6, 7
    """,
    "market_daily": """
        SELECT d.day, m.condition_id, d.n_rows, d.shares
        FROM market_daily d JOIN markets m ON m.id = d.market_id
        ORDER BY 1, 2, 3, 4
    """,
}


def snapshot(engine: Engine) -> dict[str, list[tuple]]:
    """Sorted rows of trades and the three aggregates kept with them, without surrogate ids."""
    with engine.connect() as c:
        return {table: all_rows(c, sql) for table, sql in _SNAPSHOT_SQL.items()}


def row(ts: int, tx: str, wallet: str, **overrides) -> TradeRow:
    """A feed row with the three fields the walker tests vary."""
    from factories import make_trade_row  # factories imports this module

    return make_trade_row(timestamp=ts, transaction_hash=tx, proxy_wallet=wallet, **overrides)
