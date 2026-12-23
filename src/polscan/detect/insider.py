"""Insider-style position detector (spec section 7.3, `detector = insider`).

One signal per wallet and token. Candidates come from `wallet_token_stats`;
`score_insider` is a pure function of one position's inputs, `run_insider`
selects the candidates, gathers their inputs and stores the signals.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import Connection, text

from polscan.detect.config import DetectSettings
from polscan.detect.signals import DetectorResult, Signal, round_half_up, upsert_signals
from polscan.enrich.wallets import STATS_MAX_AGE, request_wallet_stats

DETECTOR = "insider"
MAX_SCORE = 100

# Enrichment stamps `stats_fetched_at` with the time its transaction starts and commits after
# the HTTP calls of up to 20 wallets, so a stamp can be older than `since` when it becomes
# visible. The statistics branch of the candidate query looks back this much further; a
# candidate evaluated twice gets the same result.
STATS_COMMIT_LAG = timedelta(minutes=15)


@dataclass(frozen=True)
class InsiderInput:
    net_cash: Decimal
    buy_cash: Decimal
    buy_shares: Decimal
    first_fill_ts: datetime
    # The wallet's join date, else its first trade in the scanner's data (see `_SELECT`);
    # None when neither says how old the wallet is.
    wallet_origin_ts: datetime | None
    distinct_markets: int
    resolved_at: datetime | None
    # Buy cash inside the two timing windows before `resolved_at`.
    buy_cash_short_window: Decimal
    buy_cash_long_window: Decimal
    deposits_before: Decimal
    final_price: Decimal | None
    # Time from the market's start to its resolution, and the two timing windows cut to
    # their share of it (see `_SELECT`); None while unresolved or without a start date.
    market_lifetime: timedelta | None
    timing_short_window: timedelta | None
    timing_long_window: timedelta | None
    # False when `wallet_origin_ts` is not a join date.
    join_date_known: bool = True


@dataclass(frozen=True)
class InsiderScore:
    score: int
    outcome: str
    points: dict[str, int]
    reasons: list[str]


def _outcome(final_price: Decimal | None) -> str:
    if final_price is None:
        return "open"
    if final_price == 1:
        return "won"
    if final_price == 0:
        return "lost"
    return "split"


def _age_text(age: timedelta) -> str:
    hours = Decimal(age.total_seconds()) / 3600
    if hours < 24:
        return f"{hours:.1f} hours"
    return f"{hours / 24:.1f} days"


def _count(number: str, unit: str) -> str:
    return f"{number} {unit}" if number == "1" else f"{number} {unit}s"


def _span_text(span: timedelta) -> str:
    """A window or lifetime in the unit that fits it: "30 seconds", "24 hours", "5.0 days"."""
    seconds = Decimal(span.total_seconds())
    if seconds < 60:
        return _count(f"{seconds:.0f}", "second")
    if seconds < 3600:
        return _count(f"{seconds / 60:.0f}", "minute")
    hours = seconds / 3600
    if hours >= 96:
        return f"{hours / 24:.1f} days"
    if hours == hours.to_integral_value():
        return _count(f"{hours:.0f}", "hour")
    return f"{hours:.1f} hours"


def _fresh_reason(age: timedelta, join_date_known: bool) -> str:
    """What is known about the wallet's age: an age only when the API gave a join date."""
    if join_date_known:
        return f"Wallet was {_age_text(age)} old at its first fill in this market"
    if age == timedelta(0):
        return (
            "No join date known; the first fill in this market is the wallet's first trade "
            "seen by polscan"
        )
    return (
        f"No join date known; the wallet's first trade seen by polscan was {_age_text(age)} "
        "before its first fill in this market"
    )


def score_insider(x: InsiderInput, cfg: DetectSettings) -> InsiderScore:
    """Points per feature as in the table of spec 7.3; `lost` is scaled by the lost factor."""
    points = dict.fromkeys(("fresh", "concentration", "longshot", "size", "timing", "funding"), 0)
    reasons: list[str] = []

    if x.wallet_origin_ts is not None:
        age = max(x.first_fill_ts - x.wallet_origin_ts, timedelta(0))
        for days, pts in zip(cfg.insider_fresh_days, cfg.insider_fresh_points, strict=True):
            if age <= timedelta(days=days):
                points["fresh"] = pts
                reasons.append(_fresh_reason(age, x.join_date_known))
                break

    for limit, pts in zip(
        cfg.insider_concentration_markets, cfg.insider_concentration_points, strict=True
    ):
        if x.distinct_markets <= limit:
            points["concentration"] = pts
            reasons.append(f"Wallet has traded in {x.distinct_markets} distinct market(s)")
            break

    if x.buy_shares > 0:
        price = x.buy_cash / x.buy_shares
        for limit, pts in zip(
            cfg.insider_longshot_prices, cfg.insider_longshot_points, strict=True
        ):
            if price <= limit:
                points["longshot"] = pts
                reasons.append(f"Bought at an average price of {price:.3f}")
                break

    for limit, pts in zip(cfg.insider_size_cash, cfg.insider_size_points, strict=True):
        if x.net_cash >= limit:
            points["size"] = pts
            reasons.append(f"Net cash in this position is {x.net_cash:,.0f} USDC")
            break

    if (
        x.resolved_at is not None
        and x.buy_cash > 0
        and x.market_lifetime is not None
        and x.timing_short_window is not None
        and x.timing_long_window is not None
    ):
        windows = zip(
            cfg.insider_timing_hours,
            cfg.insider_timing_lifetime_share,
            (x.timing_short_window, x.timing_long_window),
            (x.buy_cash_short_window, x.buy_cash_long_window),
            cfg.insider_timing_points,
            strict=True,
        )
        for hours, lifetime_share, window, cash, pts in windows:
            share = cash / x.buy_cash
            if share >= cfg.insider_timing_share:
                points["timing"] = pts
                reason = (
                    f"{share:.0%} of the buy cash was spent within {_span_text(window)} "
                    "before resolution"
                )
                if window < timedelta(hours=hours):
                    reason += (
                        f", the last {lifetime_share:.0%} of the {_span_text(x.market_lifetime)} "
                        "between the market's start and its resolution"
                    )
                reasons.append(reason)
                break

    if x.buy_cash > 0 and x.deposits_before >= cfg.insider_funding_share * x.buy_cash:
        points["funding"] = cfg.insider_funding_points
        reasons.append(
            f"Deposits of {x.deposits_before:,.0f} USDC in the {cfg.insider_funding_hours} hours "
            f"before the first fill ({x.deposits_before / x.buy_cash:.0%} of the buy cash)"
        )

    outcome = _outcome(x.final_price)
    total = Decimal(sum(points.values()))
    if outcome == "lost":
        total *= cfg.insider_lost_factor
    return InsiderScore(min(MAX_SCORE, round_half_up(total)), outcome, points, reasons)


# Candidate keys. With `since`, only rows changed since then, through any of the three paths
# (the row itself, its token's resolution, its wallet's statistics); each branch starts from
# an indexed or small set and reaches wallet_token_stats by its primary key or token index.
# The statistics branch looks back STATS_COMMIT_LAG further than the other two.
_CHANGED_SINCE = """
changed AS (
    SELECT wallet_id, token_id FROM wallet_token_stats WHERE updated_at >= :since
    UNION
    SELECT s.wallet_id, s.token_id
    FROM tokens k JOIN wallet_token_stats s ON s.token_id = k.id
    WHERE k.resolved_recorded_at >= :since
    UNION
    SELECT s.wallet_id, s.token_id
    FROM wallets w JOIN wallet_token_stats s ON s.wallet_id = w.id
    WHERE w.stats_fetched_at >= :stats_since
),
cand AS (
    SELECT c.wallet_id, c.token_id
    FROM changed c
    JOIN wallet_token_stats s ON s.wallet_id = c.wallet_id AND s.token_id = c.token_id
    WHERE s.buy_cash - s.sell_cash >= :min_net
    UNION
    SELECT c.wallet_id, c.token_id
    FROM changed c
    JOIN signalled g ON g.wallet_id = c.wallet_id AND g.token_id = c.token_id
)
"""

_ALL = """
cand AS (
    SELECT wallet_id, token_id FROM wallet_token_stats WHERE buy_cash - sell_cash >= :min_net
    UNION
    SELECT wallet_id, token_id FROM signalled
)
"""

_SELECT = """
WITH signalled AS (
    SELECT wallet_id, token_id FROM signals WHERE detector = :detector AND token_id IS NOT NULL
),
{cand},
own_markets AS (
    -- markets in the scanner's own data, for wallets without `distinct_markets` or without
    -- a join date: once per wallet, not once per candidate
    SELECT s2.wallet_id, CAST(count(DISTINCT k2.market_id) AS integer) AS n
    FROM wallet_token_stats s2 JOIN tokens k2 ON k2.id = s2.token_id
    WHERE s2.wallet_id IN (
        SELECT c.wallet_id FROM cand c JOIN wallets w ON w.id = c.wallet_id
        WHERE w.distinct_markets IS NULL OR w.join_date IS NULL
    )
    GROUP BY s2.wallet_id
)
SELECT q.*,
       -- Without a join date the wallet's first trade in the scanner's data stands for its
       -- start, but only when the API reports no more markets than the scanner has seen:
       -- otherwise the wallet has a history before the scanner's data and its age is unknown.
       -- A wallet without statistics (unknown to the API, or a failed fetch) has no such
       -- count and keeps the fallback.
       CASE WHEN q.join_date IS NOT NULL THEN q.join_date
            WHEN q.api_markets > q.own_markets THEN NULL
            ELSE COALESCE(q.first_trade_ts, q.first_fill_ts)
       END AS wallet_origin_ts,
       q.join_date IS NOT NULL AS join_date_known,
       CASE WHEN q.timing_short_window IS NULL THEN 0 ELSE (
           SELECT COALESCE(sum(t.cash_usd), 0) FROM trades t
           WHERE t.wallet_id = q.wallet_id AND t.token_id = q.token_id AND t.side = 1
             AND t.ts >= q.resolved_at - q.timing_short_window AND t.ts <= q.resolved_at
       ) END AS buy_cash_short_window,
       CASE WHEN q.timing_long_window IS NULL THEN 0 ELSE (
           SELECT COALESCE(sum(t.cash_usd), 0) FROM trades t
           WHERE t.wallet_id = q.wallet_id AND t.token_id = q.token_id AND t.side = 1
             AND t.ts >= q.resolved_at - q.timing_long_window AND t.ts <= q.resolved_at
       ) END AS buy_cash_long_window,
       (
           SELECT COALESCE(sum(d.usdc), 0) FROM wallet_deposits d
           WHERE d.wallet_id = q.wallet_id
             AND d.ts >= q.first_fill_ts - :funding_window AND d.ts <= q.first_fill_ts
       ) AS deposits_before
FROM (
    -- A timing window is its full length or its share of the market's lifetime, whichever
    -- is shorter: in a market that runs for a day, a buy 20 hours before resolution is not
    -- late. Without a lifetime (unresolved, no start date, or a start date that is not
    -- before the resolution) there is no window.
    SELECT p.*,
           CASE WHEN p.market_lifetime IS NOT NULL THEN LEAST(
               :window_short, p.market_lifetime * CAST(:share_short AS double precision)
           ) END AS timing_short_window,
           CASE WHEN p.market_lifetime IS NOT NULL THEN LEAST(
               :window_long, p.market_lifetime * CAST(:share_long AS double precision)
           ) END AS timing_long_window
    FROM (
        SELECT s.wallet_id, s.token_id, k.market_id,
               s.buy_cash, s.buy_shares, s.buy_cash - s.sell_cash AS net_cash,
               COALESCE(s.first_ts, s.last_ts, s.updated_at) AS first_fill_ts,
               w.join_date, w.first_trade_ts, w.stats_fetched_at,
               COALESCE(w.distinct_markets, o.n) AS distinct_markets,
               w.distinct_markets AS api_markets, o.n AS own_markets,
               m.resolved_at, k.final_price,
               CASE WHEN m.resolved_at > m.start_date THEN m.resolved_at - m.start_date
               END AS market_lifetime
        FROM cand c
        JOIN wallet_token_stats s ON s.wallet_id = c.wallet_id AND s.token_id = c.token_id
        JOIN wallets w ON w.id = s.wallet_id
        JOIN tokens k ON k.id = s.token_id
        JOIN markets m ON m.id = k.market_id
        LEFT JOIN own_markets o ON o.wallet_id = s.wallet_id
    ) p
) q
ORDER BY q.wallet_id, q.token_id
"""


def _json(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, timedelta):
        return _span_text(value)
    return value


def _stats_fresh(fetched_at: datetime | None, now: datetime) -> bool:
    return fetched_at is not None and fetched_at >= now - STATS_MAX_AGE


def run_insider(
    conn: Connection, cfg: DetectSettings, now: datetime, since: datetime | None
) -> DetectorResult:
    """Evaluate the changed candidates and store their signals."""
    short_hours, long_hours = cfg.insider_timing_hours
    share_short, share_long = cfg.insider_timing_lifetime_share
    sql = _SELECT.format(cand=_ALL if since is None else _CHANGED_SINCE)
    params = {
        "detector": DETECTOR,
        "min_net": cfg.insider_min_net_cash,
        "window_short": timedelta(hours=short_hours),
        "window_long": timedelta(hours=long_hours),
        "share_short": share_short,
        "share_long": share_long,
        "funding_window": timedelta(hours=cfg.insider_funding_hours),
    }
    if since is not None:
        params["since"] = since
        params["stats_since"] = since - STATS_COMMIT_LAG
    rows = conn.execute(text(sql), params).all()

    result = DetectorResult(candidates=len(rows))
    to_request: dict[int, None] = {}  # insertion-ordered set
    out: list[Signal] = []
    for r in rows:
        below_min = r.net_cash < cfg.insider_min_net_cash
        if not below_min and not _stats_fresh(r.stats_fetched_at, now):
            result.waiting += 1
            to_request[r.wallet_id] = None
            continue
        x = InsiderInput(
            net_cash=r.net_cash,
            buy_cash=r.buy_cash,
            buy_shares=r.buy_shares,
            first_fill_ts=r.first_fill_ts,
            wallet_origin_ts=r.wallet_origin_ts,
            distinct_markets=r.distinct_markets,
            resolved_at=r.resolved_at,
            buy_cash_short_window=r.buy_cash_short_window,
            buy_cash_long_window=r.buy_cash_long_window,
            deposits_before=r.deposits_before,
            final_price=r.final_price,
            market_lifetime=r.market_lifetime,
            timing_short_window=r.timing_short_window,
            timing_long_window=r.timing_long_window,
            join_date_known=r.join_date_known,
        )
        s = score_insider(x, cfg)
        score, reasons = s.score, s.reasons
        if below_min:
            # The position was sold down: score 0 removes an unreviewed signal, downgrades a
            # reviewed one.
            score = 0
            reasons = [
                f"Net cash in this position is {r.net_cash:,.0f} USDC, below the minimum of "
                f"{cfg.insider_min_net_cash:,.0f} USDC"
            ]
        features = {name: _json(getattr(x, name)) for name in x.__dataclass_fields__}
        features["points"] = s.points
        out.append(
            Signal(
                detector=DETECTOR,
                dedup_key=f"{r.wallet_id}:{r.token_id}",
                wallet_id=r.wallet_id,
                score=score,
                features=features,
                reasons=reasons,
                market_id=r.market_id,
                token_id=r.token_id,
                outcome=s.outcome,
            )
        )
        result.evaluated += 1

    result.signals = upsert_signals(conn, out, now)
    # Last, so that the wallet row locks it takes are held only until the commit that follows
    # and not for the whole signal upsert (the ingest loop updates the same rows).
    if to_request:
        request_wallet_stats(conn, list(to_request), now)
    return result
