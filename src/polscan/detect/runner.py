"""Detect passes and the detect loop (spec section 7.3).

A pass runs each due detector in its own transaction and job. The insider detector runs
every pass on the positions changed since its last successful start (minus a look-back),
the skill detector once per `skill_interval_seconds`, and the wash detector once a day
after 00:10 UTC on the two previous UTC days. A detector that fails is recorded and
logged; the next one runs all the same.
"""

import logging
import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import Engine, text

from polscan.detect.config import DetectSettings
from polscan.detect.insider import run_insider
from polscan.detect.signals import DetectorResult
from polscan.detect.skill import run_skill
from polscan.detect.wash import run_wash
from polscan.jobs import job_run, last_ok_start

log = logging.getLogger(__name__)

# How far before its last successful start the insider detector looks for changed rows. The
# enrich steps stamp rows with the time their call started and commit after their last
# request; one retried request can make that last longer than a minute (plan 2, Task 8).
INSIDER_LOOKBACK = timedelta(minutes=10)
# The wash detector waits this long after midnight UTC, so that late rows of the day before
# are in `pair_daily`.
WASH_START_AFTER_MIDNIGHT = timedelta(minutes=10)
# Days the daily wash run processes, counted back from today.
WASH_DAYS_BACK = (2, 1)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _last_ok_start(engine: Engine, job: str) -> datetime | None:
    with engine.connect() as conn:
        return last_ok_start(conn, job)


def _sum(results: list[DetectorResult]) -> DetectorResult:
    total = DetectorResult()
    for r in results:
        total.candidates += r.candidates
        total.evaluated += r.evaluated
        total.waiting += r.waiting
        total.signals = total.signals + r.signals
    return total


def _completed_days(engine: Engine, now: datetime) -> list[date]:
    """Every UTC day before today that has rows in `pair_daily`."""
    with engine.connect() as conn:
        return list(
            conn.execute(
                text("SELECT DISTINCT day FROM pair_daily WHERE day < :today ORDER BY day"),
                {"today": now.date()},
            ).scalars()
        )


def _detect(
    engine: Engine, job: str, now: datetime, run: Callable[..., DetectorResult]
) -> DetectorResult:
    """`run(conn)` in one transaction, recorded as `job` with the result's stats."""
    with job_run(engine, job, now=now) as stats:
        with engine.begin() as conn:
            result = run(conn)
        stats.update(result.as_stats())
    return result


def run_detect_once(
    engine: Engine, cfg: DetectSettings, now: datetime, *, full: bool = False
) -> dict[str, DetectorResult]:
    """Run the due detectors; the result holds those that ran and succeeded, by detector.

    With `full` (after a backfill): insider on every position, skill regardless of its
    interval, wash for every completed UTC day in `pair_daily`.
    """
    results: dict[str, DetectorResult] = {}

    try:
        last = None if full else _last_ok_start(engine, "detect_insider")
        since = None if last is None else last - INSIDER_LOOKBACK
        results["insider"] = _detect(
            engine, "detect_insider", now, lambda conn: run_insider(conn, cfg, now, since)
        )
    except Exception:
        log.exception("detect_insider failed")

    try:
        last = None if full else _last_ok_start(engine, "detect_skill")
        if last is None or last <= now - timedelta(seconds=cfg.skill_interval_seconds):
            results["skill"] = _detect(
                engine, "detect_skill", now, lambda conn: run_skill(conn, cfg, now)
            )
    except Exception:
        log.exception("detect_skill failed")

    try:
        start = datetime.combine(now.date(), datetime.min.time(), UTC) + WASH_START_AFTER_MIDNIGHT
        if full:
            days = _completed_days(engine, now)
        else:
            last = _last_ok_start(engine, "detect_wash")
            due = now >= start and (last is None or last < start)
            days = [now.date() - timedelta(days=n) for n in WASH_DAYS_BACK] if due else None
        if days is not None:
            results["wash"] = _detect(
                engine,
                "detect_wash",
                now,
                lambda conn: _sum([run_wash(conn, cfg, day, now) for day in days]),
            )
    except Exception:
        log.exception("detect_wash failed")

    return results


def run_detect_loop(
    engine: Engine,
    cfg: DetectSettings,
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], datetime] = _utc_now,
    max_cycles: int | None = None,
) -> None:
    """Run detect passes `detect_poll_seconds` apart; a failed pass is logged and skipped."""
    cycles = 0
    while True:
        started = clock()
        try:
            results = run_detect_once(engine, cfg, started)
            log.info(
                "detect pass: %s",
                ", ".join(
                    f"{name} {r.evaluated} evaluated, {r.waiting} waiting, "
                    f"{r.signals.created} created, {r.signals.updated} updated, "
                    f"{r.signals.deleted} deleted"
                    for name, r in results.items()
                )
                or "no detector ran",
            )
        except Exception:
            log.exception("detect pass failed")
        cycles += 1
        if max_cycles is not None and cycles >= max_cycles:
            return
        elapsed = (clock() - started).total_seconds()
        sleep(max(0.0, cfg.detect_poll_seconds - elapsed))
