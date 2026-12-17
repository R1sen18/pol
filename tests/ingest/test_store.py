import threading
import time
from decimal import Decimal

from factories import make_trade_row
from helpers import C1, C2, TX0, TX1, TX2, W1, W2, W3, one
from sqlalchemy import text

from polscan.ingest.store import BatchStats, store_batch


def _count(conn, table):
    return conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()


def test_stores_rows_dimensions_and_stats(conn):
    rows = [
        make_trade_row(proxy_wallet=W1, side="BUY", size=Decimal("10"), price=Decimal("0.3")),
        make_trade_row(proxy_wallet=W2, side="SELL", size=Decimal("10"), price=Decimal("0.3")),
    ]
    stats = store_batch(conn, rows)
    assert (stats.rows, stats.inserted, stats.paired_tx) == (2, 2, 1)
    assert _count(conn, "trades") == 2 and _count(conn, "wallets") == 2
    assert _count(conn, "markets") == 1 and _count(conn, "tokens") == 1
    buy = conn.execute(
        text(
            "SELECT buy_shares, buy_cash, n_fills FROM wallet_token_stats s "
            "JOIN wallets w ON w.id = s.wallet_id WHERE w.address = :a"
        ),
        {"a": W1},
    ).one()
    assert buy == (Decimal("10"), Decimal("3.0"), 1)
    assert conn.execute(text("SELECT n_fills, cash_usd FROM pair_daily")).one() == (
        1,
        Decimal("3.0"),
    )


def test_second_store_of_same_batch_changes_nothing(conn):
    rows = [make_trade_row(proxy_wallet=W1), make_trade_row(proxy_wallet=W2, side="SELL")]
    store_batch(conn, rows)
    stats = store_batch(conn, rows)
    assert (stats.inserted, stats.paired_tx, stats.mixed_tx) == (0, 0, 0)
    assert _count(conn, "trades") == 2
    assert conn.execute(text("SELECT sum(n_fills) FROM wallet_token_stats")).scalar_one() == 2
    assert conn.execute(text("SELECT sum(n_fills) FROM pair_daily")).scalar_one() == 1


def test_pair_is_ordered_by_wallet_id_not_address(conn):
    # W2 gets the smaller id
    store_batch(conn, [make_trade_row(proxy_wallet=W2, transaction_hash=TX0)])
    store_batch(
        conn, [make_trade_row(proxy_wallet=W1), make_trade_row(proxy_wallet=W2, side="SELL")]
    )
    lo, hi = conn.execute(text("SELECT wallet_lo, wallet_hi FROM pair_daily")).one()
    ids = dict(conn.execute(text("SELECT address, id FROM wallets")).all())
    assert (lo, hi) == (ids[W2], ids[W1]) and lo < hi


def test_identical_rows_are_both_stored(conn):
    rows = [
        make_trade_row(proxy_wallet=W1),
        make_trade_row(proxy_wallet=W1),
        make_trade_row(proxy_wallet=W2, size=Decimal("20"), side="SELL"),
    ]
    assert store_batch(conn, rows).inserted == 3
    assert store_batch(conn, rows).inserted == 0


def test_late_row_in_known_transaction_is_stored_but_not_paired(conn):
    first = [make_trade_row(proxy_wallet=W1), make_trade_row(proxy_wallet=W2, side="SELL")]
    store_batch(conn, first)
    stats = store_batch(conn, first + [make_trade_row(proxy_wallet=W3, side="SELL")])
    assert (stats.inserted, stats.mixed_tx, stats.paired_tx) == (1, 1, 0)
    assert conn.execute(text("SELECT sum(n_fills) FROM pair_daily")).scalar_one() == 1


def test_month_boundary_creates_partitions(conn):
    dec_31 = 1_798_761_599  # 2026-12-31 23:59:59 UTC
    rows = [
        make_trade_row(timestamp=dec_31, transaction_hash=TX1),
        make_trade_row(timestamp=dec_31 + 1, transaction_hash=TX2),
    ]
    assert store_batch(conn, rows).inserted == 2
    assert _count(conn, "trades_y2026m12") == 1 and _count(conn, "trades_y2027m01") == 1


def test_wallet_times_and_names(conn):
    store_batch(conn, [make_trade_row(timestamp=200, name="old")])
    store_batch(conn, [make_trade_row(timestamp=100, name="", transaction_hash=TX2)])
    w = conn.execute(
        text(
            "SELECT name, extract(epoch from first_trade_ts), extract(epoch from last_trade_ts) "
            "FROM wallets"
        )
    ).one()
    assert (w[0], int(w[1]), int(w[2])) == ("old", 100, 200)
    assert (
        int(
            conn.execute(text("SELECT extract(epoch from last_trade_ts) FROM markets")).scalar_one()
        )
        == 200
    )


def test_unlabeled_outcome_and_empty_title_are_accepted(conn):
    assert (
        store_batch(conn, [make_trade_row(outcome="", outcome_index=999, title="")]).inserted == 1
    )


def test_empty_batch(conn):
    assert store_batch(conn, []) == BatchStats()


def test_trade_columns(conn):
    token = "843215796608167220350448231863500146247444487240279128911335351339806883840"
    store_batch(
        conn,
        [
            make_trade_row(
                side="SELL",
                token_id=token,
                size=Decimal("12.345678"),
                price=Decimal("0.8200000001"),
                transaction_hash=TX1,
            )
        ],
    )
    side, price, size, cash, tx_hash, token_text, ts = one(
        conn,
        "SELECT t.side, t.price, t.size, t.cash_usd, t.tx_hash, CAST(k.token_id AS text), "
        "CAST(extract(epoch FROM t.ts) AS bigint) FROM trades t JOIN tokens k ON k.id = t.token_id",
    )
    assert side == -1
    assert (price, size) == (Decimal("0.8200000001"), Decimal("12.345678"))
    assert cash == Decimal("12.345678") * Decimal("0.8200000001")
    assert bytes(tx_hash) == bytes.fromhex(TX1[2:])
    assert token_text == token and ts == 1_797_500_000


def test_sell_side_stats_and_times(conn):
    store_batch(
        conn,
        [
            make_trade_row(side="SELL", size=Decimal("4"), price=Decimal("0.25"), timestamp=300),
            make_trade_row(side="BUY", transaction_hash=TX1, timestamp=100),
        ],
    )
    assert one(
        conn,
        "SELECT buy_shares, buy_cash, sell_shares, sell_cash, n_fills, "
        "CAST(extract(epoch FROM first_ts) AS bigint), CAST(extract(epoch FROM last_ts) AS bigint) "
        "FROM wallet_token_stats",
    ) == (Decimal("10"), Decimal("5.0"), Decimal("4"), Decimal("1.00"), 2, 100, 300)


def test_stats_update_moves_updated_at(conn):
    store_batch(conn, [make_trade_row(transaction_hash=TX0)])
    conn.execute(text("UPDATE wallet_token_stats SET updated_at = now() - interval '1 day'"))
    store_batch(conn, [make_trade_row(transaction_hash=TX1)])
    n_fills, fresh = one(conn, "SELECT n_fills, updated_at = now() FROM wallet_token_stats")
    assert (n_fills, fresh) == (2, True)


def test_taker_is_paired_with_each_other_row(conn):
    rows = [
        make_trade_row(proxy_wallet=W1, size=Decimal("119"), price=Decimal("0.26")),
        make_trade_row(proxy_wallet=W2, size=Decimal("94"), price=Decimal("0.74"), token_id="2"),
        make_trade_row(proxy_wallet=W3, size=Decimal("25"), price=Decimal("0.74"), token_id="2"),
    ]
    stats = store_batch(conn, rows)
    assert (stats.paired_tx, stats.unpaired_tx) == (1, 0)
    pairs = conn.execute(
        text(
            "SELECT lo.address, hi.address, p.day, p.n_fills, p.shares, p.cash_usd "
            "FROM pair_daily p JOIN wallets lo ON lo.id = p.wallet_lo "
            "JOIN wallets hi ON hi.id = p.wallet_hi ORDER BY p.shares DESC"
        )
    ).all()
    day = pairs[0][2]
    assert day.isoformat() == "2026-12-17"
    assert [tuple(p) for p in pairs] == [
        (W1, W2, day, 1, Decimal("94"), Decimal("69.56")),
        (W1, W3, day, 1, Decimal("25"), Decimal("18.50")),
    ]


def test_pairs_of_one_day_and_market_are_summed(conn):
    def tx(hash_, ts):
        return [
            make_trade_row(proxy_wallet=W1, transaction_hash=hash_, timestamp=ts),
            make_trade_row(proxy_wallet=W2, side="SELL", transaction_hash=hash_, timestamp=ts),
        ]

    stats = store_batch(conn, tx(TX0, 1_797_500_000) + tx(TX1, 1_797_500_100))
    assert stats.paired_tx == 2
    assert one(conn, "SELECT n_fills, shares, cash_usd FROM pair_daily") == (
        2,
        Decimal("20"),
        Decimal("10.0"),
    )


def test_pair_market_is_the_other_rows_market(conn):
    rows = [
        make_trade_row(proxy_wallet=W1, condition_id=C1, token_id="1"),
        make_trade_row(proxy_wallet=W2, condition_id=C2, token_id="2", side="SELL"),
    ]
    store_batch(conn, rows)
    assert one(
        conn, "SELECT m.condition_id FROM pair_daily p JOIN markets m ON m.id = p.market_id"
    ) == (C2,)


def test_unpaired_transactions_are_counted(conn):
    single = [make_trade_row(transaction_hash=TX0)]
    no_taker = [
        make_trade_row(proxy_wallet=w, size=Decimal("5"), transaction_hash=TX1)
        for w in (W1, W2, W3)
    ]
    stats = store_batch(conn, single + no_taker)
    assert (stats.inserted, stats.paired_tx, stats.unpaired_tx) == (4, 0, 2)
    assert _count(conn, "pair_daily") == 0


def test_names_and_market_texts(conn):
    store_batch(
        conn,
        [
            make_trade_row(
                name="n1", pseudonym="p1", title="T", slug="s", event_slug="e", timestamp=1
            )
        ],
    )
    store_batch(
        conn,
        [
            make_trade_row(
                name="n2", pseudonym="", title="", slug="", event_slug="", transaction_hash=TX1
            )
        ],
    )
    assert one(conn, "SELECT name, pseudonym FROM wallets") == ("n2", "p1")
    assert one(conn, "SELECT title, slug, event_slug FROM markets") == ("T", "s", "e")


def test_empty_texts_are_stored_as_null(conn):
    store_batch(conn, [make_trade_row(outcome="", title="")])
    assert one(conn, "SELECT name, pseudonym FROM wallets") == (None, None)
    assert one(conn, "SELECT title, slug, event_slug FROM markets") == (None, None, None)
    assert one(conn, "SELECT outcome FROM tokens") == (None,)


def test_batch_stats_add():
    a = BatchStats(rows=1, inserted=2, paired_tx=3, unpaired_tx=4, mixed_tx=5)
    assert a + a == BatchStats(rows=2, inserted=4, paired_tx=6, unpaired_tx=8, mixed_tx=10)


def _wait_for_lock_waiter(engine, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with engine.connect() as c:
            waiting = c.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND wait_event_type = 'Lock'"
                )
            ).scalar_one()
        if waiting:
            return
        time.sleep(0.05)
    raise AssertionError("second store_batch never waited for a lock")


def test_concurrent_creation_of_the_same_partition(engine, clean_db):
    # Two processes store the first rows of a new month at the same time: the second waits for
    # the first one's partition, then must go on instead of failing with "already exists".
    ts = 1_803_859_200  # 2027-03-01 00:00:00 UTC
    first = [make_trade_row(proxy_wallet=W1, timestamp=ts, transaction_hash=TX0)]
    second = [
        make_trade_row(
            proxy_wallet=W2, timestamp=ts, transaction_hash=TX1, token_id="2", condition_id=C1
        )
    ]
    errors = []

    def store_second():
        try:
            with engine.begin() as c:
                store_batch(c, second)
        except Exception as exc:  # reported by the assertion below
            errors.append(exc)

    with engine.connect() as c:
        tx = c.begin()
        store_batch(c, first)
        worker = threading.Thread(target=store_second)
        worker.start()
        try:
            _wait_for_lock_waiter(engine)
        finally:
            tx.commit()
            worker.join(timeout=30)
    assert errors == []
    with engine.connect() as c:
        assert _count(c, "trades_y2027m03") == 2
