from decimal import Decimal

import pytest
from helpers import (
    TX0,
    TX1,
    TX2,
    TX3,
    TX4,
    TX5,
    W1,
    W2,
    W3,
    T,
    count,
    fetch_all,
    row,
    snapshot,
    truncate_all,
)
from ingest_fakes import FakeSource

from polscan.ingest import walker
from polscan.ingest.walker import HEAD, read_state, run_walk
from polscan.polymarket.http import ApiError


def test_transaction_split_across_pages_is_stored_and_paired_once(engine, clean_db):
    pages = [
        [row(T + 2, TX1, W1), row(T + 1, TX2, W1)],
        [row(T + 1, TX2, W2), row(T, TX3, W1)],
        [row(T - 50, TX4, W1)],
    ]
    result = run_walk(engine, FakeSource(pages), stream="backfill", stop_ts=T)
    assert result.completed and result.pages == 3 and result.top_ts == T + 2
    assert count(engine, "trades") == 4  # TX4 is below stop_ts
    assert fetch_all(engine, "SELECT n_fills FROM pair_daily") == [(1,)]
    assert result.stats.paired_tx == 1 and result.stats.mixed_tx == 0


def test_feed_end_commits_carry(engine, clean_db):
    pages = [[row(T + 1, TX1, W1), row(T, TX2, W1)]]  # single page, no next cursor
    assert run_walk(engine, FakeSource(pages), stream="backfill", stop_ts=0).stats.inserted == 2


def test_empty_page_with_next_cursor_does_not_stop_the_walk(engine, clean_db):
    pages = [[row(T + 1, TX1, W1)], [], [row(T, TX2, W1)]]
    result = run_walk(engine, FakeSource(pages), stream="backfill", stop_ts=0)
    assert result.pages == 3 and result.stats.inserted == 2


def test_one_second_spanning_three_pages_keeps_the_cursor_where_it_began(engine, clean_db):
    pages = [
        [row(T + 2, TX0, W1), row(T + 1, TX1, W1)],
        [row(T + 1, TX1, W2), row(T, TX2, W1)],  # second T begins here (cursor "c1")
        [row(T, TX2, W2)],
        [row(T, TX2, W3), row(T - 1, TX3, W1)],
        [row(T - 99, TX4, W1)],
    ]
    src = FakeSource(pages, fail_on_call=3)  # the fourth request raises
    with pytest.raises(ApiError):
        run_walk(engine, src, stream="backfill", stop_ts=T - 10)
    assert fetch_all(
        engine, "SELECT resume_cursor FROM ingest_state WHERE stream = 'backfill'"
    ) == [("c1",)]
    assert count(engine, "trades") == 3  # TX0 and both TX1 rows; second T is still carried


def test_resume_after_crash_equals_uninterrupted_run(engine, clean_db):
    pages = [
        [row(T + 3, TX1, W1), row(T + 2, TX2, W1)],
        [row(T + 2, TX2, W2), row(T + 1, TX3, W1)],
        [row(T + 1, TX3, W2), row(T, TX4, W1)],
        [row(T - 99, TX5, W1)],
    ]
    with pytest.raises(ApiError):
        run_walk(engine, FakeSource(pages, fail_on_call=2), stream="backfill", stop_ts=T)
    cursor = fetch_all(engine, "SELECT resume_cursor FROM ingest_state")[0][0]
    assert cursor == "c1"
    resumed = run_walk(
        engine, FakeSource(pages), stream="backfill", stop_ts=T, resume_cursor=cursor
    )
    assert resumed.completed and resumed.stats.mixed_tx == 0
    assert fetch_all(engine, "SELECT resume_cursor FROM ingest_state") == [(None,)]
    interrupted = snapshot(engine)  # sorted rows of trades, wallet_token_stats, pair_daily
    truncate_all(engine)
    run_walk(engine, FakeSource(pages), stream="backfill", stop_ts=T)
    assert snapshot(engine) == interrupted


def test_walk_records_stop_ts(engine, clean_db):
    run_walk(engine, FakeSource([[row(T, TX1, W1)]]), stream="backfill", stop_ts=T - 7)
    assert fetch_all(
        engine,
        "SELECT CAST(extract(epoch FROM walk_stop_ts) AS bigint), resume_cursor FROM ingest_state",
    ) == [(T - 7, None)]


class _LoopingSource:
    """Answers every request with the cursor it was asked with."""

    def fetch_trades_page(self, cursor=None):
        from polscan.polymarket.types import TradePage

        return TradePage(rows=[row(T, TX1, W1)], next_cursor="same", request_cursor=cursor)


def test_cursor_that_points_to_itself_raises(engine, clean_db):
    with pytest.raises(RuntimeError):
        run_walk(engine, _LoopingSource(), stream="backfill", stop_ts=0)


TX6, TX7, TX8 = ("0x" + f"{n:02x}" * 32 for n in (0xA6, 0xA7, 0xA8))


def three_rows(ts, tx):
    """A three-row transaction: W1 is the taker (30 = 10 + 20), so it gives two pairs."""
    return [
        row(ts, tx, W1, size=Decimal("30")),
        row(ts, tx, W2, size=Decimal("10")),
        row(ts, tx, W3, size=Decimal("20")),
    ]


# Newest first, as the feed serves it. Second T + 4 holds two transactions, second T is
# the stop timestamp itself, the last two rows are below it.
FEED = [
    row(T + 5, TX0, W1),
    *three_rows(T + 4, TX1),
    row(T + 4, TX2, W2),
    row(T + 4, TX2, W3),
    row(T + 3, TX3, W1),
    row(T + 3, TX3, W2),
    *three_rows(T + 2, TX4),
    row(T + 1, TX5, W3),
    row(T, TX6, W1),
    row(T, TX6, W3),
    row(T - 1, TX7, W1),
    row(T - 50, TX8, W2),
]
STORED_ROWS = 14
PAIRED_TX = 5  # TX1, TX2, TX3, TX4, TX6


def paged(rows, size, empty_before=()):
    """`rows` in pages of `size`, with an empty page before each page index in `empty_before`."""
    pages = [rows[i : i + size] for i in range(0, len(rows), size)]
    for index in sorted(empty_before, reverse=True):
        pages.insert(index, [])
    return pages


def stored_cursor(engine):
    with engine.connect() as c:
        state = read_state(c, "backfill")
    return None if state is None else state.resume_cursor


def reference(engine, pages):
    """Tables after an uninterrupted walk of `pages` (emptied again), and its request count."""
    result = run_walk(engine, FakeSource(pages), stream="backfill", stop_ts=T)
    assert result.stats.inserted == STORED_ROWS and result.stats.paired_tx == PAIRED_TX
    assert result.stats.mixed_tx == 0
    expected = snapshot(engine)
    truncate_all(engine)
    return expected, result.pages


def test_second_spanning_three_pages_is_stored_complete_and_paired_once(engine, clean_db):
    a, b, c = three_rows(T + 1, TX1)
    pages = [
        [row(T + 2, TX0, W1), a],
        [b],  # a page that consists of one second: nothing new can be committed
        [c, row(T, TX2, W1)],
        [row(T - 50, TX3, W1)],
    ]
    result = run_walk(engine, FakeSource(pages), stream="backfill", stop_ts=T)
    assert result.stats.inserted == 5 and result.stats.paired_tx == 1
    assert result.stats.mixed_tx == 0
    split = snapshot(engine)
    assert fetch_all(engine, "SELECT n_fills FROM pair_daily ORDER BY wallet_hi") == [(1,), (1,)]
    truncate_all(engine)
    run_walk(
        engine, FakeSource([[r for page in pages for r in page]]), stream="backfill", stop_ts=T
    )
    assert snapshot(engine) == split


def test_page_of_a_single_second_commits_nothing_and_keeps_the_cursor(engine, clean_db):
    a, b, c = three_rows(T + 1, TX1)
    pages = [[row(T + 2, TX0, W1)], [a, b], [c], [row(T, TX2, W1)], [row(T - 50, TX3, W1)]]
    with pytest.raises(ApiError):
        run_walk(engine, FakeSource(pages, fail_on_call=3), stream="backfill", stop_ts=T)
    assert count(engine, "trades") == 1  # TX0; second T + 1 is carried over two pages
    assert stored_cursor(engine) == "c1"
    resumed = run_walk(engine, FakeSource(pages), stream="backfill", stop_ts=T, resume_cursor="c1")
    assert resumed.stats.inserted == 4 and resumed.stats.paired_tx == 1
    assert resumed.stats.mixed_tx == 0


def test_empty_page_inside_a_split_transaction_keeps_the_carry(engine, clean_db):
    a, b, c = three_rows(T + 1, TX1)
    pages = [[row(T + 2, TX0, W1), a], [], [b], [], [c, row(T, TX2, W1)], [row(T - 50, TX3, W1)]]
    src = FakeSource(pages, fail_on_call=4)
    with pytest.raises(ApiError):
        run_walk(engine, src, stream="backfill", stop_ts=T)
    assert count(engine, "trades") == 1 and stored_cursor(engine) == HEAD
    result = run_walk(engine, FakeSource(pages), stream="backfill", stop_ts=T)
    assert result.pages == 6 and result.stats.inserted == 4
    assert result.stats.paired_tx == 1 and result.stats.mixed_tx == 0


def test_walk_stopped_while_head_rows_are_carried_stores_the_head_marker(engine, clean_db):
    pages = [[row(T + 1, TX1, W1), row(T, TX2, W1)], [row(T, TX2, W2)], [row(T - 50, TX3, W1)]]
    with pytest.raises(ApiError):
        run_walk(engine, FakeSource(pages, fail_on_call=1), stream="backfill", stop_ts=T)
    # NULL would say that no walk is unfinished; the empty string cannot be a real cursor
    assert HEAD == "" and stored_cursor(engine) == HEAD
    src = FakeSource(pages)
    result = run_walk(engine, src, stream="backfill", stop_ts=T, resume_cursor=HEAD)
    assert src.calls == [None, "c1", "c2"] and result.stats.paired_tx == 1
    assert stored_cursor(engine) is None


def walk_with_crashes(engine, pages, source_for):
    """Walk `source_for(attempt)` until a walk completes; return the number of attempts.

    Every attempt continues from the stored cursor, like a restarted backfill.
    """
    for attempt in range(len(pages) + 2):
        try:
            run_walk(
                engine,
                source_for(attempt),
                stream="backfill",
                stop_ts=T,
                resume_cursor=stored_cursor(engine),
            )
        except (ApiError, RuntimeError) as exc:
            assert str(exc) in ("500 -: fake", "killed inside the page transaction")
            continue
        return attempt + 1
    raise AssertionError("the walk never completed")


# Pages of one row make every page a single second and spread second T + 4 over five
# pages; the empty pages 2 and 3 lie inside transaction TX1.
@pytest.mark.parametrize(("size", "empty_before"), [(1, (2, 3, 9)), (3, ())])
def test_kill_between_pages_at_every_page_equals_uninterrupted_run(
    engine, clean_db, size, empty_before
):
    pages = paged(FEED, size, empty_before)
    expected, requests = reference(engine, pages)
    for kill_at in range(requests):
        sources = [FakeSource(pages, fail_on_call=kill_at), FakeSource(pages)]
        attempts = walk_with_crashes(engine, pages, lambda attempt, s=sources: s[min(attempt, 1)])
        assert attempts == 2
        assert snapshot(engine) == expected, f"killed at request {kill_at}"
        assert stored_cursor(engine) is None
        truncate_all(engine)


@pytest.mark.parametrize(("size", "empty_before"), [(2, (1,))])
def test_kill_inside_a_page_transaction_equals_uninterrupted_run(
    engine, clean_db, monkeypatch, size, empty_before
):
    pages = paged(FEED, size, empty_before)
    expected, requests = reference(engine, pages)
    real_store_batch = walker.store_batch
    for kill_at in range(requests):
        calls = []

        def store_then_die(conn, rows, kill_at=kill_at, calls=calls):
            stats = real_store_batch(conn, rows)
            calls.append(len(rows))
            if len(calls) == kill_at + 1:
                # rows and aggregates of this page are written but not committed
                raise RuntimeError("killed inside the page transaction")
            return stats

        monkeypatch.setattr(walker, "store_batch", store_then_die)
        assert walk_with_crashes(engine, pages, lambda attempt: FakeSource(pages)) == 2
        assert snapshot(engine) == expected, f"killed in page transaction {kill_at}"
        assert stored_cursor(engine) is None
        truncate_all(engine)


def test_rows_and_state_of_a_page_are_one_transaction(engine, clean_db, monkeypatch):
    pages = [[row(T + 2, TX0, W1), row(T + 1, TX1, W1)], [row(T - 50, TX2, W1)]]

    def failing_write_state(conn, stream, **cols):
        raise RuntimeError("state row cannot be written")

    monkeypatch.setattr(walker, "write_state", failing_write_state)
    with pytest.raises(RuntimeError):
        run_walk(engine, FakeSource(pages), stream="backfill", stop_ts=T)
    assert count(engine, "trades") == 0 and count(engine, "wallet_token_stats") == 0
    assert count(engine, "wallets") == 0 and count(engine, "ingest_state") == 0
