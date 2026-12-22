from decimal import Decimal

import pytest
import sqlalchemy
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from factories import (
    add_deposit,
    add_job_run,
    add_market,
    add_market_daily,
    add_pair_daily,
    add_signal,
    add_tag,
    add_token,
    add_trade,
    add_wallet,
    add_wallet_token_stats,
    set_ingest_state,
)
from helpers import (
    C1,
    NOW,
    TX1,
    TX2,
    W1,
    T,
    all_rows,
    count,
    covered_until,
    fetch_all,
    one,
    snapshot,
    truncate_all,
)

from polscan.schema import metadata

EXPECTED = {
    "wallets",
    "markets",
    "tokens",
    "tags",
    "market_tags",
    "trades",
    "wallet_token_stats",
    "pair_daily",
    "market_daily",
    "wallet_deposits",
    "signals",
    "ingest_state",
    "job_runs",
}


def test_migration_creates_all_tables(engine):
    assert EXPECTED <= set(sqlalchemy.inspect(engine).get_table_names())


def test_model_matches_migration(engine):
    # alembic autogenerate against the migrated database finds nothing to do
    with engine.connect() as c:
        diff = compare_metadata(MigrationContext.configure(c), metadata)
    assert diff == []


def test_signal_status_is_constrained(conn):
    wallet_id = add_wallet(conn)
    with pytest.raises(sqlalchemy.exc.IntegrityError):
        add_signal(conn, wallet_id, status="bogus")


def test_factories_fill_every_table(conn):
    wallet = add_wallet(conn, name="alice")
    market = add_market(conn, title="Will it rain?")
    token = add_token(conn, market)
    add_trade(conn, wallet, token, ts=T, tx_hash=TX1)
    add_wallet_token_stats(conn, wallet, token, buy_shares=Decimal("10"))
    add_pair_daily(conn, market_id=market)
    add_market_daily(conn, market)
    add_deposit(conn, wallet, tx_hash=TX2)
    tag = add_tag(conn, market, label="Sports")
    assert add_tag(conn, market, id=tag, label="Sport") == tag
    add_signal(conn, wallet, features={"a": 1})
    add_job_run(conn, "ingest_live", stats={"inserted": 3})
    set_ingest_state(conn, "live", covered_until=T)
    for table in EXPECTED:
        assert count(conn, table) >= 1, table
    assert add_wallet(conn) != add_wallet(conn)
    assert one(conn, "SELECT label FROM tags") == ("Sport",)
    assert one(conn, "SELECT ts, tx_hash FROM trades") == (NOW, bytes.fromhex(TX1[2:]))
    assert all_rows(conn, "SELECT (stats->>'inserted')::int FROM job_runs") == [(3,)]


def test_truncate_all_restores_the_migrated_state(engine, clean_db):
    with engine.begin() as c:
        add_trade(c, add_wallet(c, address=W1), add_token(c, add_market(c, condition_id=C1)))
        add_pair_daily(c)
    set_ingest_state(engine, "live", covered_until=T - 100)
    set_ingest_state(engine, "live", resume_cursor="x")
    assert covered_until(engine) == T - 100
    snap = snapshot(engine)
    ((_, _, _, address, token_id, *_),) = snap["trades"]
    assert address == W1 and token_id.isdigit()
    assert len(snap["pair_daily"]) == 1 and snap["wallet_token_stats"] == []
    truncate_all(engine)
    assert count(engine, "trades") == 0 and count(engine, "ingest_state") == 0
    assert fetch_all(engine, "SELECT relname FROM pg_class WHERE relname ~ '_y[0-9]{4}m'") == []
    with engine.connect() as c:
        diff = compare_metadata(MigrationContext.configure(c), metadata)
    assert diff == []
