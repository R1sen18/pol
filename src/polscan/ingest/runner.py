"""Live ingest cycles, the live loop and the backfill (spec 7.1)."""

import logging
import time
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import Engine, text

from polscan.config import Settings
from polscan.ingest.walker import (
    HEAD,
    TradeSource,
    WalkResult,
    read_state,
    run_walk,
    write_state,
)
from polscan.jobs import job_run
from polscan.partitions import (
    PARTITIONED_TABLES,
    drop_expired_partitions,
    ensure_month_partition,
    partition_name,
)
from polscan.polymarket.http import CursorRejected

log = logging.getLogger(__name__)

LIVE = "live"
BACKFILL = "backfill"


def _utc(seconds: int) -> datetime:
    return datetime.fromtimestamp(seconds, UTC)


def _walk_stats(result: WalkResult) -> dict[str, Any]:
    s = result.stats
    return {
        "pages": result.pages,
        "rows": s.rows,
        "inserted": s.inserted,
        "paired_tx": s.paired_tx,
        "unpaired_tx": s.unpaired_tx,
        "mixed_tx": s.mixed_tx,
    }


def _ensure_partitions_ahead(engine: Engine, now: int) -> None:
    """Create this and next UTC month's partitions in a short transaction of their own.

    Creating a partition locks the parent table until commit; doing it here keeps that
    lock out of the page transactions of the walk.
    """
    this_month = _utc(now).date().replace(day=1)
    next_month = date(this_month.year + this_month.month // 12, this_month.month % 12 + 1, 1)
    with engine.begin() as conn:
        for table in PARTITIONED_TABLES:
            for month in (this_month, next_month):
                exists = conn.execute(
                    text("SELECT to_regclass(:n) IS NOT NULL"), {"n": partition_name(table, month)}
                ).scalar_one()
                if not exists:
                    ensure_month_partition(conn, table, month)


def run_live_cycle(
    engine: Engine,
    source: TradeSource,
    settings: Settings,
    now: int,
    *,
    retry_counter: Callable[[], int] = lambda: 0,
) -> WalkResult:
    """Walk from the head down to the watermark minus the overlap, then move the watermark.

    The cycle ends after its first page when the head is unchanged: the last walk ran to
    its end and the newest timestamp of the page is not above the watermark that walk
    set. Responses are cached for 300 seconds, and rows that became visible later come
    with a new head, which has a newer top.
    """
    retries_before = retry_counter()
    with job_run(engine, "ingest_live", now=_utc(now)) as stats:
        try:
            _ensure_partitions_ahead(engine, now)
            with engine.begin() as conn:
                state = read_state(conn, LIVE)
                covered = state.covered_until if state is not None else None
                # A stored cursor marks a walk that did not reach its stop timestamp: rows
                # between the watermark and the head may be missing whatever the head says.
                unfinished = state is not None and state.resume_cursor is not None
                if covered is None:
                    # First start: the start time is the watermark, also if this cycle fails.
                    # It is not the top of a head that a walk has covered, so mark the walk
                    # as unfinished until one has run to its end.
                    covered = now
                    unfinished = True
                    write_state(conn, LIVE, covered_until=now, resume_cursor=HEAD)
            result = run_walk(
                engine,
                source,
                stream=LIVE,
                stop_ts=covered - settings.ingest_overlap_seconds,
                unchanged_top_ts=None if unfinished else covered,
            )
            if result.completed and result.top_ts is not None:
                with engine.begin() as conn:
                    write_state(conn, LIVE, covered_until=result.top_ts)
            stats.update(_walk_stats(result))
            stats["lag_seconds"] = None if result.top_ts is None else now - result.top_ts
            stats["head_unchanged"] = not result.completed
        finally:
            stats["http_retries"] = retry_counter() - retries_before
    return result


def run_backfill(
    engine: Engine, source: TradeSource, days: int, now: int, *, resume: bool = False
) -> WalkResult:
    """Walk from the head to `now - days`, or continue the stored walk (`resume`)."""
    state = None
    if resume:
        with engine.connect() as conn:
            state = read_state(conn, BACKFILL)
        if state is None or state.resume_cursor is None or state.walk_stop_ts is None:
            raise ValueError("no unfinished backfill walk is stored")
    with job_run(engine, "ingest_backfill", now=_utc(now)) as stats:
        if state is not None:
            assert state.walk_stop_ts is not None
            stop_ts = state.walk_stop_ts
            try:
                result = run_walk(
                    engine,
                    source,
                    stream=BACKFILL,
                    stop_ts=stop_ts,
                    resume_cursor=state.resume_cursor,
                )
            except CursorRejected:
                log.warning("stored backfill cursor was rejected; restarting from the head")
                with engine.begin() as conn:
                    write_state(conn, BACKFILL, resume_cursor=HEAD)
                result = run_walk(engine, source, stream=BACKFILL, stop_ts=stop_ts)
            stats["resumed"] = True
        else:
            stop_ts = now - days * 86400
            with engine.begin() as conn:
                # From here on `--resume` continues this walk, not an older unfinished one.
                write_state(conn, BACKFILL, walk_stop_ts=stop_ts, resume_cursor=HEAD)
            result = run_walk(engine, source, stream=BACKFILL, stop_ts=stop_ts)
            stats["resumed"] = False
        stats.update(_walk_stats(result))
    return result


def run_live_loop(
    engine: Engine,
    source: TradeSource,
    settings: Settings,
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.time,
    max_cycles: int | None = None,
    retry_counter: Callable[[], int] = lambda: 0,
) -> None:
    """Run live cycles `ingest_poll_seconds` apart; a failed cycle is logged and skipped."""
    cycles = 0
    retention_day: date | None = None
    while True:
        started = clock()
        now = int(started)
        today = _utc(now).date()
        if settings.retention_months is not None and today != retention_day:
            try:
                with engine.begin() as conn:
                    for table in PARTITIONED_TABLES:
                        dropped = drop_expired_partitions(
                            conn, table, settings.retention_months, today
                        )
                        if dropped:
                            log.info("dropped expired partitions: %s", ", ".join(dropped))
                retention_day = today
            except Exception:
                log.exception("dropping expired partitions failed")
        try:
            result = run_live_cycle(engine, source, settings, now, retry_counter=retry_counter)
            log.info(
                "live cycle: %d pages, %d rows, %d inserted, lag %s s%s",
                result.pages,
                result.stats.rows,
                result.stats.inserted,
                None if result.top_ts is None else now - result.top_ts,
                "" if result.completed else ", head unchanged",
            )
        except Exception:
            log.exception("live ingest cycle failed")
        cycles += 1
        if max_cycles is not None and cycles >= max_cycles:
            return
        sleep(max(0.0, settings.ingest_poll_seconds - (clock() - started)))
