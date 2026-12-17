"""Job log: one `job_runs` row per run of a loop cycle or command."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Connection, Engine, func, insert, select

from polscan.schema import job_runs


@contextmanager
def job_run(engine: Engine, job: str, *, now: datetime | None = None) -> Iterator[dict[str, Any]]:
    """Yield a mutable stats dict; on exit write one `job_runs` row.

    `started_at` is `now` when given, else the wall clock. A failing body is recorded
    with `ok` false and the exception text, then re-raised. That includes a stop by
    Ctrl-C or SIGTERM (`KeyboardInterrupt`), recorded with the error "interrupted".
    """
    started_at = now if now is not None else datetime.now(UTC)
    stats: dict[str, Any] = {}
    try:
        yield stats
    except KeyboardInterrupt:
        _record(engine, job, started_at, stats, ok=False, error="interrupted")
        raise
    except BaseException as exc:
        _record(engine, job, started_at, stats, ok=False, error=str(exc) or type(exc).__name__)
        raise
    _record(engine, job, started_at, stats, ok=True, error=None)


def _record(
    engine: Engine,
    job: str,
    started_at: datetime,
    stats: dict[str, Any],
    *,
    ok: bool,
    error: str | None,
) -> None:
    with engine.begin() as c:
        c.execute(
            insert(job_runs).values(
                job=job,
                started_at=started_at,
                finished_at=datetime.now(UTC),
                ok=ok,
                stats=stats,
                error=error,
            )
        )


def last_ok_start(conn: Connection, job: str) -> datetime | None:
    """Start time of the newest successful run of `job`, or None."""
    return conn.execute(
        select(func.max(job_runs.c.started_at)).where(job_runs.c.job == job, job_runs.c.ok)
    ).scalar_one()
