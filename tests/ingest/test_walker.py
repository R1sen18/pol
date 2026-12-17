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

from polscan.ingest.walker import run_walk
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
