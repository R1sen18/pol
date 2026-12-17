from datetime import UTC, datetime

import pytest
from factories import add_job_run
from helpers import NOW, SEC, fetch_all

from polscan.jobs import job_run, last_ok_start


def test_job_run_records_success_and_failure(engine, clean_db):
    with job_run(engine, "x") as stats:
        stats["n"] = 3
    with pytest.raises(RuntimeError):
        with job_run(engine, "x"):
            raise RuntimeError("boom")
    rows = fetch_all(engine, "SELECT ok, stats->>'n', error FROM job_runs ORDER BY id")
    assert rows == [(True, "3", None), (False, None, "boom")]


def test_job_run_records_an_interrupt_and_raises_it_again(engine, clean_db):
    with pytest.raises(KeyboardInterrupt):
        with job_run(engine, "x") as stats:
            stats["n"] = 1
            raise KeyboardInterrupt
    with pytest.raises(SystemExit):
        with job_run(engine, "x"):
            raise SystemExit(3)
    rows = fetch_all(engine, "SELECT ok, stats->>'n', error FROM job_runs ORDER BY id")
    assert rows == [(False, "1", "interrupted"), (False, None, "3")]


def test_job_run_uses_given_start_time(engine, clean_db):
    with job_run(engine, "x", now=NOW):
        pass
    started, finished = fetch_all(engine, "SELECT started_at, finished_at FROM job_runs")[0]
    assert started == NOW
    assert finished >= datetime.now(UTC) - 60 * SEC


def test_last_ok_start_ignores_failures_and_other_jobs(conn):
    assert last_ok_start(conn, "x") is None
    add_job_run(conn, "x", started_at=NOW - 10 * SEC)
    add_job_run(conn, "x", started_at=NOW, ok=False)
    add_job_run(conn, "y", started_at=NOW + SEC)
    assert last_ok_start(conn, "x") == NOW - 10 * SEC
