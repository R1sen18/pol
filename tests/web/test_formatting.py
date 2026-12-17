from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

from polscan.web.formatting import ago, pct, shares, short_addr, ts, usd


def test_filters():
    assert usd(Decimal("1234.5")) == "$1,234.50" and usd(None) == "n/a"
    assert pct(Decimal("0.4567")) == "45.7%"
    assert short_addr("0x" + "ab" * 20) == "0xabab...abab"
    assert ts(datetime(2026, 12, 17, 11, 4, 18, tzinfo=UTC)) == "2026-12-17 11:04"


def test_more_values():
    assert usd(Decimal("-5")) == "-$5.00"
    assert usd(Decimal("0.005")) == "$0.01"
    assert shares(Decimal("1234.567")) == "1,234.57" and shares(None) == "n/a"
    assert pct(None) == "n/a" and pct(Decimal("1")) == "100.0%"
    assert short_addr(None) == "n/a" and short_addr("0x12") == "0x12"
    assert ts(None) == "n/a"
    assert ts(datetime(2026, 12, 17, 12, 4, tzinfo=timezone(timedelta(hours=1)))) == (
        "2026-12-17 11:04"
    )


def test_ago():
    now = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
    assert ago(now - timedelta(seconds=20), now) == "just now"
    assert ago(now - timedelta(minutes=3, seconds=10), now) == "3 min ago"
    assert ago(now - timedelta(hours=5, minutes=1), now) == "5 h ago"
    assert ago(now - timedelta(days=2, hours=3), now) == "2 days ago"
    assert ago(None, now) == "n/a"
