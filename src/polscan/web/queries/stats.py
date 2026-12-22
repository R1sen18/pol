"""Statistics queries: volume by tag, per day and per market, and signals by tag.

Volume is read from `market_daily`, never from `trades`. The page queries share one
aggregation of the window (`_per_market`). That table holds the sum of the
sizes of all trade rows; every fill is stored once for the taker and once for each maker, so
the shares matched are half of that sum. Polymarket reports the same figure as the volume of
a market (see `docs/reference/polymarket/api-notes.md`).

A window of N days is the current UTC day and the N - 1 days before it.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

from sqlalchemy import Connection, and_, column, exists, func, not_, or_, select, table, text

from polscan.schema import market_daily, market_tags, markets, signals, tags
from polscan.web.queries.signals import OPEN_STATUSES

# The periods the statistics pages offer, in days.
WINDOWS = (1, 7, 30, 90)
DEFAULT_WINDOW = 7
TAG_LIMIT = 50
MARKET_LIMIT = 100
# Tags that record how Polymarket lists or rewards a market, not what it is about. They are
# left out of every statistic by tag.
HIDDEN_TAG_SLUGS = ("hide-from-new",)
HIDDEN_TAG_SLUG_PREFIXES = ("earn-", "rewards-")
HIDDEN_TAGS_NOTE = "Hide From New, Earn ..., Rewards ..."


@dataclass
class Totals:
    volume: Decimal
    trade_rows: int
    markets: int
    tagged_volume: Decimal  # volume of the markets that carry at least one shown tag
    signals: int


@dataclass
class TagVolume:
    tag_id: int
    label: str
    slug: str
    markets: int
    volume: Decimal
    trade_rows: int
    signals: int


@dataclass
class TagSignals:
    label: str
    slug: str
    total: int
    by_detector: dict[str, int]


@dataclass
class MarketVolume:
    condition_id: str
    title: str | None
    closed: bool
    volume: Decimal
    trade_rows: int
    open_signals: int


def first_day(days: int, now: datetime) -> date:
    return now.astimezone(UTC).date() - timedelta(days=days - 1)


def window_days(days: int, now: datetime) -> list[date]:
    first = first_day(days, now)
    return [first + timedelta(days=i) for i in range(days)]


def _in_window(days: int, now: datetime):
    return market_daily.c.day.between(first_day(days, now), now.astimezone(UTC).date())


def _created_in_window(days: int, now: datetime):
    start = datetime.combine(first_day(days, now), time(0), tzinfo=UTC)
    return and_(signals.c.created_at >= start, signals.c.created_at <= now)


def _shown_tag():
    hidden = or_(
        tags.c.slug.in_(HIDDEN_TAG_SLUGS),
        *(func.starts_with(tags.c.slug, prefix) for prefix in HIDDEN_TAG_SLUG_PREFIXES),
    )
    return and_(tags.c.slug.is_not(None), tags.c.label.is_not(None), not_(hidden))


def _volume(shares) -> Decimal:
    return Decimal(shares or 0) / 2


def _per_market(conn: Connection, days: int, now: datetime):
    """Row shares and trade rows per market in the window: `market_id`, `shares`, `n_rows`.

    Aggregating the window is the expensive part of these pages (about 0.4 seconds for 90
    days), and the statistics page needs the result three times. It is therefore built once
    per transaction as a temporary table, which PostgreSQL drops at commit or rollback.
    """
    first, last = first_day(days, now), now.astimezone(UTC).date()
    name = f"stats_window_{first:%Y%m%d}_{last:%Y%m%d}"  # digits only
    if conn.execute(select(func.to_regclass(f"pg_temp.{name}"))).scalar_one() is None:
        conn.execute(
            text(
                f"CREATE TEMPORARY TABLE {name} ON COMMIT DROP AS "
                "SELECT market_id, sum(shares) AS shares, sum(n_rows) AS n_rows "
                "FROM market_daily WHERE day BETWEEN :first AND :last GROUP BY market_id"
            ),
            {"first": first, "last": last},
        )
        conn.execute(text(f"ANALYZE {name}"))  # a new temporary table has no statistics
    return table(name, column("market_id"), column("shares"), column("n_rows"))


def totals(conn: Connection, days: int, *, now: datetime) -> Totals:
    per_market = _per_market(conn, days, now)
    tagged = exists().where(
        market_tags.c.market_id == per_market.c.market_id,
        tags.c.id == market_tags.c.tag_id,
        _shown_tag(),
    )
    shares, n_rows, n_markets, tagged_shares = conn.execute(
        select(
            func.sum(per_market.c.shares),
            func.sum(per_market.c.n_rows),
            func.count(),
            func.sum(per_market.c.shares).filter(tagged),
        )
    ).one()
    n_signals = conn.execute(
        select(func.count()).select_from(signals).where(_created_in_window(days, now))
    ).scalar_one()
    return Totals(
        volume=_volume(shares),
        trade_rows=int(n_rows or 0),
        markets=n_markets,
        tagged_volume=_volume(tagged_shares),
        signals=n_signals,
    )


def volume_by_tag(
    conn: Connection, days: int, *, now: datetime, limit: int = TAG_LIMIT
) -> list[TagVolume]:
    """The `limit` tags with the highest volume in the window.

    A market counts for each of its tags, so the rows overlap and do not add up to the total.
    `signals` counts the signals created in the window on markets with the tag.
    """
    per_market = _per_market(conn, days, now)
    shares = func.sum(per_market.c.shares)
    stmt = (
        select(
            tags.c.id,
            tags.c.label,
            tags.c.slug,
            func.count().label("markets"),
            shares.label("shares"),
            func.sum(per_market.c.n_rows).label("n_rows"),
        )
        .select_from(
            per_market.join(market_tags, market_tags.c.market_id == per_market.c.market_id).join(
                tags, tags.c.id == market_tags.c.tag_id
            )
        )
        .where(_shown_tag())
        .group_by(tags.c.id, tags.c.label, tags.c.slug)
        .order_by(shares.desc(), tags.c.slug, tags.c.id)
        .limit(limit)
    )
    rows = conn.execute(stmt).all()
    n_signals = dict(
        conn.execute(
            select(market_tags.c.tag_id, func.count())
            .select_from(signals.join(market_tags, market_tags.c.market_id == signals.c.market_id))
            .where(_created_in_window(days, now), market_tags.c.tag_id.in_([r.id for r in rows]))
            .group_by(market_tags.c.tag_id)
        ).all()
    )
    return [
        TagVolume(
            tag_id=r.id,
            label=r.label,
            slug=r.slug,
            markets=r.markets,
            volume=_volume(r.shares),
            trade_rows=int(r.n_rows),
            signals=n_signals.get(r.id, 0),
        )
        for r in rows
    ]


def volume_per_day(
    conn: Connection, days: int, *, now: datetime
) -> list[tuple[date, Decimal, int]]:
    """(UTC day, volume, trade rows) for every day of the window, zeros included."""
    found = {
        day: (_volume(shares), int(n_rows))
        for day, shares, n_rows in conn.execute(
            select(
                market_daily.c.day,
                func.sum(market_daily.c.shares),
                func.sum(market_daily.c.n_rows),
            )
            .where(_in_window(days, now))
            .group_by(market_daily.c.day)
        )
    }
    return [(day, *found.get(day, (Decimal(0), 0))) for day in window_days(days, now)]


def tag_volume_per_day(
    conn: Connection, tag_ids: list[int], days: int, *, now: datetime
) -> dict[int, list[tuple[date, Decimal]]]:
    """Per tag in `tag_ids` (in that order): (UTC day, volume) for every day of the window."""
    if not tag_ids:
        return {}
    found: dict[tuple[int, date], Decimal] = {
        (tag_id, day): _volume(shares)
        for tag_id, day, shares in conn.execute(
            select(market_tags.c.tag_id, market_daily.c.day, func.sum(market_daily.c.shares))
            .select_from(
                market_daily.join(market_tags, market_tags.c.market_id == market_daily.c.market_id)
            )
            .where(_in_window(days, now), market_tags.c.tag_id.in_(tag_ids))
            .group_by(market_tags.c.tag_id, market_daily.c.day)
        )
    }
    span = window_days(days, now)
    return {
        tag_id: [(day, found.get((tag_id, day), Decimal(0))) for day in span] for tag_id in tag_ids
    }


def signals_by_tag(
    conn: Connection, days: int, *, now: datetime, limit: int = 10
) -> list[TagSignals]:
    """The `limit` tags with the most signals created in the window, with counts per detector.

    A signal counts for each tag of its market; signals without a market are left out.
    """
    stmt = (
        select(tags.c.slug, tags.c.label, signals.c.detector, func.count())
        .select_from(
            signals.join(market_tags, market_tags.c.market_id == signals.c.market_id).join(
                tags, tags.c.id == market_tags.c.tag_id
            )
        )
        .where(_created_in_window(days, now), _shown_tag())
        .group_by(tags.c.slug, tags.c.label, signals.c.detector)
    )
    by_tag: dict[tuple[str, str], dict[str, int]] = {}
    for slug, label, detector, n in conn.execute(stmt):
        by_tag.setdefault((slug, label), {})[detector] = n
    rows = [
        TagSignals(label=label, slug=slug, total=sum(counts.values()), by_detector=counts)
        for (slug, label), counts in by_tag.items()
    ]
    rows.sort(key=lambda r: (-r.total, r.slug, r.label))
    return rows[:limit]


def tag_label(conn: Connection, slug: str) -> str | None:
    """The label of the tag with this slug; `None` if there is none."""
    return conn.execute(
        select(tags.c.label).where(tags.c.slug == slug).order_by(tags.c.id).limit(1)
    ).scalar_one_or_none()


def top_markets(
    conn: Connection,
    days: int,
    *,
    now: datetime,
    tag: str | None = None,
    limit: int = MARKET_LIMIT,
) -> list[MarketVolume]:
    """The `limit` markets with the highest volume in the window, optionally of one tag (slug).

    `open_signals` counts the signals on the market with status `new` or `watching`.
    """
    per_market = _per_market(conn, days, now)
    ranked = (
        select(per_market.c.market_id, per_market.c.shares, per_market.c.n_rows)
        .order_by(per_market.c.shares.desc(), per_market.c.market_id)
        .limit(limit)
    )
    if tag is not None:
        ranked = ranked.where(
            exists().where(
                market_tags.c.market_id == per_market.c.market_id,
                tags.c.id == market_tags.c.tag_id,
                tags.c.slug == tag,
            )
        )
    ranked = ranked.subquery()
    open_signals = (
        select(func.count())
        .where(signals.c.market_id == markets.c.id, signals.c.status.in_(OPEN_STATUSES))
        .scalar_subquery()
    )
    stmt = (
        select(
            markets.c.condition_id,
            markets.c.title,
            markets.c.closed,
            ranked.c.shares,
            ranked.c.n_rows,
            open_signals.label("open_signals"),
        )
        .select_from(ranked.join(markets, markets.c.id == ranked.c.market_id))
        .order_by(ranked.c.shares.desc(), ranked.c.market_id)
    )
    return [
        MarketVolume(
            condition_id=r.condition_id,
            title=r.title,
            closed=r.closed,
            volume=_volume(r.shares),
            trade_rows=int(r.n_rows),
            open_signals=r.open_signals,
        )
        for r in conn.execute(stmt)
    ]
