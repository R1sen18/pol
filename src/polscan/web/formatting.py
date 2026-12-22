"""Jinja filters for money, shares, percentages, addresses and times."""

from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal

MISSING = "n/a"
CENT = Decimal("0.01")
TENTH = Decimal("0.1")


def _rounded(value: Decimal, step: Decimal) -> Decimal:
    """`value` rounded half up to `step`; a negative amount that rounds to zero becomes `0`."""
    return Decimal(value).quantize(step, rounding=ROUND_HALF_UP) + 0


def usd(value: Decimal | None) -> str:
    """`Decimal("1234.5")` to `$1,234.50`."""
    if value is None:
        return MISSING
    amount = _rounded(value, CENT)
    sign = "-" if amount < 0 else ""
    return f"{sign}${abs(amount):,.2f}"


def shares(value: Decimal | None) -> str:
    """`Decimal("1234.567")` to `1,234.57`."""
    if value is None:
        return MISSING
    return f"{_rounded(value, CENT):,.2f}"


def num(value: Decimal | int | None) -> str:
    """A count or amount without decimals: `1234567.8` to `1,234,568`."""
    if value is None:
        return MISSING
    return f"{_rounded(Decimal(value), Decimal(1)):,}"


def compact(value: Decimal | int | None) -> str:
    """A large number in short form: `1234` to `1.2K`, `2500000` to `2.5M`, `999` to `999`.

    The unit is chosen after rounding, so `999950` is `1.0M` and never `1000.0K`.
    """
    if value is None:
        return MISSING
    amount = Decimal(value)
    whole = _rounded(amount, Decimal(1))
    if abs(whole) < 1000:
        return f"{whole}"
    for limit, suffix in ((10**3, "K"), (10**6, "M")):
        short = _rounded(amount / limit, TENTH)
        if abs(short) < 1000:
            return f"{short}{suffix}"
    return f"{_rounded(amount / 10**9, TENTH)}B"


def pct(value: Decimal | None) -> str:
    """A fraction as a percentage with one decimal: `0.4567` to `45.7%`."""
    if value is None:
        return MISSING
    return f"{_rounded(Decimal(value) * 100, TENTH)}%"


def short_addr(address: str | None) -> str:
    """`0x1234...abcd`; short strings are returned unchanged."""
    if address is None:
        return MISSING
    if len(address) <= 13:
        return address
    return f"{address[:6]}...{address[-4:]}"


def ts(value: datetime | None) -> str:
    """UTC `YYYY-MM-DD HH:MM`; `base.html` tells the reader that all times are UTC."""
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
    "num": num,
    "compact": compact,
    "pct": pct,
    "short_addr": short_addr,
    "ts": ts,
    "ago": ago,
}
