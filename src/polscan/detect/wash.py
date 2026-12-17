"""Wash and self trading detector (spec section 7.3).

One signal per wallet pair and UTC day, from `pair_daily` summed over markets.
Self (`wash_self`): a wallet on both sides of its own fills. Pair
(`wash_pair`): two wallets whose paired cash that day is mostly with each
other. The share condition (the pair's cash divided by each wallet's total
paired cash that day) separates such pairs from market makers, who trade with
very many counterparties.
"""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Connection, text

from polscan.detect.config import DetectSettings
from polscan.detect.signals import (
    STORE_MIN_SCORE,
    DetectorResult,
    Signal,
    round_half_up,
    upsert_signals,
)

SELF_BASE_POINTS = 60
SELF_CASH_POINTS = 40
PAIR_BASE_POINTS = 50
PAIR_SHARE_POINTS = 25
PAIR_CASH_POINTS = 25
MAX_SCORE = 100
SHARE_DIGITS = Decimal("0.0001")

# Candidates of one day: pairs that pass the fill and cash minimums, and pairs that already have
# a signal for that day (they are evaluated again, and scored 0 when they no longer qualify).
# A wallet's total paired cash is read through the indexes (day, wallet_lo, ...) and
# (day, wallet_hi) for the candidate wallets only; a self-trade row is counted once.
_CANDIDATES_SQL = text(
    """
    WITH known AS (
        SELECT wallet_id AS lo, related_wallet_id AS hi
        FROM signals
        WHERE detector IN ('wash_self', 'wash_pair') AND window_day = :day
    ),
    pairs AS (
        SELECT wallet_lo, wallet_hi,
               sum(n_fills) AS n_fills,
               sum(cash_usd) AS cash,
               count(*) AS markets,
               (array_agg(market_id ORDER BY cash_usd DESC, market_id))[1] AS market_id
        FROM pair_daily
        WHERE day = :day
        GROUP BY wallet_lo, wallet_hi
        HAVING (wallet_lo = wallet_hi AND sum(cash_usd) >= :self_min_cash)
            OR (wallet_lo <> wallet_hi
                AND sum(n_fills) >= :pair_min_fills
                AND sum(cash_usd) >= :pair_min_cash)
            OR (wallet_lo, wallet_hi) IN (SELECT lo, hi FROM known)
    ),
    candidate_wallets AS (
        SELECT wallet_lo AS wallet_id FROM pairs
        UNION
        SELECT wallet_hi FROM pairs
    ),
    totals AS (
        SELECT w.wallet_id,
               coalesce((SELECT sum(p.cash_usd) FROM pair_daily p
                         WHERE p.day = :day AND p.wallet_lo = w.wallet_id), 0)
             + coalesce((SELECT sum(p.cash_usd) FROM pair_daily p
                         WHERE p.day = :day AND p.wallet_hi = w.wallet_id
                           AND p.wallet_lo <> w.wallet_id), 0) AS total
        FROM candidate_wallets w
    )
    SELECT p.wallet_lo, p.wallet_hi, p.n_fills, p.cash, p.markets, p.market_id,
           t_lo.total AS total_lo, t_hi.total AS total_hi,
           EXISTS (SELECT 1 FROM known k
                   WHERE k.lo = p.wallet_lo AND k.hi = p.wallet_hi) AS known
    FROM pairs p
    JOIN totals t_lo ON t_lo.wallet_id = p.wallet_lo
    JOIN totals t_hi ON t_hi.wallet_id = p.wallet_hi
    ORDER BY p.wallet_lo, p.wallet_hi
    """
)


@dataclass(frozen=True)
class _Pair:
    wallet_lo: int
    wallet_hi: int
    n_fills: int
    cash: Decimal
    markets: int
    market_id: int
    total_lo: Decimal
    total_hi: Decimal
    known: bool


def score_wash_self(cash: Decimal, cfg: DetectSettings) -> int:
    """`60 + 40 * min(1, cash / full_cash)`."""
    cash_term = SELF_CASH_POINTS * min(Decimal(1), cash / cfg.wash_self_full_cash)
    return max(0, min(MAX_SCORE, round_half_up(SELF_BASE_POINTS + cash_term)))


def score_wash_pair(min_share: Decimal, cash: Decimal, cfg: DetectSettings) -> int:
    """`50 + 25 * (min_share - 0.5) / 0.5 + 25 * min(1, cash / full_cash)`.

    0.5 is `wash_pair_min_share`; the share term grows from 0 at that minimum to 25 at share 1.
    """
    floor = cfg.wash_pair_min_share
    if floor < 1:
        share_term = PAIR_SHARE_POINTS * (min_share - floor) / (1 - floor)
    else:
        share_term = Decimal(PAIR_SHARE_POINTS)
    cash_term = PAIR_CASH_POINTS * min(Decimal(1), cash / cfg.wash_pair_full_cash)
    return max(0, min(MAX_SCORE, round_half_up(PAIR_BASE_POINTS + share_term + cash_term)))


def _share(cash: Decimal, total: Decimal) -> Decimal:
    return cash / total if total > 0 else Decimal(0)


def _evaluate(p: _Pair, cfg: DetectSettings, day: date) -> Signal:
    share_lo = _share(p.cash, p.total_lo)
    share_hi = _share(p.cash, p.total_hi)
    market_word = "market" if p.markets == 1 else "markets"
    fill_word = "fill" if p.n_fills == 1 else "fills"
    if p.wallet_lo == p.wallet_hi:
        detector = "wash_self"
        qualifies = p.cash >= cfg.wash_self_min_cash
        score = score_wash_self(p.cash, cfg) if qualifies else 0
        reasons = [
            f"Wallet was on both sides of {p.n_fills} {fill_word} worth {p.cash:,.2f} USD"
            f" on {day} in {p.markets} {market_word}",
            f"These fills were {share_lo:.2f} of the wallet's paired cash that day",
        ]
    else:
        detector = "wash_pair"
        min_share = min(share_lo, share_hi)
        qualifies = (
            p.n_fills >= cfg.wash_pair_min_fills
            and p.cash >= cfg.wash_pair_min_cash
            and min_share >= cfg.wash_pair_min_share
        )
        score = score_wash_pair(min_share, p.cash, cfg) if qualifies else 0
        reasons = [
            f"The two wallets were on opposite sides of {p.n_fills} {fill_word} worth"
            f" {p.cash:,.2f} USD on {day} in {p.markets} {market_word}",
            f"These fills were {share_lo:.2f} of the first wallet's paired cash that day"
            f" and {share_hi:.2f} of the second wallet's",
        ]
    return Signal(
        detector=detector,
        dedup_key=f"{p.wallet_lo}:{p.wallet_hi}:{day}",
        wallet_id=p.wallet_lo,
        related_wallet_id=p.wallet_hi,
        market_id=p.market_id,
        window_day=day,
        score=score,
        features={
            "n_fills": p.n_fills,
            "cash": str(p.cash),
            "share_lo": str(share_lo.quantize(SHARE_DIGITS)),
            "share_hi": str(share_hi.quantize(SHARE_DIGITS)),
            "markets": p.markets,
        },
        reasons=reasons,
    )


def run_wash(conn: Connection, cfg: DetectSettings, day: date, now: datetime) -> DetectorResult:
    """Evaluate the wallet pairs of one UTC day of `pair_daily` and store their signals."""
    rows = conn.execute(
        _CANDIDATES_SQL,
        {
            "day": day,
            "self_min_cash": cfg.wash_self_min_cash,
            "pair_min_fills": cfg.wash_pair_min_fills,
            "pair_min_cash": cfg.wash_pair_min_cash,
        },
    ).all()
    pairs = [_Pair(**r._mapping) for r in rows]
    evaluated = [(p, _evaluate(p, cfg, day)) for p in pairs]
    # Most candidates fail the share condition. The store reads one row for every signal below
    # its minimum score, so it gets those only when a signal is stored for the pair.
    signals = [s for p, s in evaluated if s.score >= STORE_MIN_SCORE or p.known]
    counts = upsert_signals(conn, signals, now)
    return DetectorResult(candidates=len(pairs), evaluated=len(evaluated), signals=counts)
