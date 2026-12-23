from dataclasses import replace
from decimal import Decimal

import pytest
from helpers import DAY, HOUR, MIN, NOW, SEC

from polscan.detect.config import DetectSettings
from polscan.detect.insider import InsiderInput, score_insider

CFG = DetectSettings(_env_file=None)

BASE = InsiderInput(
    net_cash=Decimal("60000"),
    buy_cash=Decimal("60000"),
    buy_shares=Decimal("400000"),
    first_fill_ts=NOW,
    wallet_origin_ts=NOW - 12 * HOUR,
    distinct_markets=1,
    resolved_at=NOW + 10 * HOUR,
    buy_cash_short_window=Decimal("60000"),
    buy_cash_long_window=Decimal("60000"),
    deposits_before=Decimal("60000"),
    final_price=Decimal("1"),
    market_lifetime=30 * DAY,
    timing_short_window=24 * HOUR,
    timing_long_window=72 * HOUR,
)


def test_maximum_score():
    s = score_insider(BASE, CFG)
    assert s.points == {
        "fresh": 25,
        "concentration": 20,
        "longshot": 20,
        "size": 15,
        "timing": 10,
        "funding": 10,
    }
    assert (s.score, s.outcome, len(s.reasons)) == (100, "won", 6)


def test_band_edges():
    s = score_insider(
        replace(
            BASE,
            wallet_origin_ts=NOW - 7 * DAY,
            distinct_markets=10,
            buy_shares=Decimal("150000"),
            net_cash=Decimal("20000"),
        ),
        CFG,
    )
    assert (
        s.points["fresh"],
        s.points["concentration"],
        s.points["longshot"],
        s.points["size"],
    ) == (
        18,
        10,
        12,
        10,
    )


def test_old_diversified_wallet_scores_only_size():
    s = score_insider(
        replace(
            BASE,
            wallet_origin_ts=NOW - 400 * DAY,
            distinct_markets=500,
            buy_shares=Decimal("70000"),
            net_cash=Decimal("5000"),
            buy_cash_short_window=Decimal("0"),
            buy_cash_long_window=Decimal("0"),
            deposits_before=Decimal("0"),
        ),
        CFG,
    )
    assert s.score == 5


def test_timing_72h_and_unresolved():
    assert (
        score_insider(replace(BASE, buy_cash_short_window=Decimal("100")), CFG).points["timing"]
        == 5
    )
    s = score_insider(replace(BASE, resolved_at=None, final_price=None), CFG)
    assert (s.points["timing"], s.outcome) == (0, "open")


def test_unknown_market_lifetime_gives_no_timing_points_and_no_reason():
    x = replace(BASE, market_lifetime=None, timing_short_window=None, timing_long_window=None)
    s = score_insider(x, CFG)
    assert (s.points["timing"], s.score, len(s.reasons)) == (0, 90, 5)
    assert not any("before resolution" in r for r in s.reasons)


def test_timing_reason_names_the_full_window():
    assert (
        "100% of the buy cash was spent within 24 hours before resolution"
        in score_insider(BASE, CFG).reasons
    )
    s = score_insider(replace(BASE, buy_cash_short_window=Decimal("0")), CFG)
    assert "100% of the buy cash was spent within 72 hours before resolution" in s.reasons


@pytest.mark.parametrize(
    ("lifetime", "short", "long", "cash_short", "reason"),
    [
        (
            24 * HOUR,
            144 * MIN,
            432 * MIN,
            "45000",
            "75% of the buy cash was spent within 2.4 hours before resolution, the last 10% of "
            "the 24 hours between the market's start and its resolution",
        ),
        (
            24 * HOUR,
            144 * MIN,
            432 * MIN,
            "0",
            "100% of the buy cash was spent within 7.2 hours before resolution, the last 30% of "
            "the 24 hours between the market's start and its resolution",
        ),
        (
            5 * DAY,
            12 * HOUR,
            36 * HOUR,
            "60000",
            "100% of the buy cash was spent within 12 hours before resolution, the last 10% of "
            "the 5.0 days between the market's start and its resolution",
        ),
        (
            5 * MIN,
            30 * SEC,
            90 * SEC,
            "60000",
            "100% of the buy cash was spent within 30 seconds before resolution, the last 10% "
            "of the 5 minutes between the market's start and its resolution",
        ),
        (
            10 * HOUR,
            HOUR,
            3 * HOUR,
            "60000",
            "100% of the buy cash was spent within 1 hour before resolution, the last 10% of "
            "the 10 hours between the market's start and its resolution",
        ),
    ],
)
def test_timing_reason_of_a_shortened_window(lifetime, short, long, cash_short, reason):
    x = replace(
        BASE,
        market_lifetime=lifetime,
        timing_short_window=short,
        timing_long_window=long,
        buy_cash_short_window=Decimal(cash_short),
    )
    assert reason in score_insider(x, CFG).reasons


def test_lost_position_is_scaled_down():
    s = score_insider(replace(BASE, final_price=Decimal("0")), CFG)
    assert (s.score, s.outcome) == (25, "lost")


def test_split_payout_and_zero_shares():
    assert score_insider(replace(BASE, final_price=Decimal("0.5")), CFG).outcome == "split"
    assert score_insider(replace(BASE, buy_shares=Decimal("0")), CFG).points["longshot"] == 0


def test_wallet_origin_after_first_fill_counts_as_age_zero():
    assert score_insider(replace(BASE, wallet_origin_ts=NOW + HOUR), CFG).points["fresh"] == 25


def test_unknown_wallet_age_gives_no_fresh_points_and_no_reason():
    s = score_insider(replace(BASE, wallet_origin_ts=None, join_date_known=False), CFG)
    assert (s.points["fresh"], s.score, len(s.reasons)) == (0, 75, 5)
    assert not [r for r in s.reasons if "old" in r or "first trade" in r]


def test_reason_states_a_wallet_age_only_when_the_join_date_is_known():
    joined = score_insider(BASE, CFG)
    assert joined.reasons[0] == "Wallet was 12.0 hours old at its first fill in this market"
    seen = score_insider(replace(BASE, join_date_known=False), CFG)
    assert seen.points == joined.points
    assert seen.reasons[0] == (
        "No join date known; the wallet's first trade seen by polscan was 12.0 hours before "
        "its first fill in this market"
    )
    assert seen.reasons[1:] == joined.reasons[1:]
    first = score_insider(replace(BASE, join_date_known=False, wallet_origin_ts=NOW), CFG)
    assert first.reasons[0] == (
        "No join date known; the first fill in this market is the wallet's first trade seen "
        "by polscan"
    )


# Boundaries of every band of spec 7.3: just below, at and just above each threshold.


@pytest.mark.parametrize(
    ("age", "points"),
    [
        (1 * DAY - SEC, 25),
        (1 * DAY, 25),
        (1 * DAY + SEC, 18),
        (7 * DAY - SEC, 18),
        (7 * DAY, 18),
        (7 * DAY + SEC, 8),
        (30 * DAY - SEC, 8),
        (30 * DAY, 8),
        (30 * DAY + SEC, 0),
    ],
)
def test_fresh_wallet_boundaries(age, points):
    s = score_insider(replace(BASE, wallet_origin_ts=NOW - age), CFG)
    assert s.points["fresh"] == points


@pytest.mark.parametrize(
    ("markets", "points"),
    [(2, 20), (3, 20), (4, 10), (9, 10), (10, 10), (11, 0)],
)
def test_concentration_boundaries(markets, points):
    assert score_insider(replace(BASE, distinct_markets=markets), CFG).points["concentration"] == (
        points
    )


@pytest.mark.parametrize(
    ("buy_cash", "points"),
    [
        ("19999.99", 20),
        ("20000", 20),
        ("20000.01", 12),
        ("39999.99", 12),
        ("40000", 12),
        ("40000.01", 5),
        ("59999.99", 5),
        ("60000", 5),
        ("60000.01", 0),
    ],
)
def test_longshot_boundaries(buy_cash, points):
    # 100000 shares: the average buy price is buy_cash / 100000 (0.2, 0.4, 0.6 at the edges)
    x = replace(BASE, buy_cash=Decimal(buy_cash), buy_shares=Decimal("100000"))
    assert score_insider(x, CFG).points["longshot"] == points


@pytest.mark.parametrize(
    ("net_cash", "points"),
    [
        ("4999.99", 0),
        ("5000", 5),
        ("5000.01", 5),
        ("19999.99", 5),
        ("20000", 10),
        ("20000.01", 10),
        ("49999.99", 10),
        ("50000", 15),
        ("50000.01", 15),
    ],
)
def test_size_boundaries(net_cash, points):
    assert score_insider(replace(BASE, net_cash=Decimal(net_cash)), CFG).points["size"] == points


@pytest.mark.parametrize(
    ("cash_24h", "cash_72h", "points"),
    [
        ("29999.99", "29999.99", 0),
        ("30000", "30000", 10),
        ("30000.01", "30000.01", 10),
        ("0", "29999.99", 0),
        ("0", "30000", 5),
        ("0", "30000.01", 5),
        ("29999.99", "60000", 5),
    ],
)
def test_timing_boundaries(cash_24h, cash_72h, points):
    # buy cash 60000: a share of 0.5 is 30000
    x = replace(
        BASE, buy_cash_short_window=Decimal(cash_24h), buy_cash_long_window=Decimal(cash_72h)
    )
    assert score_insider(x, CFG).points["timing"] == points


@pytest.mark.parametrize(
    ("deposits", "points"),
    [("47999.99", 0), ("48000", 10), ("48000.01", 10)],
)
def test_funding_boundaries(deposits, points):
    # buy cash 60000: 0.8 of it is 48000
    x = replace(BASE, deposits_before=Decimal(deposits))
    assert score_insider(x, CFG).points["funding"] == points


@pytest.mark.parametrize(
    ("final_price", "outcome"),
    [
        (None, "open"),
        ("1", "won"),
        ("1.0", "won"),
        ("0", "lost"),
        ("0.0", "lost"),
        ("0.5", "split"),
    ],
)
def test_outcomes(final_price, outcome):
    price = None if final_price is None else Decimal(final_price)
    assert score_insider(replace(BASE, final_price=price), CFG).outcome == outcome


def test_lost_score_is_rounded_half_up():
    # 90 points without timing; 90 * 0.25 = 22.5 -> 23
    x = replace(
        BASE,
        final_price=Decimal("0"),
        buy_cash_short_window=Decimal("0"),
        buy_cash_long_window=Decimal("0"),
    )
    assert score_insider(x, CFG).score == 23


def test_split_and_open_scores_are_not_scaled():
    assert score_insider(replace(BASE, final_price=Decimal("0.5")), CFG).score == 100
    open_ = score_insider(replace(BASE, final_price=None, resolved_at=None), CFG)
    assert open_.score == 90


def test_position_with_only_sells_does_not_divide_by_zero():
    x = replace(
        BASE,
        net_cash=Decimal("-300"),
        buy_cash=Decimal("0"),
        buy_shares=Decimal("0"),
        buy_cash_short_window=Decimal("0"),
        buy_cash_long_window=Decimal("0"),
        deposits_before=Decimal("0"),
    )
    s = score_insider(x, CFG)
    assert (s.points["longshot"], s.points["size"], s.points["timing"], s.points["funding"]) == (
        0,
        0,
        0,
        0,
    )


def test_one_reason_per_feature_with_points():
    s = score_insider(replace(BASE, distinct_markets=500, deposits_before=Decimal("0")), CFG)
    assert (s.points["concentration"], s.points["funding"]) == (0, 0)
    assert len(s.reasons) == 4


def test_reasons_are_neutral_observations():
    words = ("insider", "fraud", "suspicious", "manipulat", "cheat")
    for x in (BASE, replace(BASE, final_price=Decimal("0"))):
        for reason in score_insider(x, CFG).reasons:
            assert not any(w in reason.lower() for w in words), reason
            assert reason.isascii()


def test_settings_change_the_bands():
    cfg = DetectSettings(_env_file=None, insider_min_net_cash=Decimal("1"))
    cfg = cfg.model_copy(update={"insider_size_cash": (Decimal("10"), Decimal("5"), Decimal("1"))})
    assert score_insider(replace(BASE, net_cash=Decimal("10")), cfg).points["size"] == 15
