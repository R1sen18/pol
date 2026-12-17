"""Token resolutions from `/v2/tokens` and resolution times from `/v2/resolutions`.

Only the token row decides whether a token is resolved: `/v2/resolutions` can report a
condition as resolved minutes before `/v2/tokens` does (spec section 7.2).
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import Connection, bindparam, text

from polscan.polymarket.data_api import TOKENS_PER_REQUEST, DataApi

TRADED_WITHIN = timedelta(days=30)
NEAR_INTERVAL = timedelta(minutes=10)
FAR_INTERVAL = timedelta(hours=6)
# Markets whose end date is less than this far away (or past, or unknown) are checked often.
NEAR_END = timedelta(days=1)

logger = logging.getLogger(__name__)

_DUE = text(
    """
    SELECT m.id, m.condition_id, CAST(t.token_id AS text)
    FROM tokens t JOIN markets m ON m.id = t.market_id
    WHERE NOT t.resolved
      AND m.condition_id ~ '^0x[0-9a-f]{64}$'
      AND m.last_trade_ts >= :traded_since
      AND (m.resolution_checked_at IS NULL
           OR m.resolution_checked_at <= CASE
                WHEN m.end_date IS NULL OR m.end_date <= :near_end THEN :near_before
                ELSE :far_before END)
    ORDER BY m.resolution_checked_at NULLS FIRST, m.id, t.token_id
    LIMIT :limit
    """
)

_RESOLVE_TOKEN = text(
    """
    UPDATE tokens SET resolved = true, final_price = :final_price, resolved_recorded_at = :now
    WHERE token_id = CAST(:token_id AS numeric) AND NOT resolved
    """
)

# The reader's time wins; a fallback (closed_time, then now) only fills an empty column.
_RESOLVE_MARKET = text(
    """
    UPDATE markets SET
        resolution_status = COALESCE(:status, resolution_status, 'resolved'),
        resolved_at = COALESCE(CAST(:resolved_at AS timestamptz), resolved_at, closed_time, :now)
    WHERE id = :id
    """
)

_MARK = text("UPDATE markets SET resolution_checked_at = :now WHERE id IN :ids").bindparams(
    bindparam("ids", expanding=True)
)


@dataclass
class _Market:
    id: int
    condition_id: str
    token_ids: list[str] = field(default_factory=list)


def enrich_resolutions(
    conn: Connection, data_api: DataApi, now: datetime, *, limit: int = 1000
) -> int:
    """Poll due unresolved tokens; returns the number of tokens newly resolved.

    Every market asked about gets `resolution_checked_at = now`, also when its batch
    failed, so that one bad batch waits for its interval instead of blocking the queue.
    A failed batch is logged and the other batches still run; the first error is raised
    at the end.
    """
    markets = _due_markets(conn, now, limit)
    resolved = 0
    first_error: Exception | None = None
    for batch in _batches(markets):
        try:
            with conn.begin_nested():
                resolved += _check_batch(conn, data_api, batch, now)
        except Exception as exc:
            logger.exception("resolution check for %d markets failed: %s", len(batch), exc)
            first_error = first_error or exc
        conn.execute(_MARK, {"now": now, "ids": [m.id for m in batch]})
    if first_error is not None:
        raise first_error
    return resolved


def _due_markets(conn: Connection, now: datetime, limit: int) -> list[_Market]:
    rows = conn.execute(
        _DUE,
        {
            "traded_since": now - TRADED_WITHIN,
            "near_end": now + NEAR_END,
            "near_before": now - NEAR_INTERVAL,
            "far_before": now - FAR_INTERVAL,
            "limit": limit + 1,
        },
    ).all()
    if len(rows) > limit:
        extra, rows = rows[limit], rows[:limit]
        # The limit cut the last market's tokens: leave it whole for the next run,
        # unless it is the only market (a market with more tokens than the limit).
        if extra[0] == rows[-1][0] and rows[0][0] != extra[0]:
            rows = [r for r in rows if r[0] != extra[0]]
    markets: dict[int, _Market] = {}
    for market_id, condition_id, token_id in rows:
        markets.setdefault(market_id, _Market(market_id, condition_id)).token_ids.append(token_id)
    return list(markets.values())


def _batches(markets: Sequence[_Market]) -> list[list[_Market]]:
    """Whole markets, at most one `/v2/tokens` request of token ids per batch."""
    batches: list[list[_Market]] = []
    current: list[_Market] = []
    size = 0
    for market in markets:
        if current and size + len(market.token_ids) > TOKENS_PER_REQUEST:
            batches.append(current)
            current, size = [], 0
        current.append(market)
        size += len(market.token_ids)
    if current:
        batches.append(current)
    return batches


def _check_batch(conn: Connection, data_api: DataApi, batch: list[_Market], now: datetime) -> int:
    market_of_token = {t: m for m in batch for t in m.token_ids}
    newly_resolved = 0
    changed: dict[int, _Market] = {}
    for info in data_api.get_tokens(list(market_of_token)):
        market = market_of_token.get(info.token_id)
        if market is None or not info.resolved or info.final_price is None:
            continue
        result = conn.execute(
            _RESOLVE_TOKEN,
            {"token_id": info.token_id, "final_price": info.final_price, "now": now},
        )
        if result.rowcount:
            newly_resolved += 1
            changed[market.id] = market
    if not changed:
        return 0
    infos = {
        r.condition_id: r
        for r in data_api.get_resolutions([m.condition_id for m in changed.values()])
    }
    for market in changed.values():
        info = infos.get(market.condition_id)
        conn.execute(
            _RESOLVE_MARKET,
            {
                "id": market.id,
                "status": info.status if info else None,
                "resolved_at": info.resolved_at if info else None,
                "now": now,
            },
        )
    return newly_resolved
