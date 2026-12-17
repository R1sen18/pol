"""Signal queries: the filtered list, one signal with its trades, and the review."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal

from fastapi import HTTPException
from sqlalchemy import Connection, and_, exists, select, tuple_
from sqlalchemy.orm import aliased

from polscan.schema import market_tags, markets, signals, tags, wallets
from polscan.web.paging import PAGE_SIZE, Page, encode_cursor

DETECTOR_LABELS = {
    "insider": "Early large position",
    "skill": "Unusual win rate",
    "wash_self": "Self trade",
    "wash_pair": "Concentrated pair trading",
}
SEVERITIES = ("low", "medium", "high")
STATUSES = ("new", "watching", "dismissed", "escalated")
OUTCOMES = ("open", "won", "lost", "split")


@dataclass
class SignalFilter:
    detector: str | None = None
    severity: str | None = None
    status: str | None = None
    outcome: str | None = None
    tag: str | None = None
    date_from: date | None = None
    date_to: date | None = None
    min_score: int = 0
    sort: Literal["score", "time"] = "score"


@dataclass
class SignalRow:
    id: int
    detector: str
    score: int
    severity: str
    status: str
    outcome: str | None
    created_at: datetime
    updated_at: datetime
    wallet_address: str
    wallet_name: str | None
    related_wallet_address: str | None
    market_condition_id: str | None
    market_title: str | None
    reasons: list[str]

    @property
    def detector_label(self) -> str:
        """Neutral name of the detector for the interface; unknown detectors keep their name."""
        return DETECTOR_LABELS.get(self.detector, self.detector)


def _reasons(value: object) -> list[str]:
    """`signals.reasons` as a list of strings, whatever JSON a detector stored."""
    if isinstance(value, list):
        return [str(v) for v in value]
    return [] if value is None else [str(value)]


_related = aliased(wallets)
_COLUMNS = (
    signals.c.id,
    signals.c.detector,
    signals.c.score,
    signals.c.severity,
    signals.c.status,
    signals.c.outcome,
    signals.c.created_at,
    signals.c.updated_at,
    wallets.c.address.label("wallet_address"),
    wallets.c.name.label("wallet_name"),
    _related.c.address.label("related_wallet_address"),
    markets.c.condition_id.label("market_condition_id"),
    markets.c.title.label("market_title"),
    signals.c.reasons,
)
_FROM = (
    signals.join(wallets, wallets.c.id == signals.c.wallet_id)
    .outerjoin(_related, _related.c.id == signals.c.related_wallet_id)
    .outerjoin(markets, markets.c.id == signals.c.market_id)
)


def _row(r) -> SignalRow:
    values = dict(r._mapping)
    values["reasons"] = _reasons(values["reasons"])
    return SignalRow(**{k: values[k] for k in SignalRow.__dataclass_fields__})


def _bad_cursor() -> HTTPException:
    return HTTPException(status_code=400, detail="invalid cursor")


def _keyset(sort: str, cursor: list):
    """The condition `(sort key, id) < cursor`; 400 when the cursor does not fit `sort`."""
    if len(cursor) != 2 or not isinstance(cursor[1], int) or isinstance(cursor[1], bool):
        raise _bad_cursor()
    first, last_id = cursor
    if sort == "score":
        if not isinstance(first, int) or isinstance(first, bool):
            raise _bad_cursor()
        return tuple_(signals.c.score, signals.c.id) < tuple_(first, last_id)
    if not isinstance(first, str):
        raise _bad_cursor()
    try:
        created = datetime.fromisoformat(first)
    except ValueError as exc:
        raise _bad_cursor() from exc
    if created.tzinfo is None:
        raise _bad_cursor()
    return tuple_(signals.c.created_at, signals.c.id) < tuple_(created, last_id)


def _day_start(d: date) -> datetime:
    return datetime.combine(d, time(0), tzinfo=UTC)


def list_signals(
    conn: Connection, f: SignalFilter, cursor: list | None, limit: int = PAGE_SIZE
) -> Page[SignalRow]:
    """One page of signals matching `f`, by score or by time (newest first), keyset paged."""
    conditions = [signals.c.score >= f.min_score]
    for column, value in (
        (signals.c.detector, f.detector),
        (signals.c.severity, f.severity),
        (signals.c.status, f.status),
        (signals.c.outcome, f.outcome),
    ):
        if value is not None:
            conditions.append(column == value)
    if f.tag is not None:
        conditions.append(
            exists().where(
                market_tags.c.market_id == signals.c.market_id,
                market_tags.c.tag_id == tags.c.id,
                tags.c.slug == f.tag,
            )
        )
    if f.date_from is not None:
        conditions.append(signals.c.created_at >= _day_start(f.date_from))
    if f.date_to is not None:
        conditions.append(signals.c.created_at < _day_start(f.date_to + timedelta(days=1)))
    if cursor is not None:
        conditions.append(_keyset(f.sort, cursor))
    if f.sort == "score":
        order = (signals.c.score.desc(), signals.c.id.desc())
    else:
        order = (signals.c.created_at.desc(), signals.c.id.desc())
    stmt = (
        select(*_COLUMNS)
        .select_from(_FROM)
        .where(and_(*conditions))
        .order_by(*order)
        .limit(limit + 1)
    )
    rows = [_row(r) for r in conn.execute(stmt)]
    next_cursor = None
    if len(rows) > limit:
        rows = rows[:limit]
        last = rows[-1]
        first = last.score if f.sort == "score" else last.created_at.isoformat()
        next_cursor = encode_cursor([first, last.id])
    return Page(rows=rows, next_cursor=next_cursor)
