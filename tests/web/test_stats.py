import json
import re
from datetime import UTC, date, datetime
from decimal import Decimal

from factories import add_market, add_market_daily, add_signal, add_tag, add_wallet
from helpers import C1, C2, C3, DAY, NOW, all_rows

from polscan.web.queries.stats import (
    signals_by_tag,
    tag_volume_per_day,
    top_markets,
    totals,
    volume_by_tag,
    volume_per_day,
)

DISCLAIMER = "Signals are statistical indicators for manual review, not evidence of wrongdoing."
TODAY = NOW.date()  # 2026-12-17


def chart_spec(body: str, chart_id: str) -> dict:
    match = re.search(
        rf'<script type="application/json" id="{chart_id}">(.*?)</script>', body, re.S
    )
    assert match, f"no chart JSON {chart_id}"
    return json.loads(match.group(1))


def seed(conn, now=NOW) -> dict:
    """Three markets: sports (two tags), crypto, and one without tags.

    Shares are the sums over trade rows, so volumes are half of them. The pages read the
    clock, so their tests seed relative to the current time.
    """
    today = now.date()
    sports = add_market(conn, condition_id=C1, title="Will team A win?")
    crypto = add_market(conn, condition_id=C2, title="Bitcoin above 100k?")
    untagged = add_market(conn, condition_id=C3)
    t_sports = add_tag(conn, sports, label="Sports", slug="sports")
    add_tag(conn, sports, label="Soccer", slug="soccer")
    add_tag(conn, sports, label="Hide From New", slug="hide-from-new")
    add_tag(conn, sports, label="Earn 5%", slug="earn-4")
    add_tag(conn, sports, label="Rewards 50", slug="rewards-50-4pt5-20")
    t_crypto = add_tag(conn, crypto, label="Crypto", slug="crypto")
    add_market_daily(conn, sports, day=today, n_rows=10, shares=Decimal("200"))
    add_market_daily(conn, sports, day=today - DAY, n_rows=4, shares=Decimal("100"))
    add_market_daily(conn, crypto, day=today, n_rows=6, shares=Decimal("50"))
    add_market_daily(conn, crypto, day=today - 6 * DAY, n_rows=2, shares=Decimal("30"))
    add_market_daily(conn, crypto, day=today - 7 * DAY, n_rows=100, shares=Decimal("9000"))
    add_market_daily(conn, untagged, day=today, n_rows=2, shares=Decimal("20"))
    wallet = add_wallet(conn)
    add_signal(conn, wallet, market_id=sports, detector="insider", created_at=now)
    add_signal(conn, wallet, market_id=sports, detector="wash_self", created_at=now - DAY)
    add_signal(conn, wallet, market_id=crypto, detector="insider", created_at=now - 8 * DAY)
    add_signal(conn, wallet, detector="wash_pair", created_at=now)  # no market
    return {"sports": sports, "crypto": crypto, "t_sports": t_sports, "t_crypto": t_crypto}


def test_totals_cover_the_window_and_halve_the_row_shares(conn):
    seed(conn)
    t = totals(conn, 7, now=NOW)
    assert (t.volume, t.trade_rows, t.markets) == (Decimal("200"), 24, 3)
    assert t.tagged_volume == Decimal("190")
    assert t.signals == 3
    one_day = totals(conn, 1, now=NOW)
    assert (one_day.volume, one_day.trade_rows, one_day.markets) == (Decimal("135"), 18, 3)
    assert one_day.signals == 2


def test_totals_of_an_empty_database(conn):
    t = totals(conn, 30, now=NOW)
    assert (t.volume, t.trade_rows, t.markets, t.tagged_volume, t.signals) == (0, 0, 0, 0, 0)


def test_volume_by_tag_counts_a_market_for_each_of_its_tags(conn):
    seed(conn)
    rows = volume_by_tag(conn, 7, now=NOW)
    # Display and reward tags are left out; equal volumes are ordered by slug.
    assert [(r.slug, r.label, r.markets, r.volume, r.trade_rows, r.signals) for r in rows] == [
        ("soccer", "Soccer", 1, Decimal("150"), 14, 2),
        ("sports", "Sports", 1, Decimal("150"), 14, 2),
        ("crypto", "Crypto", 1, Decimal("40"), 8, 0),
    ]
    assert [r.slug for r in volume_by_tag(conn, 7, now=NOW, limit=1)] == ["soccer"]
    assert [r.slug for r in volume_by_tag(conn, 90, now=NOW)][0] == "crypto"


def test_volume_per_day_has_every_day_of_the_window(conn):
    seed(conn)
    assert volume_per_day(conn, 3, now=NOW) == [
        (date(2026, 12, 15), Decimal("0"), 0),
        (date(2026, 12, 16), Decimal("50"), 4),
        (date(2026, 12, 17), Decimal("135"), 18),
    ]


def test_tag_volume_per_day(conn):
    ids = seed(conn)
    series = tag_volume_per_day(conn, [ids["t_crypto"], ids["t_sports"]], 2, now=NOW)
    assert series == {
        ids["t_crypto"]: [(date(2026, 12, 16), Decimal("0")), (date(2026, 12, 17), Decimal("25"))],
        ids["t_sports"]: [
            (date(2026, 12, 16), Decimal("50")),
            (date(2026, 12, 17), Decimal("100")),
        ],
    }
    assert tag_volume_per_day(conn, [], 2, now=NOW) == {}


def test_signals_by_tag_counts_per_detector(conn):
    seed(conn)
    rows = signals_by_tag(conn, 7, now=NOW)
    assert [(r.slug, r.label, r.total, r.by_detector) for r in rows] == [
        ("soccer", "Soccer", 2, {"insider": 1, "wash_self": 1}),
        ("sports", "Sports", 2, {"insider": 1, "wash_self": 1}),
    ]
    assert [r.slug for r in signals_by_tag(conn, 30, now=NOW, limit=1)] == ["soccer"]
    assert {r.slug for r in signals_by_tag(conn, 30, now=NOW)} == {"soccer", "sports", "crypto"}


def test_top_markets_by_volume_and_tag(conn):
    seed(conn)
    rows = top_markets(conn, 7, now=NOW)
    assert [(r.condition_id, r.title, r.volume, r.trade_rows, r.open_signals) for r in rows] == [
        (C1, "Will team A win?", Decimal("150"), 14, 2),
        (C2, "Bitcoin above 100k?", Decimal("40"), 8, 1),
        (C3, None, Decimal("10"), 2, 0),
    ]
    assert [r.condition_id for r in top_markets(conn, 7, now=NOW, tag="crypto")] == [C2]
    assert top_markets(conn, 7, now=NOW, tag="no-such-tag") == []
    assert [r.condition_id for r in top_markets(conn, 7, now=NOW, limit=1)] == [C1]


def test_stats_page_of_an_empty_database(client):
    r = client.get("/stats")
    assert r.status_code == 200
    assert DISCLAIMER in r.text
    assert "No trades in this period." in r.text


def test_stats_page_charts_link_to_filtered_pages(client, conn):
    now = datetime.now(UTC)
    today, first = now.date().isoformat(), (now.date() - 6 * DAY).isoformat()
    seed(conn, now)
    r = client.get("/stats?days=7")
    assert r.status_code == 200
    body = r.text
    by_tag = chart_spec(body, "volume-by-tag")
    assert by_tag["horizontal"] is True
    assert by_tag["labels"][:3] == ["Soccer", "Sports", "Crypto"]
    assert by_tag["datasets"][0]["data"][:3] == ["150", "150", "40"]
    assert by_tag["links"][2] == "/markets?tag=crypto&days=7"
    per_day = chart_spec(body, "volume-per-day")
    assert len(per_day["labels"]) == 7 and per_day["labels"][-1] == today
    assert per_day["links"][-1] == (
        f"/trades?ts_from={today}T00%3A00%3A00&ts_to={today}T23%3A59%3A59"
    )
    lines = chart_spec(body, "tag-volume-per-day")
    assert [d["label"] for d in lines["datasets"]] == ["Soccer", "Sports", "Crypto"]
    by_signal = chart_spec(body, "signals-by-tag")
    assert by_signal["stacked"] is True and by_signal["labels"] == ["Soccer", "Sports"]
    insider = by_signal["datasets"][0]
    assert insider["label"] == "Early large position" and insider["data"] == [1, 1]
    assert insider["links"][0] == f"/signals?tag=soccer&detector=insider&date_from={first}"
    # The same numbers as text, with the same links.
    assert '<a href="/markets?tag=crypto&amp;days=7">Crypto</a>' in body
    assert 'href="/markets/' + C1 in body
    # 190 of 200 shares are in markets with a tag.
    assert "95.0%" in body


def test_stats_page_refuses_other_periods(client):
    assert client.get("/stats?days=2").status_code == 422
    assert client.get("/stats?days=abc").status_code == 422


def test_market_list_page(client, conn):
    seed(conn, datetime.now(UTC))
    r = client.get("/markets?days=7")
    assert r.status_code == 200
    body = r.text
    assert body.index("Will team A win?") < body.index("Bitcoin above 100k?")
    assert DISCLAIMER in body
    filtered = client.get("/markets?days=7&tag=crypto").text
    assert "Bitcoin above 100k?" in filtered and "Will team A win?" not in filtered
    assert "Crypto" in filtered
    unknown = client.get("/markets?tag=no-such-tag")
    assert unknown.status_code == 200 and "No markets" in unknown.text
    assert client.get("/markets?days=5").status_code == 422
    # The page of one market is still served.
    assert client.get("/markets/" + C1).status_code == 200


def test_stats_page_with_rows_of_no_volume(client, conn):
    market = add_market(conn)
    add_tag(conn, market, label="Sports", slug="sports")
    add_market_daily(conn, market, day=datetime.now(UTC).date(), n_rows=2, shares=Decimal("0"))
    r = client.get("/stats")
    assert r.status_code == 200 and "n/a" in r.text


def test_the_window_is_aggregated_once_per_transaction(conn):
    seed(conn)
    totals(conn, 7, now=NOW)
    volume_by_tag(conn, 7, now=NOW)
    top_markets(conn, 7, now=NOW)
    totals(conn, 1, now=NOW)
    names = all_rows(
        conn, "SELECT relname FROM pg_class WHERE relname ~ '^stats_window_' ORDER BY 1"
    )
    assert names == [("stats_window_20261211_20261217",), ("stats_window_20261217_20261217",)]


def test_charts_are_named_for_assistive_technology(client, conn):
    seed(conn, datetime.now(UTC))
    body = client.get("/stats").text
    assert body.count("<canvas") == body.count('role="img" aria-label="') == 4
