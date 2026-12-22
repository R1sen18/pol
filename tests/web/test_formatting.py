from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

from polscan.web.formatting import ago, compact, num, pct, shares, short_addr, ts, usd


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


def test_no_float_rounding_and_no_negative_zero():
    assert usd(Decimal("1234567.891")) == "$1,234,567.89"
    assert usd(Decimal("2.675")) == "$2.68"  # float would give 2.67
    assert usd(Decimal("-1234.5")) == "-$1,234.50" and usd(Decimal("-0.001")) == "$0.00"
    assert shares(Decimal("0.000001")) == "0.00" and shares(Decimal("-0.001")) == "0.00"
    assert shares(Decimal("-12345.678")) == "-12,345.68"
    assert pct(Decimal("0.5")) == "50.0%" and pct(Decimal("-0.5")) == "-50.0%"
    assert pct(Decimal("-0.0001")) == "0.0%" and pct(Decimal("0.0005")) == "0.1%"


def test_ago():
    now = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
    assert ago(now - timedelta(seconds=20), now) == "just now"
    assert ago(now - timedelta(minutes=3, seconds=10), now) == "3 min ago"
    assert ago(now - timedelta(hours=5, minutes=1), now) == "5 h ago"
    assert ago(now - timedelta(days=2, hours=3), now) == "2 days ago"
    assert ago(None, now) == "n/a"


def test_counts_and_short_numbers():
    assert num(1234567) == "1,234,567" and num(Decimal("1234.5")) == "1,235" and num(None) == "n/a"
    assert num(0) == "0" and num(Decimal("-0.2")) == "0"
    assert compact(999) == "999" and compact(Decimal("999.4")) == "999"
    assert compact(1234) == "1.2K" and compact(2_500_000) == "2.5M"
    assert compact(Decimal("239342061")) == "239.3M" and compact(3_100_000_000) == "3.1B"
    assert compact(0) == "0" and compact(None) == "n/a" and compact(-1500) == "-1.5K"
    # The unit follows the rounded value.
    assert compact(Decimal("999.5")) == "1.0K" and compact(999_950) == "1.0M"
    assert compact(999_949) == "999.9K" and compact(-999_950) == "-1.0M"
    assert compact(950_000) == "950.0K" and compact(999_950_000) == "1.0B"
