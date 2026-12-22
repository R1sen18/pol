import json
import random
import threading
import time
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal, localcontext
from pathlib import Path

from factories import make_trade_row
from helpers import C1, C2, TX0, TX1, TX2, W1, W2, W3, all_rows, one
from sqlalchemy import text

from polscan.ingest.store import BatchStats, store_batch
from polscan.polymarket.data_api import parse_trade_row

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "data_api"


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
    # Every stored row counts: the taker row and the maker row of the fill.
    assert one(conn, "SELECT CAST(day AS text), n_rows, shares FROM market_daily") == (
        "2026-12-17",
        2,
        Decimal("20"),
    )


def test_second_store_of_same_batch_changes_nothing(conn):
    rows = [make_trade_row(proxy_wallet=W1), make_trade_row(proxy_wallet=W2, side="SELL")]
    store_batch(conn, rows)
    stats = store_batch(conn, rows)
    assert (stats.inserted, stats.paired_tx, stats.mixed_tx) == (0, 0, 0)
    assert _count(conn, "trades") == 2
    assert conn.execute(text("SELECT sum(n_fills) FROM wallet_token_stats")).scalar_one() == 2
    assert conn.execute(text("SELECT sum(n_fills) FROM pair_daily")).scalar_one() == 1
    assert all_rows(conn, "SELECT n_rows, shares FROM market_daily") == [(2, Decimal("20"))]


def test_market_daily_has_one_row_per_market_and_utc_day(conn):
    day = 86_400
    rows = [
        make_trade_row(
            proxy_wallet=w,
            side=side,
            condition_id=c,
            token_id=token,
            size=size,
            timestamp=1_797_500_000 + offset,
            transaction_hash=tx_hash,
        )
        for c, token, size, offset, tx_hash in (
            (C1, "1", Decimal("10"), 0, TX0),
            (C1, "2", Decimal("2.5"), 60, TX1),  # the other token of the same market
            (C1, "1", Decimal("4"), day, TX2),
            (C2, "3", Decimal("7"), 0, "0x" + "9" * 64),
        )
        for w, side in ((W1, "BUY"), (W2, "SELL"))
    ]
    store_batch(conn, rows)
    assert all_rows(
        conn,
        "SELECT CAST(d.day AS text), m.condition_id, d.n_rows, d.shares FROM market_daily d "
        "JOIN markets m ON m.id = d.market_id ORDER BY 1, 2",
    ) == [
        ("2026-12-17", C1, 4, Decimal("25.0")),
        ("2026-12-17", C2, 2, Decimal("14")),
        ("2026-12-18", C1, 2, Decimal("8")),
    ]
    # The aggregate equals the trades it was built from.
    assert one(conn, "SELECT sum(n_rows), sum(shares) FROM market_daily") == one(
        conn, "SELECT count(*), sum(size) FROM trades"
    )


def test_market_daily_counts_only_rows_inserted_now(conn):
    # A transaction seen in two parts ("mixed"): each row is counted once.
    taker = make_trade_row(proxy_wallet=W1, size=Decimal("10"))
    maker = make_trade_row(proxy_wallet=W2, side="SELL", size=Decimal("10"))
    store_batch(conn, [taker])
    assert store_batch(conn, [taker, maker]).mixed_tx == 1
    assert all_rows(conn, "SELECT n_rows, shares FROM market_daily") == [(2, Decimal("20"))]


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


def test_rows_completing_a_known_transaction_add_stats_once_and_no_pair(conn):
    buy = make_trade_row(proxy_wallet=W1, size=Decimal("10"), price=Decimal("0.3"))
    sell = make_trade_row(proxy_wallet=W2, side="SELL", size=Decimal("10"), price=Decimal("0.3"))
    assert store_batch(conn, [buy]) == BatchStats(rows=1, inserted=1, unpaired_tx=1)
    # Alone, the two rows would form a pair; as a transaction seen before they must not.
    assert store_batch(conn, [buy, sell]) == BatchStats(rows=2, inserted=1, mixed_tx=1)
    assert _count(conn, "pair_daily") == 0
    assert all_rows(
        conn,
        "SELECT w.address, s.buy_shares, s.buy_cash, s.sell_shares, s.sell_cash, s.n_fills "
        "FROM wallet_token_stats s JOIN wallets w ON w.id = s.wallet_id ORDER BY w.address",
    ) == [
        (W1, Decimal("10"), Decimal("3.0"), 0, 0, 1),
        (W2, 0, 0, Decimal("10"), Decimal("3.0"), 1),
    ]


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


def test_older_batch_fills_missing_texts_but_does_not_replace_newer_ones(conn):
    # A backfill stores rows older than what the live loop stored already.
    store_batch(
        conn,
        [
            make_trade_row(
                timestamp=200, name="new", pseudonym="", title="New", slug="new", event_slug=""
            )
        ],
    )
    store_batch(
        conn,
        [
            make_trade_row(
                timestamp=100,
                name="old",
                pseudonym="old-p",
                title="Old",
                slug="old",
                event_slug="old-e",
                transaction_hash=TX2,
            )
        ],
    )
    assert one(conn, "SELECT name, pseudonym FROM wallets") == ("new", "old-p")
    assert one(conn, "SELECT title, slug, event_slug FROM markets") == ("New", "new", "old-e")


def test_batch_as_new_as_the_stored_last_trade_replaces_texts(conn):
    def tx(hash_, text_):
        return make_trade_row(
            timestamp=200,
            transaction_hash=hash_,
            name=text_,
            pseudonym=text_,
            title=text_,
            slug=text_,
            event_slug=text_,
        )

    store_batch(conn, [tx(TX1, "a")])
    store_batch(conn, [tx(TX2, "b")])
    assert one(conn, "SELECT name, pseudonym FROM wallets") == ("b", "b")
    assert one(conn, "SELECT title, slug, event_slug FROM markets") == ("b", "b", "b")


def test_newest_non_empty_text_of_one_batch_wins(conn):
    rows = [
        make_trade_row(timestamp=300, transaction_hash=TX0, outcome=""),
        make_trade_row(timestamp=200, transaction_hash=TX1, name="b", title="B", outcome="No"),
        make_trade_row(timestamp=100, transaction_hash=TX2, name="a", title="A", outcome="Yes"),
    ]
    store_batch(conn, rows)
    assert one(conn, "SELECT name FROM wallets") == ("b",)
    assert one(conn, "SELECT title FROM markets") == ("B",)
    assert one(conn, "SELECT outcome FROM tokens") == ("No",)


def test_empty_texts_are_stored_as_null(conn):
    store_batch(conn, [make_trade_row(outcome="", title="")])
    assert one(conn, "SELECT name, pseudonym FROM wallets") == (None, None)
    assert one(conn, "SELECT title, slug, event_slug FROM markets") == (None, None, None)
    assert one(conn, "SELECT outcome FROM tokens") == (None,)


def test_batch_stats_add():
    a = BatchStats(rows=1, inserted=2, paired_tx=3, unpaired_tx=4, mixed_tx=5)
    assert a + a == BatchStats(rows=2, inserted=4, paired_tx=6, unpaired_tx=8, mixed_tx=10)


def test_many_rows_of_the_same_keys_in_one_batch(conn):
    # 200 transactions between the same two wallets on one token: every upsert statement
    # meets each of its keys many times and must still touch each row once.
    rows = []
    for n in range(200):
        tx_hash = "0x" + f"{n:064x}"
        ts = 1_797_500_000 + n % 7
        rows.append(make_trade_row(proxy_wallet=W1, transaction_hash=tx_hash, timestamp=ts))
        rows.append(
            make_trade_row(proxy_wallet=W2, side="SELL", transaction_hash=tx_hash, timestamp=ts)
        )
    stats = store_batch(conn, rows)
    assert stats == BatchStats(rows=400, inserted=400, paired_tx=200)
    assert (_count(conn, "wallets"), _count(conn, "markets"), _count(conn, "tokens")) == (2, 1, 1)
    assert all_rows(
        conn,
        "SELECT buy_shares, buy_cash, sell_shares, sell_cash, n_fills "
        "FROM wallet_token_stats s JOIN wallets w ON w.id = s.wallet_id ORDER BY w.address",
    ) == [(Decimal("2000"), Decimal("1000.0"), 0, 0, 200), (0, 0, 2000, Decimal("1000.0"), 200)]
    assert all_rows(conn, "SELECT n_fills, shares, cash_usd FROM pair_daily") == [
        (200, Decimal("2000"), Decimal("1000.0"))
    ]


def test_session_time_zone_does_not_move_days_or_months(conn):
    conn.execute(text("SET LOCAL TIME ZONE 'Pacific/Kiritimati'"))  # UTC+14
    dec_31 = 1_798_761_599  # 2026-12-31 23:59:59 UTC
    rows = [
        make_trade_row(proxy_wallet=w, side=side, timestamp=ts, transaction_hash=tx_hash)
        for ts, tx_hash in ((dec_31, TX1), (dec_31 + 1, TX2))
        for w, side in ((W1, "BUY"), (W2, "SELL"))
    ]
    assert store_batch(conn, rows).paired_tx == 2
    assert _count(conn, "trades_y2026m12") == 2 and _count(conn, "trades_y2027m01") == 2
    assert all_rows(conn, "SELECT CAST(day AS text) FROM pair_daily_y2026m12") == [("2026-12-31",)]
    assert all_rows(conn, "SELECT CAST(day AS text) FROM pair_daily_y2027m01") == [("2027-01-01",)]
    assert all_rows(conn, "SELECT CAST(day AS text) FROM market_daily ORDER BY 1") == [
        ("2026-12-31",),
        ("2027-01-01",),
    ]


def _identity(r):
    return (r.transaction_hash, r.proxy_wallet, r.token_id, r.side, r.price, r.size)


class Reference:
    """What the tables must hold after each batch (spec 7.1), in plain Python.

    Shares nothing with the code under test: no `key_trades`, no `pair_transaction`, no SQL.
    """

    def __init__(self):
        self.keys = set()
        self.trades = Counter()
        self.stats = {}
        self.pairs = {}
        self.wallet_times = {}
        self.market_last = {}

    @staticmethod
    def _pairs(rows):
        if len(rows) < 2:
            return None
        if len(rows) == 2:
            others = [max(rows, key=lambda r: (r.proxy_wallet, r.token_id))]
            taker = rows[1 - rows.index(others[0])]
        else:
            total = sum(r.size for r in rows)
            bound = Decimal("0.01") * (len(rows) - 1)
            takers = [i for i, r in enumerate(rows) if 0 <= r.size - (total - r.size) <= bound]
            if len(takers) != 1:
                return None
            taker = rows[takers[0]]
            others = [r for i, r in enumerate(rows) if i != takers[0]]
        return [(frozenset((taker.proxy_wallet, o.proxy_wallet)), o) for o in others]

    def store(self, rows) -> BatchStats:
        counts = BatchStats(rows=len(rows))
        by_tx = defaultdict(list)
        for r in rows:
            by_tx[r.transaction_hash].append(r)
            first, last = self.wallet_times.get(r.proxy_wallet, (r.timestamp, r.timestamp))
            self.wallet_times[r.proxy_wallet] = (min(first, r.timestamp), max(last, r.timestamp))
            self.market_last[r.condition_id] = max(
                self.market_last.get(r.condition_id, 0), r.timestamp
            )
        for tx_rows in by_tx.values():
            seen = Counter()
            new = []
            for r in tx_rows:
                seen[_identity(r)] += 1
                key = (_identity(r), seen[_identity(r)])
                if key not in self.keys:
                    self.keys.add(key)
                    new.append(r)
            for r in new:
                self.trades[(*_identity(r), r.timestamp, r.size * r.price)] += 1
                s = self.stats.setdefault(
                    (r.proxy_wallet, r.token_id), [0, 0, 0, 0, 0, r.timestamp, r.timestamp]
                )
                offset = 0 if r.side == "BUY" else 2
                s[offset] += r.size
                s[offset + 1] += r.size * r.price
                s[4] += 1
                s[5], s[6] = min(s[5], r.timestamp), max(s[6], r.timestamp)
            counts.inserted += len(new)
            if not new:
                continue
            if len(new) < len(tx_rows):
                counts.mixed_tx += 1
                continue
            pairs = self._pairs(tx_rows)
            if pairs is None:
                counts.unpaired_tx += 1
                continue
            counts.paired_tx += 1
            day = date(1970, 1, 1) + timedelta(days=tx_rows[0].timestamp // 86400)
            for wallets, other in pairs:
                p = self.pairs.setdefault((day, wallets, other.condition_id), [0, 0, 0])
                p[0] += 1
                p[1] += other.size
                p[2] += other.size * other.price
        return counts


def _store_and_compare(conn, batches):
    """Store `batches` one by one; counts and tables must equal the reference after each."""
    reference = Reference()
    with localcontext() as ctx:
        ctx.prec = 100  # exact sums, as NUMERIC gives them
        for batch in batches:
            assert store_batch(conn, batch) == reference.store(batch)
            _compare(conn, reference)
    return reference


def _compare(conn, reference):
    epoch = "CAST(extract(epoch FROM {}) AS bigint)"
    trades = Counter(
        all_rows(
            conn,
            "SELECT '0x' || encode(t.tx_hash, 'hex'), w.address, CAST(k.token_id AS text), "
            "CASE t.side WHEN 1 THEN 'BUY' WHEN -1 THEN 'SELL' END, t.price, t.size, "
            f"{epoch.format('t.ts')}, t.cash_usd "
            "FROM trades t JOIN wallets w ON w.id = t.wallet_id JOIN tokens k ON k.id = t.token_id",
        )
    )
    assert trades == reference.trades
    stats = {
        (address, token): rest
        for address, token, *rest in all_rows(
            conn,
            "SELECT w.address, CAST(k.token_id AS text), s.buy_shares, s.buy_cash, s.sell_shares, "
            f"s.sell_cash, s.n_fills, {epoch.format('s.first_ts')}, {epoch.format('s.last_ts')} "
            "FROM wallet_token_stats s "
            "JOIN wallets w ON w.id = s.wallet_id JOIN tokens k ON k.id = s.token_id",
        )
    }
    assert stats == reference.stats
    pairs = {}
    for day, lo_id, hi_id, lo, hi, condition_id, *rest in all_rows(
        conn,
        "SELECT p.day, p.wallet_lo, p.wallet_hi, lo.address, hi.address, m.condition_id, "
        "p.n_fills, p.shares, p.cash_usd FROM pair_daily p "
        "JOIN wallets lo ON lo.id = p.wallet_lo JOIN wallets hi ON hi.id = p.wallet_hi "
        "JOIN markets m ON m.id = p.market_id",
    ):
        assert lo_id <= hi_id
        assert (day, frozenset((lo, hi)), condition_id) not in pairs
        pairs[(day, frozenset((lo, hi)), condition_id)] = rest
    assert pairs == reference.pairs
    assert reference.wallet_times == {
        address: (first, last)
        for address, first, last in all_rows(
            conn,
            f"SELECT address, {epoch.format('first_trade_ts')}, {epoch.format('last_trade_ts')} "
            "FROM wallets",
        )
    }
    assert reference.market_last == dict(
        all_rows(conn, f"SELECT condition_id, {epoch.format('last_trade_ts')} FROM markets")
    )


def _by_transaction(rows, rng, size):
    """`rows` as batches of `size` whole transactions, in random order."""
    by_tx = defaultdict(list)
    for r in rows:
        by_tx[r.transaction_hash].append(r)
    transactions = list(by_tx.values())
    rng.shuffle(transactions)
    return [
        [r for tx in transactions[i : i + size] for r in tx]
        for i in range(0, len(transactions), size)
    ]


def _assert_storing_again_changes_nothing(conn, rows, batches):
    before = all_rows(conn, "SELECT * FROM wallet_token_stats ORDER BY wallet_id, token_id")
    pairs_before = all_rows(conn, "SELECT * FROM pair_daily ORDER BY 1, 2, 3, 4")
    n_trades = _count(conn, "trades")
    for batch in batches:
        assert store_batch(conn, batch) == BatchStats(rows=len(batch))
    assert all_rows(conn, "SELECT * FROM wallet_token_stats ORDER BY wallet_id, token_id") == before
    assert all_rows(conn, "SELECT * FROM pair_daily ORDER BY 1, 2, 3, 4") == pairs_before
    assert _count(conn, "trades") == n_trades == len(rows)


def _recorded_rows():
    rows = []
    for name in ("trades_page_1.json", "trades_page_2.json"):
        body = json.loads((FIXTURES / name).read_text(), parse_float=Decimal)
        rows += [parse_trade_row(raw) for raw in body["data"]]
    return rows


def test_recorded_pages_equal_the_reference(conn):
    rows = _recorded_rows()
    reference = _store_and_compare(conn, [rows])
    assert len(reference.keys) == len(rows) == 100 and reference.pairs
    _assert_storing_again_changes_nothing(conn, rows, _by_transaction(rows, random.Random(1), 4))


def _random_rows(rng, n_tx=250):
    """Transactions of every kind over three month boundaries, twelve wallets, four markets."""
    wallets = ["0x" + f"{rng.getrandbits(160):040x}" for _ in range(12)]
    tokens = [(str(10**77 + n), "0x" + f"{0xC0 + n // 2:064x}", n % 2) for n in range(8)]
    anchors = [
        1_793_491_200,
        1_796_083_200,
        1_797_500_000,
        1_798_761_600,
    ]  # Nov 1, Dec 1, .., Jan 1

    def amount():
        scale = rng.choice([0, 2, 6])
        return Decimal(rng.randrange(1, 5_000_000)) / 10**scale

    def price():
        scale = rng.choice([2, 4, 10])
        return Decimal(rng.randrange(1, 10**scale)) / 10**scale

    rows = []
    for n in range(n_tx):
        ts = rng.choice(anchors) + rng.randrange(-3, 3)
        kind = rng.choice(["single", "two", "self", "multi", "multi", "no_taker"])

        def row(wallet, size, side=None, ts=ts, tx_hash="0x" + f"{n + 1:064x}"):
            token_id, condition_id, outcome_index = rng.choice(tokens)
            return make_trade_row(
                proxy_wallet=wallet,
                side=side or rng.choice(["BUY", "SELL"]),
                token_id=token_id,
                condition_id=condition_id,
                outcome_index=outcome_index,
                size=size,
                price=price(),
                timestamp=ts,
                transaction_hash=tx_hash,
            )

        if kind == "single":
            rows.append(row(rng.choice(wallets), amount()))
        elif kind == "two":
            size = amount()
            rows += [row(w, size) for w in rng.sample(wallets, 2)]
        elif kind == "self":
            buy = row(rng.choice(wallets), amount(), "BUY")
            rows += [buy, make_trade_row(**{**_fields(buy), "side": "SELL"})]
        elif kind == "no_taker":
            size = amount()
            rows += [row(rng.choice(wallets), size) for _ in range(3)]
        else:
            makers = [row(rng.choice(wallets), amount()) for _ in range(rng.randrange(2, 6))]
            if rng.random() < 0.5:
                makers.append(makers[0])  # identical rows in one transaction
            shortfall = Decimal(rng.randrange(0, len(makers) + 1)) / 100
            taker = row(rng.choice(wallets), sum(m.size for m in makers) + shortfall)
            makers.insert(rng.randrange(len(makers) + 1), taker)
            rows += makers
    rng.shuffle(rows)
    return rows


def _fields(row):
    return {name: getattr(row, name) for name in row.__slots__}


def test_random_batch_equals_the_reference(conn):
    rng = random.Random(20261217)
    rows = _random_rows(rng)
    reference = _store_and_compare(conn, [rows])
    assert len({day for day, _, _ in reference.pairs}) >= 6
    assert any(len(wallets) == 1 for _, wallets, _ in reference.pairs)  # self trades
    assert len(reference.keys) == len(rows) > len({_identity(r) for r in rows})
    _assert_storing_again_changes_nothing(conn, rows, _by_transaction(rows, rng, 9))


def test_random_rows_in_small_batches_equal_the_reference(conn):
    # Wallet ids are given in the order of arrival here, not in the order of the addresses.
    rng = random.Random(20261217)
    rows = _random_rows(rng)
    reference = _store_and_compare(conn, _by_transaction(rows, rng, 9))
    whole = Reference()
    with localcontext() as ctx:
        ctx.prec = 100
        whole.store(rows)
    assert (reference.stats, reference.pairs) == (whole.stats, whole.pairs)
    _assert_storing_again_changes_nothing(conn, rows, [rows])


def test_transactions_stored_in_part_first_are_counted_once_and_not_paired(conn):
    # Breaks the caller's contract on purpose: the first batch holds only some rows of every
    # third transaction, as when the feed serves a row late.
    rng = random.Random(7)
    rows = _random_rows(rng, n_tx=120)
    by_tx = _by_transaction(rows, rng, 1)
    partial = [r for tx in by_tx[::3] for r in tx[: len(tx) // 2]]
    reference = _store_and_compare(conn, [partial, rows])
    n_mixed = sum(1 for tx in by_tx[::3] if len(tx) // 2)
    assert n_mixed > 10 and len(reference.keys) == len(rows)
    assert store_batch(conn, rows) == BatchStats(rows=len(rows))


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
