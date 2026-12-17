"""Abnormally successful wallet detector (spec section 7.3, `detector = skill`).

A wallet's resolved positions, one per event, are compared with the win
probabilities implied by its average buy prices: with `p` the price of each
position, `expected = sum(p)`, `variance = sum(p * (1 - p))` and
`z = (wins - expected) / sqrt(variance)`. One signal per wallet.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from sqlalchemy import Connection, text

from polscan.detect.config import DetectSettings
from polscan.detect.signals import DetectorResult, Signal, round_half_up, upsert_signals

DETECTOR = "skill"

# Score formula `SCORE_AT_MIN_Z + SCORE_PER_Z * (z - skill_min_z)`, clamped to 0..100.
SCORE_AT_MIN_Z = 50
SCORE_PER_Z = 10
MAX_SCORE = 100


@dataclass(frozen=True)
class SkillPosition:
    price: Decimal
    won: bool
    profit: Decimal


@dataclass(frozen=True)
class SkillScore:
    score: int
    z: float
    positions: int
    wins: int
    expected_wins: float
    profit: Decimal


@dataclass(frozen=True)
class _Measure:
    positions: int
    wins: int
    expected: Decimal
    variance: Decimal
    profit: Decimal

    @property
    def z(self) -> float | None:
        """`None` when the variance is 0 or negative (prices of only 0 and 1, or above 1)."""
        if self.variance <= 0:
            return None
        return float((self.wins - self.expected) / self.variance.sqrt())


def _measure(positions: Sequence[SkillPosition]) -> _Measure:
    return _Measure(
        positions=len(positions),
        wins=sum(1 for p in positions if p.won),
        expected=sum((p.price for p in positions), Decimal(0)),
        variance=sum((p.price * (1 - p.price) for p in positions), Decimal(0)),
        profit=sum((p.profit for p in positions), Decimal(0)),
    )


def score_skill(positions: Sequence[SkillPosition], cfg: DetectSettings) -> SkillScore | None:
    """The wallet's score, or `None` when a threshold is not met or the variance is not positive."""
    m = _measure(positions)
    if m.positions < cfg.skill_min_positions:
        return None
    z = m.z
    if z is None or z < cfg.skill_min_z:
        return None
    if m.profit < cfg.skill_min_profit:
        return None
    raw = SCORE_AT_MIN_Z + SCORE_PER_Z * (z - cfg.skill_min_z)
    return SkillScore(
        score=min(MAX_SCORE, max(0, round_half_up(raw))),
        z=z,
        positions=m.positions,
        wins=m.wins,
        expected_wins=float(m.expected),
        profit=m.profit,
    )


# One position per wallet and event (a market without a Gamma event is its own event), the one
# with the largest buy_cash; ties go to the lowest token id so repeated runs pick the same row.
# Only wallets with at least :min_positions positions are returned.
_POSITIONS_SQL = text(
    """
    WITH pos AS (
        SELECT DISTINCT ON (s.wallet_id, coalesce(m.event_id, -m.id))
               s.wallet_id,
               s.buy_cash / s.buy_shares AS price,
               k.final_price = 1 AS won,
               (s.buy_shares - s.sell_shares) * k.final_price - (s.buy_cash - s.sell_cash)
                   AS profit
        FROM wallet_token_stats s
        JOIN tokens k ON k.id = s.token_id
        JOIN markets m ON m.id = k.market_id
        WHERE k.resolved
          AND k.final_price IN (0, 1)
          AND s.buy_shares - s.sell_shares > 0
          AND s.buy_cash >= :min_cash
        ORDER BY s.wallet_id, coalesce(m.event_id, -m.id), s.buy_cash DESC, s.token_id
    ),
    counted AS (
        SELECT pos.*, count(*) OVER (PARTITION BY wallet_id) AS n FROM pos
    )
    SELECT wallet_id, price, won, profit
    FROM counted
    WHERE n >= :min_positions
    ORDER BY wallet_id
    """
)

_SIGNALED_SQL = text("SELECT wallet_id FROM signals WHERE detector = :detector")


def _features(m: _Measure) -> dict:
    z = m.z
    return {
        "positions": m.positions,
        "wins": m.wins,
        "expected_wins": float(m.expected),
        "z": z,
        "profit": str(m.profit),
    }


def _reasons(m: _Measure) -> list[str]:
    reasons = [
        f"{m.wins} of {m.positions} resolved positions on distinct events won; "
        f"{float(m.expected):.1f} wins expected from the average buy prices",
        f"profit on these positions: {m.profit:.2f} USDC",
    ]
    z = m.z
    if z is not None:
        reasons.insert(1, f"wins are {z:.1f} standard deviations above the expected number")
    return reasons


def run_skill(conn: Connection, cfg: DetectSettings, now: datetime) -> DetectorResult:
    """Score every wallet with enough resolved positions; earlier signals that no longer
    qualify are passed again with score 0 so the store removes or downgrades them."""
    by_wallet: dict[int, list[SkillPosition]] = {}
    rows = conn.execute(
        _POSITIONS_SQL,
        {"min_cash": cfg.skill_min_position_cash, "min_positions": cfg.skill_min_positions},
    )
    for r in rows:
        by_wallet.setdefault(r.wallet_id, []).append(SkillPosition(r.price, r.won, r.profit))
    signaled = set(conn.execute(_SIGNALED_SQL, {"detector": DETECTOR}).scalars())

    result = DetectorResult()
    signals: list[Signal] = []
    for wallet_id in sorted(by_wallet.keys() | signaled):
        positions = by_wallet.get(wallet_id, [])
        result.candidates += 1
        result.evaluated += 1
        scored = score_skill(positions, cfg)
        if scored is None and wallet_id not in signaled:
            continue
        m = _measure(positions)
        signals.append(
            Signal(
                detector=DETECTOR,
                dedup_key=str(wallet_id),
                wallet_id=wallet_id,
                score=0 if scored is None else scored.score,
                features=_features(m),
                reasons=_reasons(m),
            )
        )
    result.signals = upsert_signals(conn, signals, now)
    return result
