"""Dashboard queries: ingest health, job status, detection funnel, signals per day, top wallets.

Every query reads `job_runs`, `signals` or `wallets` only; none touches `trades`.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import (
    Connection,
    Date,
    Numeric,
    and_,
    case,
    cast,
    func,
    literal,
    select,
    union_all,
)

from polscan.schema import job_runs, signals, wallets
from polscan.web.queries.signals import OPEN_STATUSES

JOBS = (
    "ingest_live",
    "ingest_backfill",
    "enrich_markets",
    "enrich_resolutions",
    "enrich_wallets",
    "detect_insider",
    "detect_skill",
    "detect_wash",
)
INGEST_JOBS = ("ingest_live", "ingest_backfill")
REVIEWED_STATUSES = ("dismissed", "escalated")
SEVERITIES = ("low", "medium", "high")
STALE_AFTER = timedelta(minutes=5)
WINDOW = timedelta(hours=24)


@dataclass
class IngestHealth:
    last_ok_at: datetime | None
    lag_seconds: int | None
    rows_per_hour: list[tuple[datetime, int]]
    mixed_tx_24h: int
    unpaired_tx_24h: int
    stale: bool


@dataclass
class JobStatus:
    job: str
    last_started_at: datetime | None  # None: the job never ran
    last_finished_at: datetime | None
    ok: bool | None
    error: str | None


@dataclass
class TopWallet:
    address: str
    name: str | None
    max_score: int
    open_signals: int


def _stat(key: str):
    """`job_runs.stats -> key` as NUMERIC; NULL when it is missing or not a JSON number."""
    value = job_runs.c.stats[key]
    return case(
        (func.jsonb_typeof(value) == "number", cast(value.astext, Numeric)),
        else_=None,
    )


def _stat_sum(key: str):
    return func.coalesce(func.sum(_stat(key)), 0)


def _in_window(now: datetime):
    """Runs started in `(now - 24 h, now]`."""
    return and_(job_runs.c.started_at > now - WINDOW, job_runs.c.started_at <= now)


def _hour(value: datetime) -> datetime:
    return value.replace(minute=0, second=0, microsecond=0)


def ingest_health(conn: Connection, now: datetime) -> IngestHealth:
    """Health of the live ingest loop (`ingest_live`).

    `last_ok_at` and `lag_seconds` come from the newest successful run. The sums cover the runs
    started in the last 24 hours, failed ones included (a failed run may have inserted pages
    before it failed). `rows_per_hour` has one entry per UTC hour of that window, zeros
    included. Backfill runs are left out: each writes one row for a whole command.
    """
    newest = conn.execute(
        select(job_runs.c.started_at, _stat("lag_seconds").label("lag"))
        .where(job_runs.c.job == "ingest_live", job_runs.c.ok)
        .order_by(job_runs.c.started_at.desc())
        .limit(1)
    ).first()
    live = and_(job_runs.c.job == "ingest_live", _in_window(now))
    mixed, unpaired = conn.execute(
        select(_stat_sum("mixed_tx"), _stat_sum("unpaired_tx")).where(live)
    ).one()
    hour = func.date_trunc("hour", job_runs.c.started_at, literal("UTC")).label("hour")
    per_hour = {
        h: int(n)
        for h, n in conn.execute(
            select(hour, _stat_sum("inserted")).where(live).group_by(hour).order_by(hour)
        )
    }
    first = _hour(now - WINDOW)
    hours = [
        first + timedelta(hours=i) for i in range((_hour(now) - first) // timedelta(hours=1) + 1)
    ]
    last_ok_at = newest.started_at if newest else None
    return IngestHealth(
        last_ok_at=last_ok_at,
        lag_seconds=int(newest.lag) if newest and newest.lag is not None else None,
        rows_per_hour=[(h, per_hour.get(h, 0)) for h in hours],
        mixed_tx_24h=int(mixed),
        unpaired_tx_24h=int(unpaired),
        stale=last_ok_at is None or last_ok_at <= now - STALE_AFTER,
    )


def job_status(conn: Connection) -> list[JobStatus]:
    """The newest run of every job in `JOBS`, in that order; `last_started_at` None if never."""
    out = []
    for job in JOBS:
        r = conn.execute(
            select(job_runs.c.started_at, job_runs.c.finished_at, job_runs.c.ok, job_runs.c.error)
            .where(job_runs.c.job == job)
            .order_by(job_runs.c.started_at.desc())
            .limit(1)
        ).first()
        if r is None:
            out.append(JobStatus(job, None, None, None, None))
        else:
            out.append(JobStatus(job, r.started_at, r.finished_at, r.ok, r.error))
    return out


def funnel(conn: Connection, now: datetime) -> list[tuple[str, int]]:
    """The detection funnel, from ingested trades to reviewed signals.

    "Trades ingested" sums `inserted` of live and backfill runs started in the last 24 hours.
    Open means status `new` or `watching`; reviewed means `dismissed` or `escalated`.
    """
    inserted = conn.execute(
        select(_stat_sum("inserted")).where(job_runs.c.job.in_(INGEST_JOBS), _in_window(now))
    ).scalar_one()
    evaluated = conn.execute(
        select(_stat_sum("evaluated")).where(job_runs.c.job == "detect_insider", _in_window(now))
    ).scalar_one()
    active = conn.execute(
        select(func.count()).where(
            wallets.c.last_trade_ts > now - WINDOW, wallets.c.last_trade_ts <= now
        )
    ).scalar_one()
    open_by_severity = dict(
        conn.execute(
            select(signals.c.severity, func.count())
            .where(signals.c.status.in_(OPEN_STATUSES))
            .group_by(signals.c.severity)
        ).all()
    )
    reviewed = conn.execute(
        select(func.count()).where(signals.c.status.in_(REVIEWED_STATUSES))
    ).scalar_one()
    return [
        ("Trades ingested (24 h)", int(inserted)),
        ("Wallets active (24 h)", active),
        ("Positions evaluated (24 h)", int(evaluated)),
        *((f"Open signals: {s}", open_by_severity.get(s, 0)) for s in SEVERITIES),
        ("Signals reviewed", reviewed),
    ]


def signals_per_day(
    conn: Connection, days: int = 30, *, now: datetime
) -> dict[str, list[tuple[date, int]]]:
    """Per detector: (UTC day, signals created that day) for the `days` days up to `now`.

    Each series has one entry per day, zeros included; detectors without a signal in the window
    are left out.
    """
    last = now.date()
    first = last - timedelta(days=days - 1)
    day = cast(func.timezone("UTC", signals.c.created_at), Date).label("day")
    start = datetime.combine(first, time(0), tzinfo=UTC)
    rows = conn.execute(
        select(signals.c.detector, day, func.count())
        .where(signals.c.created_at >= start, signals.c.created_at <= now)
        .group_by(signals.c.detector, day)
    ).all()
    counts: dict[str, dict[date, int]] = {}
    for detector, d, n in rows:
        counts.setdefault(detector, {})[d] = n
    span = [first + timedelta(days=i) for i in range(days)]
    return {
        detector: [(d, counts[detector].get(d, 0)) for d in span] for detector in sorted(counts)
    }


def top_wallets(conn: Connection, limit: int = 20) -> list[TopWallet]:
    """Wallets by highest open score, then number of open signals.

    A pair signal counts for both of its wallets (`wallet_id` and `related_wallet_id`).
    """
    is_open = signals.c.status.in_(OPEN_STATUSES)
    own = select(signals.c.wallet_id.label("wid"), signals.c.score).where(is_open)
    related = select(signals.c.related_wallet_id.label("wid"), signals.c.score).where(
        is_open,
        signals.c.related_wallet_id.is_not(None),
        signals.c.related_wallet_id != signals.c.wallet_id,
    )
    sub = union_all(own, related).subquery()
    max_score = func.max(sub.c.score).label("max_score")
    n = func.count().label("open_signals")
    ranked = (
        select(sub.c.wid, max_score, n)
        .group_by(sub.c.wid)
        .order_by(max_score.desc(), n.desc(), sub.c.wid)
        .limit(limit)
        .subquery()
    )
    stmt = (
        select(wallets.c.address, wallets.c.name, ranked.c.max_score, ranked.c.open_signals)
        .select_from(ranked.join(wallets, wallets.c.id == ranked.c.wid))
        .order_by(ranked.c.max_score.desc(), ranked.c.open_signals.desc(), ranked.c.wid)
    )
    return [
        TopWallet(r.address, r.name, int(r.max_score), int(r.open_signals))
        for r in conn.execute(stmt)
    ]


def open_signals_by_detector(conn: Connection) -> dict[str, dict[str, int]]:
    """Open signals (status `new` or `watching`) per detector and severity; zeros left out."""
    out: dict[str, dict[str, int]] = {}
    for detector, severity, n in conn.execute(
        select(signals.c.detector, signals.c.severity, func.count())
        .where(signals.c.status.in_(OPEN_STATUSES))
        .group_by(signals.c.detector, signals.c.severity)
        .order_by(signals.c.detector, signals.c.severity)
    ):
        out.setdefault(detector, {})[severity] = n
    return out
