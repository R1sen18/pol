import signal
from datetime import datetime
from decimal import Decimal

import pytest
from enrich_fakes import FakeDataApi, FakeGamma, gm, ti
from factories import add_market, add_token, add_wallet
from helpers import NOW, SEC, W1, W2, fetch_all
from sqlalchemy import text
from typer.testing import CliRunner

from polscan import cli
from polscan.cli import app
from polscan.config import Settings, get_settings
from polscan.detect.config import DetectSettings
from polscan.enrich import EnrichResult, runner
from polscan.enrich.runner import run_enrich_loop, run_enrich_once
from polscan.enrich.wallets import request_wallet_stats
from polscan.polymarket.http import ApiError

CFG = DetectSettings(_env_file=None)


def raise_api_error() -> None:
    raise ApiError(500, None, "fake")


class Ticker:
    """A clock that moves one second per call."""

    def __init__(self, start: datetime = NOW) -> None:
        self.now = start
        self.calls = 0

    def __call__(self) -> datetime:
        value = self.now + self.calls * SEC
        self.calls += 1
        return value


def request_wallets(engine, n: int) -> None:
    with engine.begin() as conn:
        ids = [add_wallet(conn) for _ in range(n)]
        request_wallet_stats(conn, ids, NOW)


def jobs(engine) -> list[tuple]:
    return fetch_all(engine, "SELECT job, ok FROM job_runs ORDER BY id")


def test_enrich_once_runs_three_jobs_and_survives_one_failure(engine, clean_db):
    with engine.begin() as conn:
        add_market(conn)
    failing_gamma = FakeGamma([], {})
    failing_gamma.on_request = raise_api_error
    run_enrich_once(engine, failing_gamma, FakeDataApi(), clock=lambda: NOW)
    assert jobs(engine) == [
        ("enrich_markets", False),
        ("enrich_resolutions", True),
        ("enrich_wallets", True),
    ]
    # the failed step was committed: its market is marked and not asked for again next cycle
    assert fetch_all(engine, "SELECT meta_fetched_at FROM markets") == [(NOW,)]
    assert fetch_all(
        engine,
        "SELECT stats->>'found', stats->>'failed', error FROM job_runs "
        "WHERE job = 'enrich_markets'",
    ) == [("0", "1", "1 batches failed")]
    run_enrich_once(engine, failing_gamma, FakeDataApi(), clock=lambda: NOW)
    assert fetch_all(engine, "SELECT ok FROM job_runs WHERE job = 'enrich_markets'") == [
        (False,),
        (True,),
    ]


def test_enrich_once_returns_the_counts_and_records_them(engine, clean_db):
    request_wallets(engine, 2)
    totals = run_enrich_once(engine, FakeGamma([], {}), FakeDataApi(), clock=lambda: NOW)
    assert totals == {"found": 0, "resolved": 0, "wallets": 2, "failed": 0}
    assert fetch_all(engine, "SELECT job, stats FROM job_runs ORDER BY id") == [
        ("enrich_markets", {"found": 0, "failed": 0}),
        ("enrich_resolutions", {"resolved": 0, "failed": 0}),
        ("enrich_wallets", {"wallets": 2, "failed": 0}),
    ]


def test_each_enrich_call_gets_its_own_clock_value_and_transaction(engine, clean_db):
    with engine.begin() as conn:
        add_market(conn)
    request_wallets(engine, 1)
    clock = Ticker()
    run_enrich_once(engine, FakeGamma([], {}), FakeDataApi(), clock=clock)
    [(meta,)] = fetch_all(engine, "SELECT meta_fetched_at FROM markets")
    [(stats,)] = fetch_all(engine, "SELECT stats_fetched_at FROM wallets")
    starts = [s for (s,) in fetch_all(engine, "SELECT started_at FROM job_runs ORDER BY id")]
    # job start, then the call; the wallet job makes a second call that finds nothing due
    assert starts == [NOW, NOW + 2 * SEC, NOW + 4 * SEC]
    assert (meta, stats) == (NOW + SEC, NOW + 5 * SEC)


def test_failed_wallets_fail_the_job_after_their_marks_are_committed(engine, clean_db):
    with engine.begin() as conn:
        for address in (W1, W2):
            request_wallet_stats(conn, [add_wallet(conn, address=address)], NOW)
    api = FakeDataApi(stats={W1: ApiError(500, None, "fake"), W2: None})
    totals = run_enrich_once(engine, FakeGamma([], {}), api, clock=lambda: NOW)
    assert totals["wallets"] == 1 and totals["failed"] == 1
    assert fetch_all(
        engine, "SELECT ok, stats, error FROM job_runs WHERE job = 'enrich_wallets'"
    ) == [(False, {"wallets": 1, "failed": 1}, "1 wallets failed")]
    assert fetch_all(engine, "SELECT count(*) FROM wallets WHERE stats_fetched_at = :t", t=NOW) == [
        (2,)
    ]


def test_an_exception_from_a_step_is_recorded_and_the_next_steps_run(
    engine, clean_db, monkeypatch, caplog
):
    def database_down(conn, gamma, now, *, limit):
        conn.execute(text("UPDATE markets SET title = 'rolled back'"))
        raise ValueError("database down")

    with engine.begin() as conn:
        add_market(conn, title="kept")
    monkeypatch.setattr(runner, "enrich_markets", database_down)
    run_enrich_once(engine, FakeGamma([], {}), FakeDataApi(), clock=lambda: NOW)
    assert fetch_all(engine, "SELECT job, ok, error FROM job_runs ORDER BY id") == [
        ("enrich_markets", False, "database down"),
        ("enrich_resolutions", True, None),
        ("enrich_wallets", True, None),
    ]
    assert fetch_all(engine, "SELECT title FROM markets") == [("kept",)]
    assert "enrich_markets failed" in caplog.text


def test_wallet_enrichment_runs_in_chunks_of_20(engine, clean_db):
    request_wallets(engine, 45)
    api = FakeDataApi(stats={})
    totals = run_enrich_once(engine, FakeGamma([], {}), api, clock=Ticker())
    assert totals["wallets"] == 45 and len(api.stats_calls) == 45
    # three calls with wallets (20, 20, 5), a fourth finds nothing due; each its own time
    assert fetch_all(engine, "SELECT count(DISTINCT stats_fetched_at) FROM wallets") == [(3,)]
    assert fetch_all(
        engine, "SELECT stats_fetched_at, count(*) FROM wallets GROUP BY 1 ORDER BY 1"
    ) == [(NOW + 5 * SEC, 20), (NOW + 6 * SEC, 20), (NOW + 7 * SEC, 5)]


def test_wallet_enrichment_stops_after_ten_chunks(engine, clean_db):
    request_wallets(engine, 205)
    api = FakeDataApi(stats={})
    totals = run_enrich_once(engine, FakeGamma([], {}), api, clock=lambda: NOW)
    assert totals["wallets"] == 200 and len(api.stats_calls) == 200


def test_wallet_chunks_stop_at_the_first_call_with_nothing_due(engine, clean_db, monkeypatch):
    calls = []

    def fake_enrich_wallets(conn, data_api, now, *, limit):
        calls.append(limit)
        return [EnrichResult(20, 0), EnrichResult(0, 3), EnrichResult(0, 0)][len(calls) - 1]

    monkeypatch.setattr(runner, "enrich_wallets", fake_enrich_wallets)
    totals = run_enrich_once(engine, FakeGamma([], {}), FakeDataApi(), clock=lambda: NOW)
    assert calls == [20, 20, 20]
    assert (totals["wallets"], totals["failed"]) == (20, 3)


def add_markets(engine, n: int) -> list[str]:
    condition_ids = [f"0x{i:064x}" for i in range(1, n + 1)]
    with engine.begin() as conn:
        for condition_id in condition_ids:
            add_market(conn, condition_id=condition_id, last_trade_ts=NOW)
    return condition_ids


def test_market_enrichment_repeats_its_call_within_one_pass(engine, clean_db, monkeypatch):
    monkeypatch.setattr(runner, "MARKETS_PER_CALL", 2)
    condition_ids = add_markets(engine, 5)
    gamma = FakeGamma([gm(c) for c in condition_ids], {})
    totals = run_enrich_once(engine, gamma, FakeDataApi(), clock=Ticker())
    assert totals["found"] == 5
    # three calls with markets (2, 2, 1), each committed with its own time; a fourth finds none
    assert fetch_all(
        engine, "SELECT meta_fetched_at, count(*) FROM markets GROUP BY 1 ORDER BY 1"
    ) == [(NOW + SEC, 2), (NOW + 2 * SEC, 2), (NOW + 3 * SEC, 1)]
    assert [len(call) for call in gamma.market_calls] == [2, 2, 1]
    assert fetch_all(
        engine, "SELECT started_at, stats FROM job_runs WHERE job = 'enrich_markets'"
    ) == [(NOW, {"found": 5, "failed": 0})]


def test_market_enrichment_stops_after_its_calls_per_pass(engine, clean_db, monkeypatch):
    monkeypatch.setattr(runner, "MARKETS_PER_CALL", 1)
    monkeypatch.setattr(runner, "MARKET_CALLS", 2)
    condition_ids = add_markets(engine, 3)
    gamma = FakeGamma([gm(c) for c in condition_ids], {})
    totals = run_enrich_once(engine, gamma, FakeDataApi(), clock=lambda: NOW)
    assert totals["found"] == 2
    assert fetch_all(engine, "SELECT count(meta_fetched_at), count(*) FROM markets") == [(2, 3)]


def test_a_call_that_finds_no_market_ends_the_repetition(engine, clean_db, monkeypatch):
    # Gamma lists none of the first two markets (combo markets): the pass stops there and
    # the next pass goes on with the markets that are left.
    monkeypatch.setattr(runner, "MARKETS_PER_CALL", 2)
    condition_ids = add_markets(engine, 3)
    gamma = FakeGamma([gm(condition_ids[2])], {})
    assert run_enrich_once(engine, gamma, FakeDataApi(), clock=lambda: NOW)["found"] == 0
    assert fetch_all(engine, "SELECT count(meta_fetched_at) FROM markets") == [(2,)]
    assert run_enrich_once(engine, gamma, FakeDataApi(), clock=lambda: NOW)["found"] == 1
    assert fetch_all(engine, "SELECT ok FROM job_runs WHERE job = 'enrich_markets'") == [
        (True,),
        (True,),
    ]


def test_a_failed_batch_ends_the_repetition_of_its_step(engine, clean_db, monkeypatch):
    # While the API fails, a pass must not mark the whole backlog as tried.
    monkeypatch.setattr(runner, "MARKETS_PER_CALL", 1)
    add_markets(engine, 3)
    failing_gamma = FakeGamma([], {})
    failing_gamma.on_request = raise_api_error
    totals = run_enrich_once(engine, failing_gamma, FakeDataApi(), clock=lambda: NOW)
    assert (totals["found"], totals["failed"]) == (0, 1)
    assert fetch_all(engine, "SELECT count(meta_fetched_at) FROM markets") == [(1,)]
    assert fetch_all(
        engine, "SELECT ok, stats, error FROM job_runs WHERE job = 'enrich_markets'"
    ) == [(False, {"found": 0, "failed": 1}, "1 batches failed")]


def test_resolution_checks_repeat_while_tokens_resolve(engine, clean_db, monkeypatch):
    monkeypatch.setattr(runner, "TOKENS_PER_CALL", 2)
    condition_ids = add_markets(engine, 4)
    with engine.begin() as conn:
        market_ids = [m for (m,) in conn.execute(text("SELECT id FROM markets ORDER BY id"))]
        for n, market_id in enumerate(market_ids):
            add_token(conn, market_id, token_id=2 * n + 1)
            add_token(conn, market_id, token_id=2 * n + 2)
    # one token each of the first, second and fourth market has resolved; none of the third
    api = FakeDataApi(
        tokens=[
            ti(str(2 * n + 1), condition_ids[n], resolved=True, final_price=Decimal("1"))
            for n in (0, 1, 3)
        ]
    )
    totals = run_enrich_once(engine, FakeGamma([], {}), api, clock=Ticker())
    assert totals["resolved"] == 2
    # market job (start, one call), then the resolution job: start and three calls of one
    # market each; the third resolves nothing and ends the repetition before the fourth market
    assert fetch_all(engine, "SELECT resolution_checked_at FROM markets ORDER BY id") == [
        (NOW + 3 * SEC,),
        (NOW + 4 * SEC,),
        (NOW + 5 * SEC,),
        (None,),
    ]
    assert fetch_all(
        engine, "SELECT started_at, stats FROM job_runs WHERE job = 'enrich_resolutions'"
    ) == [(NOW + 2 * SEC, {"resolved": 2, "failed": 0})]


def test_resolution_checks_stop_after_their_calls_per_pass(engine, clean_db, monkeypatch):
    monkeypatch.setattr(runner, "TOKENS_PER_CALL", 1)
    monkeypatch.setattr(runner, "RESOLUTION_CALLS", 2)
    condition_ids = add_markets(engine, 3)
    with engine.begin() as conn:
        market_ids = [m for (m,) in conn.execute(text("SELECT id FROM markets ORDER BY id"))]
        for n, market_id in enumerate(market_ids):
            add_token(conn, market_id, token_id=n + 1)
    api = FakeDataApi(
        tokens=[
            ti(str(n + 1), condition_ids[n], resolved=True, final_price=Decimal("1"))
            for n in range(3)
        ]
    )
    totals = run_enrich_once(engine, FakeGamma([], {}), api, clock=lambda: NOW)
    assert totals["resolved"] == 2
    assert fetch_all(engine, "SELECT count(*) FROM tokens WHERE resolved") == [(2,)]


def test_the_default_calls_per_pass():
    # 5 calls of 500 markets and 5 calls of 1000 tokens: with 10 calls of 20 wallets a pass
    # stays within a few minutes at the default request interval (README, "Enrich").
    assert (runner.MARKETS_PER_CALL, runner.MARKET_CALLS) == (500, 5)
    assert (runner.TOKENS_PER_CALL, runner.RESOLUTION_CALLS) == (1000, 5)
    assert (runner.WALLET_CHUNK, runner.WALLET_CHUNKS) == (20, 10)


def test_enrich_loop_sleeps_the_rest_of_the_interval_and_survives_failures(
    engine, clean_db, monkeypatch
):
    passes = []

    def flaky_once(engine, gamma, data_api, clock):
        passes.append(clock())
        if len(passes) == 1:
            raise RuntimeError("boom")
        return {"found": 0, "resolved": 0, "wallets": 0, "failed": 0}

    monkeypatch.setattr(runner, "run_enrich_once", flaky_once)
    sleeps = []
    clock = Ticker()
    run_enrich_loop(
        engine,
        FakeGamma([], {}),
        FakeDataApi(),
        CFG,
        sleep=sleeps.append,
        clock=clock,
        max_cycles=2,
    )
    assert len(passes) == 2
    # started at t, the pass read t+1, the end t+2: 2 seconds elapsed
    assert sleeps == [CFG.enrich_poll_seconds - 2]


def test_interrupt_ends_the_enrich_loop_and_is_recorded(engine, clean_db):
    request_wallets(engine, 1)

    def stop() -> None:
        raise KeyboardInterrupt

    api = FakeDataApi()
    api.on_request = stop
    with pytest.raises(KeyboardInterrupt):
        run_enrich_loop(
            engine, FakeGamma([], {}), api, CFG, sleep=lambda s: None, clock=lambda: NOW
        )
    assert fetch_all(engine, "SELECT job, ok, error FROM job_runs ORDER BY id") == [
        ("enrich_markets", True, None),
        ("enrich_resolutions", True, None),
        ("enrich_wallets", False, "interrupted"),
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


def test_enrich_run_once_cli_runs_one_pass(cli_env, monkeypatch):
    passes = []

    def once(engine, gamma, data_api, clock):
        passes.append(clock())
        return {"found": 1, "resolved": 2, "wallets": 3, "failed": 0}

    monkeypatch.setattr(runner, "run_enrich_once", once)
    result = CliRunner().invoke(app, ["enrich", "run", "--once"])
    assert result.exit_code == 0, result.output
    assert len(passes) == 1 and passes[0].tzinfo is not None


def test_enrich_run_cli_ends_with_exit_code_0_when_stopped(cli_env, monkeypatch):
    def stopped(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(runner, "run_enrich_loop", stopped)
    result = CliRunner().invoke(app, ["enrich", "run"])
    assert result.exit_code == 0, result.output
    assert signal.getsignal(signal.SIGTERM) is cli._raise_keyboard_interrupt
