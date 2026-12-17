"""Jinja filters for money, shares, percentages, addresses and times."""

from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal

MISSING = "n/a"
CENT = Decimal("0.01")


def usd(value: Decimal | None) -> str:
    """`Decimal("1234.5")` to `$1,234.50`."""
    if value is None:
        return MISSING
    amount = Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)
    sign = "-" if amount < 0 else ""
    return f"{sign}${abs(amount):,.2f}"


def shares(value: Decimal | None) -> str:
    """`Decimal("1234.567")` to `1,234.57`."""
    if value is None:
        return MISSING
    return f"{Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP):,.2f}"


def pct(value: Decimal | None) -> str:
    """A fraction as a percentage with one decimal: `0.4567` to `45.7%`."""
    if value is None:
        return MISSING
    percent = (Decimal(value) * 100).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    return f"{percent}%"


def short_addr(address: str | None) -> str:
    """`0x1234...abcd`; short strings are returned unchanged."""
    if address is None:
        return MISSING
    if len(address) <= 13:
        return address
    return f"{address[:6]}...{address[-4:]}"


def ts(value: datetime | None) -> str:
    """UTC `YYYY-MM-DD HH:MM`."""
    if value is None:
        return MISSING
    return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M")


def ago(value: datetime | None, now: datetime | None = None) -> str:
    """Age of `value` relative to `now` (default: the current time): `3 min ago`."""
    if value is None:
        return MISSING
    seconds = int(((now or datetime.now(UTC)) - value).total_seconds())
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{seconds // 60} min ago"
    if seconds < 86400:
        return f"{seconds // 3600} h ago"
    days = seconds // 86400
    return f"{days} day ago" if days == 1 else f"{days} days ago"


FILTERS = {
    "usd": usd,
    "shares": shares,
    "pct": pct,
    "short_addr": short_addr,
    "ts": ts,
    "ago": ago,
}
