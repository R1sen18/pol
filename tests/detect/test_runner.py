import signal
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from factories import add_job_run, add_pair_daily, add_wallet
from helpers import MIN, fetch_all
from typer.testing import CliRunner

from polscan import cli
from polscan.cli import app
from polscan.config import Settings, get_settings
from polscan.detect import runner
from polscan.detect.config import DetectSettings
from polscan.detect.runner import run_detect_loop, run_detect_once
from polscan.detect.signals import DetectorResult, SignalCounts

CFG = DetectSettings(_env_file=None)
NOON = datetime(2026, 12, 16, 12, tzinfo=UTC)
MIDNIGHT = datetime(2026, 12, 17, tzinfo=UTC)


def ok_jobs(engine) -> list[str]:
    return [j for (j,) in fetch_all(engine, "SELECT job FROM job_runs WHERE ok ORDER BY id")]


def self_trade(engine, day: date, cash: str = "20000") -> int:
    with engine.begin() as conn:
        w = add_wallet(conn)
        add_pair_daily(conn, day=day, wallet_lo=w, wallet_hi=w, n_fills=3, cash_usd=Decimal(cash))
    return w


def test_detect_schedule(engine, clean_db):
    run_detect_once(engine, CFG, NOON)
    run_detect_once(engine, CFG, NOON + 5 * MIN)
    assert ok_jobs(engine) == ["detect_insider", "detect_skill", "detect_wash", "detect_insider"]
    assert fetch_all(engine, "SELECT DISTINCT started_at FROM job_runs ORDER BY 1") == [
        (NOON,),
        (NOON + 5 * MIN,),
    ]


def test_detector_stats_are_recorded(engine, clean_db):
    results = run_detect_once(engine, CFG, NOON)
    assert set(results) == {"insider", "skill", "wash"}
    assert fetch_all(engine, "SELECT stats FROM job_runs WHERE job = 'detect_skill'") == [
        ({"candidates": 0, "evaluated": 0, "waiting": 0, "created": 0, "updated": 0, "deleted": 0},)
    ]


def test_insider_since_comes_from_last_successful_run(engine, clean_db, monkeypatch):
    seen = []

    def fake_insider(conn, cfg, now, since):
        seen.append(since)
        return DetectorResult()

    monkeypatch.setattr(runner, "run_insider", fake_insider)
    run_detect_once(engine, CFG, NOON)
    with engine.begin() as conn:  # a failed run later on does not move the start
        add_job_run(conn, "detect_insider", started_at=NOON + MIN, ok=False)
    run_detect_once(engine, CFG, NOON + 5 * MIN)
    run_detect_once(engine, CFG, NOON + 10 * MIN, full=True)
    assert seen == [None, NOON - 10 * MIN, None]


def test_skill_runs_again_after_its_interval(engine, clean_db):
    interval = timedelta(seconds=CFG.skill_interval_seconds)
    for now in (NOON, NOON + interval - MIN, NOON + interval):
        run_detect_once(engine, CFG, now)
    assert fetch_all(
        engine, "SELECT started_at FROM job_runs WHERE job = 'detect_skill' ORDER BY id"
    ) == [(NOON,), (NOON + interval,)]


def test_failed_skill_run_is_repeated_at_the_next_pass(engine, clean_db, monkeypatch):
    def broken(conn, cfg, now):
        raise RuntimeError("broken")

    monkeypatch.setattr(runner, "run_skill", broken)
    results = run_detect_once(engine, CFG, NOON)
    assert set(results) == {"insider", "wash"}
    monkeypatch.undo()
    run_detect_once(engine, CFG, NOON + 5 * MIN)
    assert fetch_all(
        engine, "SELECT ok, error FROM job_runs WHERE job = 'detect_skill' ORDER BY id"
    ) == [(False, "broken"), (True, None)]


def test_wash_runs_again_after_midnight(engine, clean_db, monkeypatch):
    days = []

    def fake_wash(conn, cfg, day, now):
        days.append(day)
        return DetectorResult(candidates=1, evaluated=1, signals=SignalCounts(created=1))

    monkeypatch.setattr(runner, "run_wash", fake_wash)
    run_detect_once(engine, CFG, NOON)
    run_detect_once(engine, CFG, MIDNIGHT + 15 * MIN)
    run_detect_once(engine, CFG, MIDNIGHT + 20 * MIN)
    assert days == [date(2026, 12, 14), date(2026, 12, 15), date(2026, 12, 15), date(2026, 12, 16)]
    # the two days of one run are summed into the job's stats
    assert fetch_all(
        engine, "SELECT stats->>'created' FROM job_runs WHERE job = 'detect_wash' ORDER BY id"
    ) == [("2",), ("2",)]


def test_wash_does_not_run_before_ten_past_midnight(engine, clean_db):
    run_detect_once(engine, CFG, MIDNIGHT + 9 * MIN)
    run_detect_once(engine, CFG, MIDNIGHT + 10 * MIN)
    assert ok_jobs(engine) == ["detect_insider", "detect_skill", "detect_insider", "detect_wash"]


def test_wash_finds_the_self_trades_of_the_two_previous_days(engine, clean_db):
    for day in (date(2026, 12, 13), date(2026, 12, 14), date(2026, 12, 15), date(2026, 12, 16)):
        self_trade(engine, day)
    run_detect_once(engine, CFG, NOON)
    assert fetch_all(engine, "SELECT window_day FROM signals ORDER BY 1") == [
        (date(2026, 12, 14),),
        (date(2026, 12, 15),),
    ]


def test_full_run_covers_every_day_in_pair_daily(engine, clean_db):
    past = [date(2026, 12, 3), date(2026, 12, 9), date(2026, 12, 15)]
    for day in [*past, NOON.date()]:
        self_trade(engine, day)
    run_detect_once(engine, CFG, NOON, full=True)
    assert fetch_all(engine, "SELECT detector, window_day FROM signals ORDER BY window_day") == [
        ("wash_self", day) for day in past
    ]
    assert fetch_all(
        engine, "SELECT stats->>'candidates' FROM job_runs WHERE job = 'detect_wash'"
    ) == [("3",)]


def test_full_run_on_an_empty_database_records_three_successful_jobs(engine, clean_db):
    results = run_detect_once(engine, CFG, NOON, full=True)
    assert set(results) == {"insider", "skill", "wash"}
    assert all(r.as_stats() == DetectorResult().as_stats() for r in results.values())
    assert ok_jobs(engine) == ["detect_insider", "detect_skill", "detect_wash"]


def test_full_run_ignores_the_skill_interval(engine, clean_db):
    run_detect_once(engine, CFG, NOON)
    run_detect_once(engine, CFG, NOON + MIN, full=True)
    assert [j for j in ok_jobs(engine) if j == "detect_skill"] == ["detect_skill"] * 2


def test_detect_loop_sleeps_the_rest_of_the_interval(engine, clean_db, monkeypatch):
    starts = []

    def flaky_once(engine, cfg, now, *, full=False):
        starts.append(now)
        if len(starts) == 1:
            raise RuntimeError("boom")
        return {}

    monkeypatch.setattr(runner, "run_detect_once", flaky_once)
    ticks = iter([NOON, NOON + 7 * MIN / 60, NOON + MIN, NOON + MIN])
    sleeps = []
    run_detect_loop(engine, CFG, sleep=sleeps.append, clock=lambda: next(ticks), max_cycles=2)
    assert starts == [NOON, NOON + MIN]
    assert sleeps == [CFG.detect_poll_seconds - 7]


def test_interrupt_ends_the_detect_loop_and_is_recorded(engine, clean_db, monkeypatch):
    def stop(conn, cfg, now, since):
        raise KeyboardInterrupt

    monkeypatch.setattr(runner, "run_insider", stop)
    with pytest.raises(KeyboardInterrupt):
        run_detect_loop(engine, CFG, sleep=lambda s: None, clock=lambda: NOON)
    assert fetch_all(engine, "SELECT job, ok, error FROM job_runs") == [
        ("detect_insider", False, "interrupted")
    ]


@pytest.fixture
def cli_env(monkeypatch):
    """Point the CLI at the test database and put the SIGTERM handler back afterwards."""
    monkeypatch.setenv("POLSCAN_DATABASE_URL", Settings().test_database_url)
    get_settings.cache_clear()
    handler = signal.getsignal(signal.SIGTERM)
    yield
    signal.signal(signal.SIGTERM, handler)
    get_settings.cache_clear()


@pytest.mark.parametrize("args, full", [(["--once"], False), (["--once", "--full"], True)])
def test_detect_run_once_cli(cli_env, monkeypatch, args, full):
    calls = []

    def once(engine, cfg, now, *, full=False):
        calls.append((now.tzinfo is not None, full))
        return {}

    monkeypatch.setattr(runner, "run_detect_once", once)
    result = CliRunner().invoke(app, ["detect", "run", *args])
    assert result.exit_code == 0, result.output
    assert calls == [(True, full)]


def test_detect_run_cli_rejects_full_without_once():
    result = CliRunner().invoke(app, ["detect", "run", "--full"])
    assert result.exit_code != 0 and "--once" in result.output


def test_detect_run_cli_ends_with_exit_code_0_when_stopped(cli_env, monkeypatch):
    def stopped(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(runner, "run_detect_loop", stopped)
    result = CliRunner().invoke(app, ["detect", "run"])
    assert result.exit_code == 0, result.output
    assert signal.getsignal(signal.SIGTERM) is cli._raise_keyboard_interrupt
