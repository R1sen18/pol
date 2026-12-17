"""Market metadata and tags from Gamma (spec section 7.2)."""

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import Connection, bindparam, text
from sqlalchemy.dialects.postgresql import insert

from polscan.enrich import EnrichResult, lock_markets
from polscan.polymarket.data_api import batched
from polscan.polymarket.gamma_api import MARKETS_PER_REQUEST, GammaApi
from polscan.polymarket.types import GammaMarket, Tag
from polscan.schema import market_tags, tags

REFRESH_AFTER = timedelta(hours=24)
TRADED_WITHIN = timedelta(days=30)

logger = logging.getLogger(__name__)

# Markets Gamma does not list are asked for again like unresolved ones, but only while
# they are traded: combo markets are never listed, and thousands of new ones appear a day.
_DUE = text(
    """
    SELECT id, condition_id FROM markets
    WHERE meta_fetched_at IS NULL
       OR (meta_fetched_at <= :refresh_before
           AND last_trade_ts >= :traded_since
           AND (gamma_market_id IS NULL OR resolved_at IS NULL))
    ORDER BY meta_fetched_at NULLS FIRST, id
    LIMIT :limit
    """
)

_UPDATE = text(
    """
    UPDATE markets SET
        gamma_market_id = :gamma_market_id,
        title = COALESCE(NULLIF(:title, ''), title),
        slug = COALESCE(NULLIF(:slug, ''), slug),
        event_slug = COALESCE(NULLIF(:event_slug, ''), event_slug),
        start_date = :start_date,
        end_date = :end_date,
        closed = :closed,
        closed_time = :closed_time,
        neg_risk = :neg_risk,
        volume_usd = :volume_usd,
        liquidity_usd = :liquidity_usd,
        resolution_status = COALESCE(:resolution_status, resolution_status),
        event_id = :event_id
    WHERE id = :id
    """
)

_MARK = text("UPDATE markets SET meta_fetched_at = :now WHERE id IN :ids").bindparams(
    bindparam("ids", expanding=True)
)

_DELETE_TAGS = text("DELETE FROM market_tags WHERE market_id = :id")


@dataclass(frozen=True)
class _Fetched:
    """What Gamma answered for one batch of condition ids."""

    markets: dict[str, GammaMarket]
    tags_by_event: dict[int, list[Tag]]


def enrich_markets(
    conn: Connection, gamma: GammaApi, now: datetime, *, limit: int = 500
) -> EnrichResult:
    """Fetch Gamma metadata and tags for due markets.

    `done` is the number of markets Gamma listed and that were stored, `failed` the
    number of batches (one request of 90 markets each) that failed. Every market asked
    about gets `meta_fetched_at = now`, found or not, also when its batch failed, so that
    one bad batch cannot block the queue. A failed batch is logged and writes nothing.
    """
    due = conn.execute(
        _DUE,
        {
            "refresh_before": now - REFRESH_AFTER,
            "traded_since": now - TRADED_WITHIN,
            "limit": limit,
        },
    ).all()
    if not due:
        return EnrichResult(0, 0)
    ids_by_condition = {condition_id: market_id for market_id, condition_id in due}
    failed = 0
    # Every request comes before the first write (see the package docstring).
    fetched: list[_Fetched] = []
    for batch in batched(list(ids_by_condition), MARKETS_PER_REQUEST):
        try:
            fetched.append(_fetch_batch(gamma, batch))
        except Exception as exc:
            logger.exception("market metadata for %d markets failed: %s", len(batch), exc)
            failed += 1

    lock_markets(conn, list(ids_by_condition.values()))
    found = 0
    for answer in fetched:
        try:
            with conn.begin_nested():
                _store_batch(conn, answer, ids_by_condition)
            found += len(answer.markets)
        except Exception as exc:
            logger.exception(
                "storing market metadata for %d markets failed: %s", len(answer.markets), exc
            )
            failed += 1
    conn.execute(_MARK, {"now": now, "ids": list(ids_by_condition.values())})
    return EnrichResult(found, failed)


def _fetch_batch(gamma: GammaApi, batch: Sequence[str]) -> _Fetched:
    wanted = set(batch)
    listed: dict[str, GammaMarket] = {}
    for market in gamma.get_markets(batch):
        if market.condition_id in wanted:
            listed.setdefault(market.condition_id, market)
    event_ids = sorted({m.event_id for m in listed.values() if m.event_id is not None})
    tags_by_event = gamma.get_event_tags(event_ids) if event_ids else {}
    return _Fetched(listed, tags_by_event)


def _store_batch(conn: Connection, answer: _Fetched, ids_by_condition: dict[str, int]) -> None:
    all_tags: dict[int, Tag] = {}
    for event_tags in answer.tags_by_event.values():
        for tag in event_tags:
            all_tags[tag.id] = tag
    if all_tags:
        # In id order, so that two runs at the same time cannot deadlock on `tags`.
        stmt = insert(tags).values(
            [{"id": t.id, "label": t.label, "slug": t.slug} for _, t in sorted(all_tags.items())]
        )
        conn.execute(
            stmt.on_conflict_do_update(
                index_elements=[tags.c.id],
                set_={"label": stmt.excluded.label, "slug": stmt.excluded.slug},
            )
        )

    for condition_id, market in answer.markets.items():
        market_id = ids_by_condition[condition_id]
        conn.execute(
            _UPDATE,
            {
                "id": market_id,
                "gamma_market_id": market.gamma_market_id,
                "title": market.title,
                "slug": market.slug,
                "event_slug": market.event_slug,
                "start_date": market.start_date,
                "end_date": market.end_date,
                "closed": market.closed,
                "closed_time": market.closed_time,
                "neg_risk": market.neg_risk,
                "volume_usd": market.volume_usd,
                "liquidity_usd": market.liquidity_usd,
                "resolution_status": market.resolution_status,
                "event_id": market.event_id,
            },
        )
        conn.execute(_DELETE_TAGS, {"id": market_id})
        tag_ids = {t.id for t in answer.tags_by_event.get(market.event_id, [])}
        if tag_ids:
            conn.execute(
                insert(market_tags).values(
                    [{"market_id": market_id, "tag_id": tag_id} for tag_id in sorted(tag_ids)]
                )
            )
