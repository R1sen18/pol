from datetime import date

import pytest
from factories import set_ingest_state
from helpers import TX0, TX1, TX2, TX3, W1, T, count, covered_until, fetch_all, row
from ingest_fakes import FakeSource
from sqlalchemy import text
from typer.testing import CliRunner

from polscan.cli import app
from polscan.config import Settings, get_settings
from polscan.ingest.runner import run_backfill, run_live_cycle, run_live_loop
from polscan.ingest.store import BatchStats
from polscan.ingest.walker import WalkResult, run_walk
from polscan.partitions import ensure_month_partition, list_partitions
from polscan.polymarket.http import ApiError


@pytest.fixture
def settings():
    return Settings(_env_file=None)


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


def test_backfill_cli_mentions_unfinished_walk(engine, clean_db, monkeypatch):
    set_ingest_state(engine, "backfill", resume_cursor="c7", walk_stop_ts=T)
    calls = []

    def fake_backfill(*args, **kwargs):
        calls.append(kwargs)
        return WalkResult(pages=0, stats=BatchStats(), top_ts=None, completed=True)

    monkeypatch.setattr("polscan.ingest.runner.run_backfill", fake_backfill)
    monkeypatch.setenv("POLSCAN_DATABASE_URL", Settings().test_database_url)
    get_settings.cache_clear()
    try:
        result = CliRunner().invoke(app, ["ingest", "backfill", "--days", "2"])
    finally:
        get_settings.cache_clear()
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
