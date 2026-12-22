"""Signal queries: the filtered list, one signal with its trades, and the review."""

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Literal

from fastapi import HTTPException
from sqlalchemy import Connection, and_, exists, select, tuple_
from sqlalchemy.orm import aliased

from polscan.schema import market_tags, markets, signals, tags, tokens, trades, wallets
from polscan.web.paging import PAGE_SIZE, Page, encode_cursor

DETECTOR_LABELS = {
    "insider": "Early large position",
    "skill": "Unusual win rate",
    "wash_self": "Self trade",
    "wash_pair": "Concentrated pair trading",
}
SEVERITIES = ("low", "medium", "high")
STATUSES = ("new", "watching", "dismissed", "escalated")
# Not yet reviewed. `open` is also a value of the status filter of the signal list.
OPEN_STATUSES = ("new", "watching")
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
    dir: Literal["desc", "asc"] = "desc"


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
SIGNAL_COLUMNS = (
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
SIGNAL_FROM = (
    signals.join(wallets, wallets.c.id == signals.c.wallet_id)
    .outerjoin(_related, _related.c.id == signals.c.related_wallet_id)
    .outerjoin(markets, markets.c.id == signals.c.market_id)
)


def signal_row(r) -> SignalRow:
    values = dict(r._mapping)
    values["reasons"] = _reasons(values["reasons"])
    return SignalRow(**{k: values[k] for k in SignalRow.__dataclass_fields__})


def _bad_cursor() -> HTTPException:
    return HTTPException(status_code=400, detail="invalid cursor")


def _keyset(sort: str, cursor: list, ascending: bool = False):
    """The rows after `cursor`: `(sort key, id) < cursor`, or `>` when ascending.

    400 when the cursor does not fit `sort`.
    """
    if len(cursor) != 2 or not isinstance(cursor[1], int) or isinstance(cursor[1], bool):
        raise _bad_cursor()
    first, last_id = cursor
    if sort == "score":
        if not isinstance(first, int) or isinstance(first, bool):
            raise _bad_cursor()
        key, value = tuple_(signals.c.score, signals.c.id), tuple_(first, last_id)
        return key > value if ascending else key < value
    if not isinstance(first, str):
        raise _bad_cursor()
    try:
        created = datetime.fromisoformat(first)
    except ValueError as exc:
        raise _bad_cursor() from exc
    if created.tzinfo is None:
        raise _bad_cursor()
    key, value = tuple_(signals.c.created_at, signals.c.id), tuple_(created, last_id)
    return key > value if ascending else key < value


def _day_start(d: date) -> datetime:
    return datetime.combine(d, time(0), tzinfo=UTC)


def list_signals(
    conn: Connection, f: SignalFilter, cursor: list | None, limit: int = PAGE_SIZE
) -> Page[SignalRow]:
    """One page of signals matching `f`, keyset paged.

    Ordered by score or by time of creation; `f.dir` "desc" puts the highest score or the
    newest signal first, "asc" the lowest or oldest. Status `open` means `new` or `watching`.
    """
    conditions = [signals.c.score >= f.min_score]
    for column, value in (
        (signals.c.detector, f.detector),
        (signals.c.severity, f.severity),
        (signals.c.outcome, f.outcome),
    ):
        if value is not None:
            conditions.append(column == value)
    if f.status == "open":
        conditions.append(signals.c.status.in_(OPEN_STATUSES))
    elif f.status is not None:
        conditions.append(signals.c.status == f.status)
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
    if f.date_to is not None and f.date_to < date.max:  # no day follows the last one
        conditions.append(signals.c.created_at < _day_start(f.date_to + timedelta(days=1)))
    ascending = f.dir == "asc"
    if cursor is not None:
        conditions.append(_keyset(f.sort, cursor, ascending))
    # Both directions read the matching `(key DESC, id DESC)` index, forwards or backwards.
    key = signals.c.score if f.sort == "score" else signals.c.created_at
    order = (key.asc(), signals.c.id.asc()) if ascending else (key.desc(), signals.c.id.desc())
    stmt = (
        select(*SIGNAL_COLUMNS)
        .select_from(SIGNAL_FROM)
        .where(and_(*conditions))
        .order_by(*order)
        .limit(limit + 1)
    )
    rows = [signal_row(r) for r in conn.execute(stmt)]
    next_cursor = None
    if len(rows) > limit:
        rows = rows[:limit]
        last = rows[-1]
        first = last.score if f.sort == "score" else last.created_at.isoformat()
        next_cursor = encode_cursor([first, last.id])
    return Page(rows=rows, next_cursor=next_cursor)


NOTE_MAX = 2000


@dataclass
class SignalDetail(SignalRow):
    features: dict
    note: str | None
    window_day: date | None
    token_outcome: str | None
    # Row ids for `signal_trades`; not shown.
    wallet_id: int
    related_wallet_id: int | None
    market_id: int | None
    token_id: int | None


@dataclass
class TradeView:
    """One trade as the trade tables show it (`templates/partials/trade_table.html`)."""

    ts: datetime
    tx_hash: str
    wallet_address: str
    market_condition_id: str
    market_title: str | None
    outcome: str | None
    side: str
    price: Decimal
    size: Decimal
    cash_usd: Decimal


def get_signal(conn: Connection, signal_id: int) -> SignalDetail | None:
    """One signal with its features, note and token outcome; `None` if the id does not exist."""
    stmt = (
        select(
            *SIGNAL_COLUMNS,
            signals.c.features,
            signals.c.note,
            signals.c.window_day,
            tokens.c.outcome.label("token_outcome"),
            signals.c.wallet_id,
            signals.c.related_wallet_id,
            signals.c.market_id,
            signals.c.token_id,
        )
        .select_from(SIGNAL_FROM.outerjoin(tokens, tokens.c.id == signals.c.token_id))
        .where(signals.c.id == signal_id)
    )
    r = conn.execute(stmt).first()
    if r is None:
        return None
    values = dict(r._mapping)
    values["reasons"] = _reasons(values["reasons"])
    if not isinstance(values["features"], dict):
        values["features"] = {"value": values["features"]}
    return SignalDetail(**{k: values[k] for k in SignalDetail.__dataclass_fields__})


def feature_rows(features: dict) -> list[tuple[str, str]]:
    """`features` as (name, text) pairs; nested objects become dotted names (`points.fresh`).

    Detectors store JSON only; keys this interface does not know are shown the same way.
    """
    out: list[tuple[str, str]] = []

    def walk(prefix: str, value: object) -> None:
        if isinstance(value, dict) and value:
            for key, inner in value.items():
                walk(f"{prefix}.{key}" if prefix else str(key), inner)
        elif value is None:
            out.append((prefix, "n/a"))
        elif isinstance(value, str):
            out.append((prefix, value))
        else:
            out.append((prefix, json.dumps(value)))

    walk("", features)
    return out


def _trade_views(conn: Connection, conditions: list, limit: int) -> list[TradeView]:
    stmt = (
        select(
            trades.c.ts,
            trades.c.tx_hash,
            wallets.c.address.label("wallet_address"),
            markets.c.condition_id.label("market_condition_id"),
            markets.c.title.label("market_title"),
            tokens.c.outcome,
            trades.c.side,
            trades.c.price,
            trades.c.size,
            trades.c.cash_usd,
        )
        .select_from(
            trades.join(wallets, wallets.c.id == trades.c.wallet_id)
            .join(tokens, tokens.c.id == trades.c.token_id)
            .join(markets, markets.c.id == tokens.c.market_id)
        )
        .where(and_(*conditions))
        .order_by(trades.c.ts.desc(), trades.c.trade_key.desc())
        .limit(limit)
    )
    views = []
    for r in conn.execute(stmt):
        values = dict(r._mapping)
        values["tx_hash"] = "0x" + bytes(values["tx_hash"]).hex()
        values["side"] = "buy" if values["side"] == 1 else "sell"
        views.append(TradeView(**values))
    return views


def signal_trades(conn: Connection, s: SignalDetail, limit: int = 200) -> list[TradeView]:
    """The trades behind a signal, newest first.

    `insider`: the wallet's trades in the signal's token. `wash_self` and `wash_pair`: the
    trades of both wallets in the signal's market on `window_day`. Anything else: none.
    """
    if s.detector == "insider" and s.token_id is not None:
        return _trade_views(
            conn, [trades.c.wallet_id == s.wallet_id, trades.c.token_id == s.token_id], limit
        )
    if s.detector in ("wash_self", "wash_pair") and s.market_id and s.window_day:
        wallet_ids = {s.wallet_id} | ({s.related_wallet_id} if s.related_wallet_id else set())
        start = _day_start(s.window_day)
        market_tokens = select(tokens.c.id).where(tokens.c.market_id == s.market_id)
        return _trade_views(
            conn,
            [
                trades.c.wallet_id.in_(sorted(wallet_ids)),
                trades.c.ts >= start,
                trades.c.ts < start + timedelta(days=1),
                trades.c.token_id.in_(market_tokens.scalar_subquery()),
            ],
            limit,
        )
    return []


def set_review(conn: Connection, signal_id: int, status: str, note: str) -> bool:
    """Set the review status and note of a signal; false when the id no longer exists.

    Only `status` and `note` are written; the detectors never touch them. An empty note is
    stored as NULL, a longer one is cut at 2000 characters (NUL characters are dropped,
    PostgreSQL text cannot hold them).
    """
    if status not in STATUSES:
        raise ValueError(f"unknown status {status!r}")
    note = note.replace("\x00", "")[:NOTE_MAX]
    stmt = (
        signals.update()
        .where(signals.c.id == signal_id)
        .values(status=status, note=note if note.strip() else None)
    )
    return conn.execute(stmt).rowcount == 1
