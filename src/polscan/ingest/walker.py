"""Walk the trade feed from a cursor down to a stop timestamp (spec 7.1).

Rows of one timestamp are committed only after a smaller timestamp was seen or the
feed ended, so a transaction (all its rows share one timestamp) is never stored in
part. Every page is one database transaction: `store_batch` for the complete rows,
then the stream's state row with the cursor of the earliest page that still
contributes carried rows. A stored `resume_cursor` therefore means that the stream's
last walk is unfinished; the last page of a walk sets it to NULL.
"""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from sqlalchemy import Connection, Engine, func, select
from sqlalchemy.dialects.postgresql import insert

from polscan.ingest.store import BatchStats, store_batch
from polscan.polymarket.types import TradePage, TradeRow
from polscan.schema import ingest_state

log = logging.getLogger(__name__)

MAX_EMPTY_PAGES = 20
# Stored `resume_cursor` of an unfinished walk whose carried rows begin on the head page.
# NULL means that no walk is unfinished. The API rejects an empty cursor, so it is free.
HEAD = ""
PROGRESS_EVERY_PAGES = 25


class TradeSource(Protocol):
    def fetch_trades_page(self, cursor: str | None = None) -> TradePage: ...


@dataclass
class WalkResult:
    """`completed` is false when the walk ended at an unchanged head (`unchanged_top_ts`)."""

    pages: int
    stats: BatchStats
    top_ts: int | None
    completed: bool


@dataclass(frozen=True)
class StreamState:
    """One `ingest_state` row with its times in epoch seconds."""

    covered_until: int | None
    walk_stop_ts: int | None
    resume_cursor: str | None


def _to_datetime(seconds: int | None) -> datetime | None:
    return None if seconds is None else datetime.fromtimestamp(seconds, UTC)


def _to_seconds(value: datetime | None) -> int | None:
    return None if value is None else int(value.timestamp())


_TIME_COLUMNS = {"covered_until", "walk_stop_ts"}


def read_state(conn: Connection, stream: str) -> StreamState | None:
    found = conn.execute(
        select(
            ingest_state.c.covered_until, ingest_state.c.walk_stop_ts, ingest_state.c.resume_cursor
        ).where(ingest_state.c.stream == stream)
    ).one_or_none()
    if found is None:
        return None
    return StreamState(
        covered_until=_to_seconds(found.covered_until),
        walk_stop_ts=_to_seconds(found.walk_stop_ts),
        resume_cursor=found.resume_cursor,
    )


def write_state(conn: Connection, stream: str, **cols: Any) -> None:
    """Insert or update the state row of `stream`; time columns are given in epoch seconds.

    Columns that are not passed keep their stored value.
    """
    values = {k: _to_datetime(v) if k in _TIME_COLUMNS else v for k, v in cols.items()}
    stmt = insert(ingest_state).values(stream=stream, **values)
    stmt = stmt.on_conflict_do_update(
        index_elements=[ingest_state.c.stream],
        set_={**{k: stmt.excluded[k] for k in values}, "updated_at": func.now()},
    )
    conn.execute(stmt)


def run_walk(
    engine: Engine,
    source: TradeSource,
    *,
    stream: str,
    stop_ts: int,
    resume_cursor: str | None = None,
    unchanged_top_ts: int | None = None,
) -> WalkResult:
    """Walk from `resume_cursor` (None or `HEAD`: the head) to the first page reaching
    below `stop_ts`.

    Rows below `stop_ts` are discarded. Raises `RuntimeError` after `MAX_EMPTY_PAGES`
    consecutive empty pages and when a page points to the cursor it was requested with.

    With `unchanged_top_ts`, a first page whose newest timestamp is not above it ends the
    walk at once: nothing is stored, the state row is not touched and `completed` is false.
    """
    carry: list[TradeRow] = []
    cursor = resume_cursor or None
    carry_cursor = cursor
    top_ts: int | None = None
    pages = 0
    empty_pages = 0
    total = BatchStats()
    while True:
        page = source.fetch_trades_page(cursor)
        pages += 1
        min_ts = None
        if page.rows:
            empty_pages = 0
            top_ts = max(top_ts or 0, max(r.timestamp for r in page.rows))
            min_ts = min(r.timestamp for r in page.rows)
        else:
            empty_pages += 1
        if pages == 1 and unchanged_top_ts is not None and top_ts is not None:
            if top_ts <= unchanged_top_ts:
                return WalkResult(
                    pages=1, stats=BatchStats(rows=len(page.rows)), top_ts=top_ts, completed=False
                )
        last = page.next_cursor is None or (min_ts is not None and min_ts < stop_ts)
        if not last:
            if page.next_cursor == page.request_cursor:
                raise RuntimeError(f"feed returned its own cursor again: {page.next_cursor!r}")
            if empty_pages >= MAX_EMPTY_PAGES:
                raise RuntimeError(f"{empty_pages} consecutive empty pages in the trade feed")
        rows = carry + page.rows
        if last:
            complete, carry = rows, []
        elif min_ts is None:
            complete = []  # empty page with a next cursor: keep the carry, keep walking
        else:
            complete = [r for r in rows if r.timestamp > min_ts]
            if not (carry and carry[0].timestamp == min_ts):
                carry_cursor = page.request_cursor
            carry = [r for r in rows if r.timestamp == min_ts]
        complete = [r for r in complete if r.timestamp >= stop_ts]
        with engine.begin() as conn:
            stats = store_batch(conn, complete)
            write_state(
                conn,
                stream,
                walk_stop_ts=stop_ts,
                resume_cursor=None if last else carry_cursor or HEAD,
            )
        total = total + stats
        log.debug(
            "%s page %d: %d rows, %d inserted, oldest %s",
            stream,
            pages,
            len(page.rows),
            stats.inserted,
            min_ts,
        )
        if pages % PROGRESS_EVERY_PAGES == 0:
            log.info(
                "%s: %d pages, %d rows, %d inserted, now at %s",
                stream,
                pages,
                total.rows,
                total.inserted,
                _to_datetime(min_ts),
            )
        if last:
            return WalkResult(pages=pages, stats=total, top_ts=top_ts, completed=True)
        cursor = page.next_cursor
