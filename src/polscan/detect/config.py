"""Detector settings (spec section 7.3), environment prefix POLSCAN_DETECT_.

Tuple settings are read from JSON lists, for example
POLSCAN_DETECT_INSIDER_FRESH_DAYS=[1, 7, 30].
"""

from decimal import Decimal
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class DetectSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="POLSCAN_DETECT_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # loops
    enrich_poll_seconds: int = 60
    detect_poll_seconds: int = 300
    skill_interval_seconds: int = 3600

    # insider-style position
    insider_min_net_cash: Decimal = Decimal("5000")
    insider_timing_hours: tuple[int, int] = (24, 72)
    # Each timing window is at most this share of the time between the market's start and
    # its resolution.
    insider_timing_lifetime_share: tuple[Decimal, Decimal] = (Decimal("0.1"), Decimal("0.3"))
    insider_fresh_days: tuple[int, int, int] = (1, 7, 30)
    insider_fresh_points: tuple[int, int, int] = (25, 18, 8)
    insider_concentration_markets: tuple[int, int] = (3, 10)
    insider_concentration_points: tuple[int, int] = (20, 10)
    insider_longshot_prices: tuple[Decimal, Decimal, Decimal] = (
        Decimal("0.20"),
        Decimal("0.40"),
        Decimal("0.60"),
    )
    insider_longshot_points: tuple[int, int, int] = (20, 12, 5)
    insider_size_cash: tuple[Decimal, Decimal, Decimal] = (
        Decimal("50000"),
        Decimal("20000"),
        Decimal("5000"),
    )
    insider_size_points: tuple[int, int, int] = (15, 10, 5)
    insider_timing_share: Decimal = Decimal("0.5")
    insider_timing_points: tuple[int, int] = (10, 5)
    insider_funding_hours: int = 48
    insider_funding_share: Decimal = Decimal("0.8")
    insider_funding_points: int = 10
    insider_lost_factor: Decimal = Decimal("0.25")

    # abnormally successful wallet
    skill_min_positions: int = 20
    skill_min_position_cash: Decimal = Decimal("100")
    skill_min_z: float = 3.0
    skill_min_profit: Decimal = Decimal("5000")
    # Tag slugs of markets whose result follows a public price within minutes or hours.
    skill_excluded_tags: tuple[str, ...] = ("up-or-down", "crypto-prices", "5M", "15M", "1H")

    # wash and self trading
    wash_self_min_cash: Decimal = Decimal("1000")
    wash_self_full_cash: Decimal = Decimal("20000")
    wash_pair_min_fills: int = 20
    wash_pair_min_cash: Decimal = Decimal("5000")
    wash_pair_min_share: Decimal = Decimal("0.5")
    wash_pair_full_cash: Decimal = Decimal("50000")


@lru_cache
def get_detect_settings() -> DetectSettings:
    return DetectSettings()
