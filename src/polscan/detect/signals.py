"""Signal store: scores, severities and the upsert that never touches a review.

Rules (spec section 6): a signal scoring at least 30 is inserted or updated in
everything except `status`, `note` and `created_at`. Below 30 it is not stored;
a stored one is deleted while its status is `new`, and a reviewed one is kept,
updated, with severity `low`.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import Connection, and_, literal_column, select
from sqlalchemy.dialects.postgresql import insert

from polscan.schema import signals as signals_table

STORE_MIN_SCORE = 30
MEDIUM_MIN_SCORE = 50
HIGH_MIN_SCORE = 70


def round_half_up(x: Decimal | float) -> int:
    """Round to the nearest integer, halves away from zero (52.5 -> 53)."""
    value = x if isinstance(x, Decimal) else Decimal(repr(x))
    return int(value.to_integral_value(rounding=ROUND_HALF_UP))


def severity_for(score: int) -> str | None:
    """`None` below 30, `low` 30 to 49, `medium` 50 to 69, `high` from 70."""
    if score < STORE_MIN_SCORE:
        return None
    if score < MEDIUM_MIN_SCORE:
        return "low"
    if score < HIGH_MIN_SCORE:
        return "medium"
    return "high"


@dataclass
class Signal:
    detector: str
    dedup_key: str
    wallet_id: int
    score: int
    features: dict
    reasons: list[str]
    related_wallet_id: int | None = None
    market_id: int | None = None
    token_id: int | None = None
    window_day: date | None = None
    outcome: str | None = None


@dataclass
class SignalCounts:
    created: int = 0
    updated: int = 0
    deleted: int = 0

    def __add__(self, other: "SignalCounts") -> "SignalCounts":
        return SignalCounts(
            self.created + other.created,
            self.updated + other.updated,
            self.deleted + other.deleted,
        )


@dataclass
class DetectorResult:
    candidates: int = 0
    evaluated: int = 0
    waiting: int = 0
    signals: SignalCounts = field(default_factory=SignalCounts)

    def as_stats(self) -> dict:
        """The `job_runs.stats` of a detector run."""
        return {
            "candidates": self.candidates,
            "evaluated": self.evaluated,
            "waiting": self.waiting,
            "created": self.signals.created,
            "updated": self.signals.updated,
            "deleted": self.signals.deleted,
        }


def _values(s: Signal, severity: str, now: datetime) -> dict:
    """Every column a detector run may write; never `status`, `note` or `created_at`."""
    return {
        "wallet_id": s.wallet_id,
        "related_wallet_id": s.related_wallet_id,
        "market_id": s.market_id,
        "token_id": s.token_id,
        "window_day": s.window_day,
        "score": s.score,
        "severity": severity,
        "outcome": s.outcome,
        "features": s.features,
        "reasons": s.reasons,
        "updated_at": now,
    }


def upsert_signals(conn: Connection, signals: Sequence[Signal], now: datetime) -> SignalCounts:
    """Store the evaluated signals; a reviewer's `status` and `note` are never changed."""
    counts = SignalCounts()
    for s in signals:
        key = and_(signals_table.c.detector == s.detector, signals_table.c.dedup_key == s.dedup_key)
        severity = severity_for(s.score)
        if severity is not None:
            values = _values(s, severity, now)
            stmt = insert(signals_table).values(
                detector=s.detector, dedup_key=s.dedup_key, created_at=now, **values
            )
            stmt = stmt.on_conflict_do_update(
                constraint="uq_signals_detector_dedup_key", set_=values
            ).returning(literal_column("xmax = 0"))
            if conn.execute(stmt).scalar_one():
                counts.created += 1
            else:
                counts.updated += 1
            continue
        # Lock the stored row before deciding, so the status read here is the committed one and
        # a reviewer's change cannot land between the decision and the statement carrying it out.
        stored = conn.execute(
            select(signals_table.c.id, signals_table.c.status).where(key).with_for_update()
        ).first()
        if stored is None:
            continue
        if stored.status == "new":
            # The status condition is repeated: the lock only holds inside a transaction.
            counts.deleted += conn.execute(
                signals_table.delete().where(
                    signals_table.c.id == stored.id, signals_table.c.status == "new"
                )
            ).rowcount
        else:
            counts.updated += conn.execute(
                signals_table.update()
                .where(signals_table.c.id == stored.id)
                .values(**_values(s, "low", now))
            ).rowcount
    return counts
