from decimal import Decimal

from enrich_fakes import FakeDataApi, LockProbe
from factories import add_deposit, add_wallet
from helpers import DAY, HOUR, MIN, NOW, TX1, TX2, W1, W2, W3, all_rows, one
from sqlalchemy import text

from polscan.enrich import wallets as wallets_module
from polscan.enrich.wallets import STATS_MAX_AGE, enrich_wallets, request_wallet_stats
from polscan.polymarket.http import ApiError
from polscan.polymarket.types import Deposit, UserStats


def _stats(**kw) -> UserStats:
    values = {
        "join_date": NOW - 3 * DAY,
        "distinct_markets": 2,
        "realized_pnl": Decimal("10"),
        "volume_usdc": Decimal("900"),
        "raw": {},
    }
    return UserStats(**{**values, **kw})


def test_stats_max_age_is_a_day():
    assert STATS_MAX_AGE == DAY


def test_stores_stats_and_deposits(conn):
    w = add_wallet(conn, address=W1)
    request_wallet_stats(conn, [w], NOW)
    api = FakeDataApi(
        stats={
            W1: UserStats(
                NOW - 3 * DAY,
                2,
                Decimal("10"),
                Decimal("900"),
                {"x": 1, "pnl": Decimal("-70.968521")},
            )
        },
        deposits={W1: [Deposit(TX1, NOW - 4 * HOUR, Decimal("5000"))]},
    )
    assert enrich_wallets(conn, api, NOW + MIN) == (1, 0)
    assert one(conn, "SELECT join_date, distinct_markets, stats_fetched_at FROM wallets") == (
        NOW - 3 * DAY,
        2,
        NOW + MIN,
    )
    assert one(conn, "SELECT realized_pnl, volume_usdc FROM wallets") == (
        Decimal("10"),
        Decimal("900"),
    )
    assert one(conn, "SELECT usdc FROM wallet_deposits") == (Decimal("5000"),)
    assert one(conn, "SELECT stats->>'x', stats->>'pnl' FROM wallets") == ("1", "-70.968521")
    assert enrich_wallets(conn, api, NOW + 2 * MIN) == (0, 0)  # nothing due


def test_deposit_upsert_replaces_ts_and_amount(conn):
    w = add_wallet(conn, address=W1)
    add_deposit(conn, w, tx_hash=TX1, ts=NOW - DAY, usdc=Decimal("1"))
    request_wallet_stats(conn, [w], NOW)
    api = FakeDataApi(
        stats={W1: _stats()},
        deposits={
            W1: [
                Deposit(TX2, NOW - HOUR, Decimal("7")),
                Deposit(TX1, NOW - 2 * HOUR, Decimal("5")),
            ]
        },
    )
    enrich_wallets(conn, api, NOW)
    assert all_rows(
        conn, "SELECT '0x' || encode(tx_hash, 'hex'), ts, usdc FROM wallet_deposits ORDER BY ts"
    ) == [(TX1, NOW - 2 * HOUR, Decimal("5")), (TX2, NOW - HOUR, Decimal("7"))]


def test_unknown_wallet_is_marked_fetched(conn):
    w = add_wallet(conn, address=W1)
    request_wallet_stats(conn, [w], NOW)
    assert enrich_wallets(conn, FakeDataApi(stats={}), NOW + MIN) == (1, 0)
    assert one(conn, "SELECT join_date, stats_fetched_at FROM wallets") == (None, NOW + MIN)


def test_api_error_for_one_wallet_does_not_stop_the_others(conn, caplog):
    bad = add_wallet(conn, address=W1)
    good = add_wallet(conn, address=W2)
    request_wallet_stats(conn, [bad], NOW - MIN)
    request_wallet_stats(conn, [good], NOW)
    api = FakeDataApi(
        stats={W1: _stats(), W2: _stats(distinct_markets=5)},
        deposits={W1: ApiError(500, None, "boom")},
    )
    assert enrich_wallets(conn, api, NOW + MIN) == (1, 1)
    assert api.stats_calls == [W1, W2]
    assert all_rows(
        conn, "SELECT address, distinct_markets, stats_fetched_at FROM wallets ORDER BY id"
    ) == [(W1, None, NOW + MIN), (W2, 5, NOW + MIN)]
    assert "boom" in caplog.text
    assert enrich_wallets(conn, api, NOW + 2 * MIN) == (0, 0)


def test_wallet_never_requested_is_not_fetched(conn):
    add_wallet(conn, address=W1)
    api = FakeDataApi(stats={W1: _stats()})
    assert enrich_wallets(conn, api, NOW) == (0, 0)
    assert api.stats_calls == []


def test_oldest_request_first_and_limit(conn):
    a = add_wallet(conn, address=W1)
    b = add_wallet(conn, address=W2)
    c = add_wallet(conn, address=W3)
    request_wallet_stats(conn, [b], NOW - 2 * MIN)
    request_wallet_stats(conn, [c], NOW - 3 * MIN)
    request_wallet_stats(conn, [a], NOW - MIN)
    api = FakeDataApi()
    assert enrich_wallets(conn, api, NOW, limit=2) == (2, 0)
    assert api.stats_calls == [W3, W2]


def test_pending_request_keeps_its_queue_position(conn):
    a = add_wallet(conn, address=W1)
    b = add_wallet(conn, address=W2)
    request_wallet_stats(conn, [a], NOW - 2 * MIN)
    request_wallet_stats(conn, [b], NOW - MIN)
    request_wallet_stats(conn, [a, b], NOW)  # both pending: nothing changes
    assert all_rows(conn, "SELECT stats_requested_at FROM wallets ORDER BY id") == [
        (NOW - 2 * MIN,),
        (NOW - MIN,),
    ]
    api = FakeDataApi()
    enrich_wallets(conn, api, NOW, limit=1)
    assert api.stats_calls == [W1]


def test_request_after_fetch_queues_the_wallet_again(conn):
    w = add_wallet(conn, address=W1)
    request_wallet_stats(conn, [w], NOW)
    enrich_wallets(conn, FakeDataApi(), NOW + MIN)
    request_wallet_stats(conn, [w], NOW + DAY)
    assert one(conn, "SELECT stats_requested_at FROM wallets") == (NOW + DAY,)
    api = FakeDataApi()
    assert enrich_wallets(conn, api, NOW + DAY + MIN) == (1, 0)


def test_request_after_an_answered_request_takes_the_new_time(conn):
    # requested before, fetched after: not pending, so a new request takes the new time
    w = add_wallet(conn, address=W1, stats_requested_at=NOW - DAY, stats_fetched_at=NOW - HOUR)
    request_wallet_stats(conn, [w], NOW)
    assert one(conn, "SELECT stats_requested_at FROM wallets") == (NOW,)


def test_wallet_whose_write_fails_is_rolled_back_counted_and_marked(conn, caplog):
    bad = add_wallet(conn, address=W1)
    good = add_wallet(conn, address=W2)
    request_wallet_stats(conn, [bad, good], NOW)
    api = FakeDataApi(
        # 2**40 markets do not fit the INTEGER column: the statistics update fails
        stats={W1: _stats(distinct_markets=2**40), W2: _stats(distinct_markets=5)},
        deposits={W1: [Deposit(TX1, NOW - HOUR, Decimal("7"))]},
    )
    assert enrich_wallets(conn, api, NOW + MIN) == (1, 1)
    assert all_rows(
        conn, "SELECT address, distinct_markets, stats_fetched_at FROM wallets ORDER BY id"
    ) == [(W1, None, NOW + MIN), (W2, 5, NOW + MIN)]
    assert one(conn, "SELECT count(*) FROM wallet_deposits") == (0,)
    assert "statistics of wallet" in caplog.text


def test_no_row_lock_is_held_while_a_request_is_in_flight(engine, clean_db):
    a = add_wallet(engine, address=W1)
    b = add_wallet(engine, address=W2)
    with engine.begin() as conn:
        request_wallet_stats(conn, [a, b], NOW)
    api = FakeDataApi(
        stats={W1: _stats(), W2: _stats()},
        deposits={W1: [Deposit(TX1, NOW - HOUR, Decimal("7"))]},
    )
    api.on_request = probe = LockProbe(engine)
    with engine.begin() as conn:
        result = enrich_wallets(conn, api, NOW + MIN)
    assert probe.calls == 4  # statistics and deposits of two wallets
    assert probe.blocked == []
    assert result == (2, 0)


def test_due_query_reads_the_pending_index(conn):
    # The query must keep the predicate of the partial index, or every call scans `wallets`.
    conn.execute(text("SET LOCAL enable_seqscan = off"))
    plan = "\n".join(
        row[0] for row in conn.execute(text(f"EXPLAIN {wallets_module._DUE.text}"), {"limit": 20})
    )
    assert "ix_wallets_stats_pending" in plan


def test_more_wallets_than_one_statement_has_parameters_can_be_requested(conn):
    # A statement takes at most 65535 parameters; a detector pass after a long backfill can
    # have more waiting wallets than that.
    conn.execute(
        text(
            "INSERT INTO wallets (address) "
            "SELECT '0x' || lpad(to_hex(n), 40, '0') FROM generate_series(1, 70000) n"
        )
    )
    ids = list(conn.execute(text("SELECT id FROM wallets")).scalars())
    request_wallet_stats(conn, ids, NOW)
    assert one(conn, "SELECT count(*) FROM wallets WHERE stats_requested_at = :t", t=NOW) == (
        70000,
    )
