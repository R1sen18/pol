from decimal import Decimal

from enrich_fakes import FakeDataApi
from factories import add_deposit, add_wallet
from helpers import DAY, HOUR, MIN, NOW, TX1, TX2, W1, W2, W3, all_rows, one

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
    assert enrich_wallets(conn, api, NOW + MIN) == 1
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
    assert enrich_wallets(conn, api, NOW + 2 * MIN) == 0  # nothing due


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
    assert enrich_wallets(conn, FakeDataApi(stats={}), NOW + MIN) == 1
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
    assert enrich_wallets(conn, api, NOW + MIN) == 2
    assert api.stats_calls == [W1, W2]
    assert all_rows(
        conn, "SELECT address, distinct_markets, stats_fetched_at FROM wallets ORDER BY id"
    ) == [(W1, None, NOW + MIN), (W2, 5, NOW + MIN)]
    assert "boom" in caplog.text
    assert enrich_wallets(conn, api, NOW + 2 * MIN) == 0


def test_wallet_never_requested_is_not_fetched(conn):
    add_wallet(conn, address=W1)
    api = FakeDataApi(stats={W1: _stats()})
    assert enrich_wallets(conn, api, NOW) == 0
    assert api.stats_calls == []


def test_oldest_request_first_and_limit(conn):
    a = add_wallet(conn, address=W1)
    b = add_wallet(conn, address=W2)
    c = add_wallet(conn, address=W3)
    request_wallet_stats(conn, [b], NOW - 2 * MIN)
    request_wallet_stats(conn, [c], NOW - 3 * MIN)
    request_wallet_stats(conn, [a], NOW - MIN)
    api = FakeDataApi()
    assert enrich_wallets(conn, api, NOW, limit=2) == 2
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
    assert enrich_wallets(conn, api, NOW + DAY + MIN) == 1


def test_request_after_an_answered_request_takes_the_new_time(conn):
    # requested before, fetched after: not pending, so a new request takes the new time
    w = add_wallet(conn, address=W1, stats_requested_at=NOW - DAY, stats_fetched_at=NOW - HOUR)
    request_wallet_stats(conn, [w], NOW)
    assert one(conn, "SELECT stats_requested_at FROM wallets") == (NOW,)
