import signal
from datetime import date

import pytest
from factories import set_ingest_state
from helpers import (
    TX0,
    TX1,
    TX2,
    TX3,
    TX4,
    TX5,
    W1,
    W2,
    T,
    count,
    covered_until,
    fetch_all,
    row,
    snapshot,
)
from ingest_fakes import FakeSource
from sqlalchemy import text
from typer.testing import CliRunner

from polscan import cli
from polscan.cli import app
from polscan.config import Settings, get_settings
from polscan.ingest import walker
from polscan.ingest.runner import run_backfill, run_live_cycle, run_live_loop
from polscan.ingest.store import BatchStats
from polscan.ingest.walker import HEAD, WalkResult, run_walk
from polscan.partitions import ensure_month_partition, list_partitions
from polscan.polymarket.http import ApiError, CursorRejected


@pytest.fixture
def settings():
    return Settings(_env_file=None)


@pytest.fixture
def cli_env(monkeypatch):
    """Point the CLI at the test database and put the SIGTERM handler back afterwards."""
    monkeypatch.setenv("POLSCAN_DATABASE_URL", Settings().test_database_url)
    get_settings.cache_clear()
    handler = signal.getsignal(signal.SIGTERM)
    yield
    signal.signal(signal.SIGTERM, handler)
    get_settings.cache_clear()


def test_first_live_cycle_starts_at_now_minus_overlap(engine, clean_db):
    pages = [[row(T - 10, TX1, W1), row(T - 400, TX2, W1)]]
    run_live_cycle(engine, FakeSource(pages), Settings(_env_file=None), now=T)
    assert count(engine, "trades") == 1  # overlap is 300 seconds
    assert covered_until(engine) == T - 10  # newest feed timestamp, not the local clock


def test_failed_first_cycle_keeps_the_start_time_as_watermark(engine, clean_db, settings):
    with pytest.raises(ApiError):
        run_live_cycle(engine, FakeSource([[]], fail_on_call=0), settings, now=T)
    assert covered_until(engine) == T


def test_watermark_advances_only_when_walk_completes(engine, clean_db, settings):
    run_live_cycle(
        engine, FakeSource([[row(T - 5, TX1, W1), row(T - 999, TX0, W1)]]), settings, now=T
    )
    later = [[row(T + 60, TX2, W1), row(T + 50, TX3, W1)], [row(T - 999, TX0, W1)]]
    with pytest.raises(ApiError):
        run_live_cycle(engine, FakeSource(later, fail_on_call=1), settings, now=T + 61)
    assert covered_until(engine) == T - 5
    run_live_cycle(engine, FakeSource(later), settings, now=T + 62)
    assert covered_until(engine) == T + 60 and count(engine, "trades") == 3


def test_empty_feed_keeps_watermark_and_records_no_lag(engine, clean_db, settings):
    set_ingest_state(engine, "live", covered_until=T - 100)
    run_live_cycle(engine, FakeSource([[]]), settings, now=T)
    assert covered_until(engine) == T - 100
    assert fetch_all(engine, "SELECT ok, stats->>'lag_seconds' FROM job_runs") == [(True, None)]


def test_lagging_feed_is_not_skipped(engine, clean_db, settings):
    # first start at T while the feed's newest row is 20 minutes old
    run_live_cycle(
        engine, FakeSource([[row(T - 1200, TX1, W1)], [row(T - 5000, TX0, W1)]]), settings, now=T
    )
    assert covered_until(engine) == T - 1200
    run_live_cycle(
        engine,
        FakeSource([[row(T - 1100, TX2, W1), row(T - 1200, TX1, W1)], [row(T - 5000, TX0, W1)]]),
        settings,
        now=T + 30,
    )
    assert count(engine, "trades") == 2  # TX1 (inside the overlap) and TX2


def test_endless_empty_pages_raise(engine, clean_db):
    with pytest.raises(RuntimeError):
        run_walk(engine, FakeSource([[]] * 40 + [[row(T, TX1, W1)]]), stream="backfill", stop_ts=0)


def test_live_cycle_writes_job_run_with_stats(engine, clean_db, settings):
    retries = iter([4, 6])
    run_live_cycle(
        engine,
        FakeSource([[row(T - 10, TX1, W1)]]),
        settings,
        now=T,
        retry_counter=lambda: next(retries),
    )
    assert fetch_all(engine, "SELECT job, ok, (stats->>'inserted')::int FROM job_runs") == [
        ("ingest_live", True, 1)
    ]
    stats = fetch_all(engine, "SELECT stats FROM job_runs")[0][0]
    assert stats == {
        "pages": 1,
        "rows": 1,
        "inserted": 1,
        "paired_tx": 0,
        "unpaired_tx": 1,
        "mixed_tx": 0,
        "http_retries": 2,
        "lag_seconds": 10,
        "head_unchanged": False,
    }
    started = fetch_all(
        engine, "SELECT CAST(extract(epoch FROM started_at) AS bigint) FROM job_runs"
    )
    assert started == [(T,)]


def test_live_cycle_creates_partitions_for_this_and_next_month(engine, clean_db, settings):
    run_live_cycle(engine, FakeSource([[]]), settings, now=T)  # T is in December 2026
    with engine.connect() as c:
        assert list_partitions(c, "trades") == ["trades_y2026m12", "trades_y2027m01"]
        assert list_partitions(c, "pair_daily") == ["pair_daily_y2026m12", "pair_daily_y2027m01"]


def test_failed_cycle_is_recorded_and_loop_continues(engine, clean_db, settings):
    sleeps = []
    source = FakeSource([[row(T - 10, TX1, W1)]], fail_on_call=0)
    run_live_loop(engine, source, settings, sleep=sleeps.append, clock=lambda: T, max_cycles=2)
    assert fetch_all(engine, "SELECT ok FROM job_runs ORDER BY id") == [(False,), (True,)]
    assert fetch_all(engine, "SELECT error FROM job_runs WHERE NOT ok") == [("500 -: fake",)]
    assert count(engine, "trades") == 1
    assert sleeps == [settings.ingest_poll_seconds]  # no sleep after the last cycle


def test_loop_drops_expired_partitions_once_per_day(engine, clean_db):
    settings = Settings(_env_file=None, retention_months=2)
    with engine.begin() as c:
        ensure_month_partition(c, "trades", date(2026, 9, 1))
        ensure_month_partition(c, "pair_daily", date(2026, 9, 1))
    run_live_loop(
        engine, FakeSource([[]]), settings, sleep=lambda s: None, clock=lambda: T, max_cycles=2
    )
    with engine.connect() as c:
        assert "trades_y2026m09" not in list_partitions(c, "trades")
        assert "pair_daily_y2026m09" not in list_partitions(c, "pair_daily")


def test_loop_keeps_partitions_without_retention(engine, clean_db, settings):
    with engine.begin() as c:
        ensure_month_partition(c, "trades", date(2026, 9, 1))
    run_live_loop(
        engine, FakeSource([[]]), settings, sleep=lambda s: None, clock=lambda: T, max_cycles=1
    )
    with engine.connect() as c:
        assert "trades_y2026m09" in list_partitions(c, "trades")


def test_backfill_walks_from_head_to_now_minus_days(engine, clean_db):
    pages = [[row(T - 10, TX1, W1)], [row(T - 86_000, TX2, W1), row(T - 86_401, TX3, W1)]]
    result = run_backfill(engine, FakeSource(pages), days=1, now=T)
    assert result.completed and count(engine, "trades") == 2
    assert fetch_all(
        engine,
        "SELECT CAST(extract(epoch FROM walk_stop_ts) AS bigint), resume_cursor "
        "FROM ingest_state WHERE stream = 'backfill'",
    ) == [(T - 86_400, None)]
    assert fetch_all(engine, "SELECT job, ok, (stats->>'inserted')::int FROM job_runs") == [
        ("ingest_backfill", True, 2)
    ]


def test_backfill_resume_continues_from_stored_cursor(engine, clean_db):
    pages = [[row(T + 5, TX0, W1)], [row(T + 2, TX1, W1)], [row(T - 5, TX2, W1)]]
    set_ingest_state(engine, "backfill", resume_cursor="c1", walk_stop_ts=T)
    src = FakeSource(pages)
    result = run_backfill(engine, src, days=30, now=T + 999_999, resume=True)
    assert result.completed and src.calls == ["c1", "c2"]
    assert count(engine, "trades") == 1  # TX1; TX0 is above the cursor, TX2 below the stored stop


def test_backfill_restarts_from_head_when_cursor_is_rejected(engine, clean_db):
    # ingest_state('backfill') holds resume_cursor "c1" and walk_stop_ts = T; source rejects "c1"
    pages = [[row(T + 5, TX1, W1), row(T - 5, TX2, W1)]]
    set_ingest_state(engine, "backfill", resume_cursor="c1", walk_stop_ts=T)
    src = FakeSource(pages, reject_cursors={"c1"})
    result = run_backfill(engine, src, days=1, now=T, resume=True)
    assert result.completed and src.calls[:2] == ["c1", None]
    assert fetch_all(
        engine,
        "SELECT extract(epoch from walk_stop_ts)::bigint FROM ingest_state "
        "WHERE stream = 'backfill'",
    ) == [(T,)]
    assert count(engine, "trades") == 1


def test_backfill_resume_without_stored_cursor_is_an_error(engine, clean_db):
    with pytest.raises(ValueError):
        run_backfill(engine, FakeSource([[]]), days=1, now=T, resume=True)
    set_ingest_state(engine, "backfill", resume_cursor=None, walk_stop_ts=T)
    with pytest.raises(ValueError):
        run_backfill(engine, FakeSource([[]]), days=1, now=T, resume=True)


@pytest.mark.parametrize("args", [["--days", "0"], ["--days", "63"], ["--days", "3", "--resume"]])
def test_backfill_cli_rejects_invalid_options(args):
    result = CliRunner().invoke(app, ["ingest", "backfill", *args])
    assert result.exit_code != 0


def test_backfill_cli_mentions_unfinished_walk(engine, clean_db, cli_env, monkeypatch):
    set_ingest_state(engine, "backfill", resume_cursor="c7", walk_stop_ts=T)
    calls = []

    def fake_backfill(*args, **kwargs):
        calls.append(kwargs)
        return WalkResult(pages=0, stats=BatchStats(), top_ts=None, completed=True)

    monkeypatch.setattr("polscan.ingest.runner.run_backfill", fake_backfill)
    result = CliRunner().invoke(app, ["ingest", "backfill", "--days", "2"])
    assert result.exit_code == 0, result.output
    assert "--resume" in result.output
    assert calls == [{"resume": False}]


def test_state_rows_of_streams_are_separate(engine, clean_db, settings):
    set_ingest_state(engine, "backfill", resume_cursor="c3", walk_stop_ts=T - 50)
    run_live_cycle(engine, FakeSource([[row(T - 1, TX1, W1)]]), settings, now=T)
    with engine.connect() as c:
        state = c.execute(
            text("SELECT stream, resume_cursor FROM ingest_state ORDER BY stream")
        ).all()
    assert [tuple(r) for r in state] == [("backfill", "c3"), ("live", None)]


class InterruptingSource(FakeSource):
    """Raises `KeyboardInterrupt` when the page of cursor `stop_at` is requested."""

    def __init__(self, pages, *, stop_at):
        super().__init__(pages)
        self.stop_at = stop_at

    def fetch_trades_page(self, cursor=None):
        if cursor == self.stop_at:
            raise KeyboardInterrupt
        return super().fetch_trades_page(cursor)


def stream_state(engine, stream):
    return fetch_all(
        engine,
        "SELECT CAST(extract(epoch FROM covered_until) AS bigint), "
        "CAST(extract(epoch FROM walk_stop_ts) AS bigint), resume_cursor "
        "FROM ingest_state WHERE stream = :s",
        s=stream,
    )


HEAD_PAGES = [
    [row(T - 5, TX1, W1), row(T - 20, TX2, W1)],
    [row(T - 20, TX2, W2), row(T - 30, TX3, W1)],
    [row(T - 999, TX0, W1)],
]


def test_unchanged_head_ends_the_cycle_after_one_page(engine, clean_db, settings):
    run_live_cycle(engine, FakeSource(HEAD_PAGES), settings, now=T)
    before = snapshot(engine)
    assert count(engine, "trades") == 4 and stream_state(engine, "live") == [(T - 5, T - 300, None)]
    src = FakeSource(HEAD_PAGES)  # the cached head: the same pages 30 seconds later
    result = run_live_cycle(engine, src, settings, now=T + 30)
    assert src.calls == [None]
    assert result.pages == 1 and not result.completed and result.top_ts == T - 5
    assert snapshot(engine) == before
    assert stream_state(engine, "live") == [(T - 5, T - 300, None)]
    ok, stats = fetch_all(engine, "SELECT ok, stats FROM job_runs ORDER BY id")[-1]
    assert ok and stats == {
        "pages": 1,
        "rows": 2,
        "inserted": 0,
        "paired_tx": 0,
        "unpaired_tx": 0,
        "mixed_tx": 0,
        "http_retries": 0,
        "lag_seconds": 35,
        "head_unchanged": True,
    }


def test_older_head_than_the_watermark_is_unchanged_too(engine, clean_db, settings):
    # another cache node may still serve the head of some minutes ago
    run_live_cycle(engine, FakeSource(HEAD_PAGES), settings, now=T)
    src = FakeSource([[row(T - 20, TX2, W1)], [row(T - 20, TX2, W2), row(T - 999, TX0, W1)]])
    run_live_cycle(engine, src, settings, now=T + 30)
    assert src.calls == [None] and covered_until(engine) == T - 5


def test_new_head_is_walked_down_to_the_overlap(engine, clean_db, settings):
    run_live_cycle(engine, FakeSource(HEAD_PAGES), settings, now=T)
    newer = [[row(T + 290, TX4, W2), *HEAD_PAGES[0]], *HEAD_PAGES[1:]]
    src = FakeSource(newer)
    result = run_live_cycle(engine, src, settings, now=T + 300)
    assert src.calls == [None, "c1", "c2"] and result.completed
    assert result.stats.rows == 5 and result.stats.inserted == 1
    assert stream_state(engine, "live") == [(T + 290, T - 305, None)]
    assert fetch_all(engine, "SELECT stats->>'head_unchanged' FROM job_runs ORDER BY id") == [
        ("false",),
        ("false",),
    ]


def test_head_below_the_start_time_is_walked_until_a_walk_has_completed(engine, clean_db, settings):
    # After the first start `covered_until` is the local start time, not the top of a
    # head that a walk has covered: the head is older and must be walked all the same.
    with pytest.raises(ApiError):
        run_live_cycle(engine, FakeSource(HEAD_PAGES, fail_on_call=1), settings, now=T)
    assert count(engine, "trades") == 1  # TX1; the rows of TX2 were still carried
    assert stream_state(engine, "live") == [(T, T - 300, HEAD)]
    src = FakeSource(HEAD_PAGES)  # same head, a new process
    result = run_live_cycle(engine, src, settings, now=T + 30)
    assert src.calls == [None, "c1", "c2"] and result.completed
    assert count(engine, "trades") == 4 and covered_until(engine) == T - 5
    assert fetch_all(engine, "SELECT n_fills FROM pair_daily") == [(1,)]
    src = FakeSource(HEAD_PAGES)
    run_live_cycle(engine, src, settings, now=T + 60)
    assert src.calls == [None]


def test_first_cycle_that_fails_before_any_page_leaves_the_walk_unfinished(
    engine, clean_db, settings
):
    with pytest.raises(ApiError):
        run_live_cycle(engine, FakeSource(HEAD_PAGES, fail_on_call=0), settings, now=T)
    assert stream_state(engine, "live") == [(T, None, HEAD)]
    src = FakeSource(HEAD_PAGES)
    run_live_cycle(engine, src, settings, now=T + 30)
    assert src.calls == [None, "c1", "c2"] and count(engine, "trades") == 4


def test_unfinished_walk_is_repeated_under_a_head_that_is_not_newer(engine, clean_db, settings):
    run_live_cycle(engine, FakeSource(HEAD_PAGES), settings, now=T)
    newer = [[row(T + 60, TX4, W2), row(T + 50, TX5, W1)], *HEAD_PAGES]
    with pytest.raises(ApiError):
        run_live_cycle(engine, FakeSource(newer, fail_on_call=1), settings, now=T + 61)
    # of the new head only the row of T + 60 is stored; the watermark did not move
    assert count(engine, "trades") == 5
    assert stream_state(engine, "live") == [(T - 5, T - 305, HEAD)]
    src = FakeSource(HEAD_PAGES)  # an older head is served: it does not prove coverage
    result = run_live_cycle(engine, src, settings, now=T + 90)
    assert src.calls == [None, "c1", "c2"] and result.completed
    assert stream_state(engine, "live") == [(T - 5, T - 305, None)]
    src = FakeSource(newer)
    run_live_cycle(engine, src, settings, now=T + 120)
    assert src.calls == [None, "c1", "c2", "c3"]
    assert count(engine, "trades") == 6 and covered_until(engine) == T + 60


def test_interrupted_cycle_is_recorded_and_ends_the_loop(engine, clean_db, settings):
    src = InterruptingSource(HEAD_PAGES, stop_at="c1")
    with pytest.raises(KeyboardInterrupt):
        run_live_loop(engine, src, settings, sleep=lambda s: None, clock=lambda: T, max_cycles=3)
    assert fetch_all(engine, "SELECT job, ok, error FROM job_runs") == [
        ("ingest_live", False, "interrupted")
    ]
    assert src.calls == [None] and covered_until(engine) == T


def test_interrupt_inside_a_page_transaction_rolls_the_page_back(
    engine, clean_db, settings, monkeypatch
):
    real_store_batch = walker.store_batch

    def store_then_stop(conn, rows):
        real_store_batch(conn, rows)
        raise KeyboardInterrupt

    monkeypatch.setattr(walker, "store_batch", store_then_stop)
    with pytest.raises(KeyboardInterrupt):
        run_live_cycle(engine, FakeSource(HEAD_PAGES), settings, now=T)
    assert count(engine, "trades") == 0 and count(engine, "wallets") == 0
    assert stream_state(engine, "live") == [(T, None, HEAD)]
    assert fetch_all(engine, "SELECT ok, error FROM job_runs") == [(False, "interrupted")]


def test_rejected_cursor_fails_the_live_cycle_and_the_next_starts_at_the_head(
    engine, clean_db, settings
):
    src = FakeSource(HEAD_PAGES, reject_cursors={"c2"})
    run_live_loop(engine, src, settings, sleep=lambda s: None, clock=lambda: T, max_cycles=2)
    assert src.calls == [None, "c1", "c2", None, "c1", "c2"]
    assert fetch_all(engine, "SELECT ok FROM job_runs ORDER BY id") == [(False,), (False,)]
    assert count(engine, "trades") == 3 and covered_until(engine) == T  # TX1 and TX2
    src.reject_cursors.clear()
    run_live_loop(engine, src, settings, sleep=lambda s: None, clock=lambda: T, max_cycles=1)
    assert count(engine, "trades") == 4 and covered_until(engine) == T - 5


BACKFILL_PAGES = [
    [row(T - 10, TX1, W1), row(T - 20, TX2, W1)],
    [row(T - 20, TX2, W2), row(T - 30, TX3, W1)],
    [row(T - 90_000, TX0, W1)],
]


def test_interrupted_backfill_is_recorded_and_resumes_from_the_head(engine, clean_db):
    src = InterruptingSource(BACKFILL_PAGES, stop_at="c1")
    with pytest.raises(KeyboardInterrupt):
        run_backfill(engine, src, days=1, now=T)
    assert fetch_all(engine, "SELECT job, ok, error FROM job_runs") == [
        ("ingest_backfill", False, "interrupted")
    ]
    # stopped while the rows of the first page were still carried
    assert count(engine, "trades") == 1
    assert stream_state(engine, "backfill") == [(None, T - 86_400, HEAD)]
    src = FakeSource(BACKFILL_PAGES)
    result = run_backfill(engine, src, days=30, now=T + 5000, resume=True)
    assert src.calls == [None, "c1", "c2"] and result.completed
    assert count(engine, "trades") == 4
    assert fetch_all(engine, "SELECT n_fills FROM pair_daily") == [(1,)]
    assert stream_state(engine, "backfill") == [(None, T - 86_400, None)]
    assert fetch_all(engine, "SELECT ok, stats->>'resumed' FROM job_runs ORDER BY id") == [
        (False, None),
        (True, "true"),
    ]


def test_backfill_stopped_before_its_first_page_is_resumable_with_its_own_stop(engine, clean_db):
    set_ingest_state(engine, "backfill", resume_cursor="c9", walk_stop_ts=T - 999_999)  # older walk
    with pytest.raises(KeyboardInterrupt):
        run_backfill(engine, InterruptingSource(BACKFILL_PAGES, stop_at=None), days=1, now=T)
    assert stream_state(engine, "backfill") == [(None, T - 86_400, HEAD)]
    src = FakeSource(BACKFILL_PAGES)
    assert run_backfill(engine, src, days=1, now=T, resume=True).completed
    assert src.calls == [None, "c1", "c2"] and count(engine, "trades") == 4


def test_backfill_gives_up_when_the_restarted_walk_is_rejected_too(engine, clean_db):
    set_ingest_state(engine, "backfill", resume_cursor="c2", walk_stop_ts=T - 86_400)
    src = FakeSource(BACKFILL_PAGES, reject_cursors={"c2"})
    with pytest.raises(CursorRejected):
        run_backfill(engine, src, days=1, now=T, resume=True)
    assert src.calls == ["c2", None, "c1", "c2"]  # one restart from the head, no loop
    assert fetch_all(engine, "SELECT ok FROM job_runs") == [(False,)]
    # the pages above the rejected cursor are stored and the walk stays resumable
    assert count(engine, "trades") == 3
    assert stream_state(engine, "backfill") == [(None, T - 86_400, "c1")]


def test_backfill_restart_that_fails_at_once_stays_resumable(engine, clean_db):
    set_ingest_state(engine, "backfill", resume_cursor="c1", walk_stop_ts=T - 86_400)
    src = FakeSource(BACKFILL_PAGES, fail_on_call=1, reject_cursors={"c1"})
    with pytest.raises(ApiError):
        run_backfill(engine, src, days=1, now=T, resume=True)
    assert src.calls == ["c1", None]
    assert stream_state(engine, "backfill") == [(None, T - 86_400, HEAD)]


def raise_keyboard_interrupt(*args, **kwargs):
    raise KeyboardInterrupt


def test_sigterm_is_turned_into_keyboard_interrupt(cli_env):
    cli._stop_on_sigterm()
    with pytest.raises(KeyboardInterrupt):
        signal.raise_signal(signal.SIGTERM)


def test_ingest_run_cli_ends_with_exit_code_0_when_stopped(cli_env, monkeypatch):
    monkeypatch.setattr("polscan.ingest.runner.run_live_loop", raise_keyboard_interrupt)
    result = CliRunner().invoke(app, ["ingest", "run"])
    assert result.exit_code == 0, result.output
    assert signal.getsignal(signal.SIGTERM) is cli._raise_keyboard_interrupt


def test_backfill_cli_ends_with_an_error_code_when_stopped(cli_env, monkeypatch):
    monkeypatch.setattr("polscan.ingest.runner.run_backfill", raise_keyboard_interrupt)
    result = CliRunner().invoke(app, ["ingest", "backfill", "--days", "1"])
    assert result.exit_code == 1
    assert "interrupted" in result.output and "--resume" in result.output
    assert signal.getsignal(signal.SIGTERM) is cli._raise_keyboard_interrupt


def test_backfill_cli_resume_without_unfinished_walk_is_a_plain_error(engine, clean_db, cli_env):
    result = CliRunner().invoke(app, ["ingest", "backfill", "--resume"])
    assert result.exit_code == 1 and isinstance(result.exception, SystemExit)
    assert "no unfinished backfill walk is stored" in result.output
    assert count(engine, "job_runs") == 0
