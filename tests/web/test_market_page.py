import json
import re
from datetime import UTC, datetime
from decimal import Decimal

from factories import (
    add_market,
    add_signal,
    add_tag,
    add_token,
    add_trade,
    add_wallet,
    add_wallet_token_stats,
)
from helpers import C1, C2, DAY, HOUR, MIN, NOW, W1, W2

from polscan.web.queries.markets import (
    get_market,
    market_hourly_prices,
    market_signals,
    market_top_positions,
)

DISCLAIMER = "Signals are statistical indicators for manual review, not evidence of wrongdoing."
HOUR_START = NOW.replace(minute=0, second=0, microsecond=0)
COMBO = "0x03" + "ab" * 30  # 64 characters, as on combo markets


def chart_spec(body: str, chart_id: str) -> dict:
    match = re.search(
        rf'<script type="application/json" id="{chart_id}">(.*?)</script>', body, re.S
    )
    assert match, f"no chart JSON {chart_id}"
    return json.loads(match.group(1))


def test_market_page_sections(client, conn):
    m = add_market(
        conn,
        condition_id=C1,
        title="Who wins the election?",
        event_slug="election-2026",
        end_date=NOW + 30 * DAY,
        last_trade_ts=NOW,
    )
    add_tag(conn, m, label="politics", slug="politics")
    yes = add_token(conn, m, outcome="Yes", outcome_index=0)
    add_token(conn, m, outcome="No", outcome_index=1)
    w = add_wallet(conn, address=W1, name="alice")
    add_trade(conn, w, yes, ts=NOW - HOUR, price=Decimal("0.3"), size=Decimal("100"))
    add_wallet_token_stats(conn, w, yes, buy_shares=Decimal("100"), buy_cash=Decimal("30"))
    add_signal(conn, w, market_id=m, token_id=yes, score=70, severity="high")
    body = client.get(f"/markets/{C1}").text
    for needle in ("Largest positions", "Signals", 'data-chart="market-prices"', "politics"):
        assert needle in body
    assert "Who wins the election?" in body and DISCLAIMER in body
    assert f'href="/wallets/{W1}"' in body and "alice" in body
    assert 'href="https://polymarket.com/event/election-2026"' in body
    assert f'href="/trades?market={C1}"' in body
    spec = chart_spec(body, "market-prices")
    assert [d["label"] for d in spec["datasets"]] == ["Yes"]
    assert "from at most the newest 100,000 trades of each outcome" in body
    assert spec["datasets"][0]["data"] == ["0.3000"]
    hour = (NOW - HOUR).strftime("%Y-%m-%dT%H")
    assert spec["links"] == [f"/trades?market={C1}&ts_from={hour}%3A00%3A00&ts_to={hour}%3A59%3A59"]


def test_hourly_price_is_cash_weighted(conn):
    m = add_market(conn)
    yes = add_token(conn, m, outcome="Yes")
    w = add_wallet(conn)
    # same hour, outcome Yes: 10 shares at 0.20 and 30 shares at 0.40
    add_trade(conn, w, yes, ts=HOUR_START + MIN, price=Decimal("0.20"), size=Decimal("10"))
    add_trade(conn, w, yes, ts=HOUR_START + 2 * MIN, price=Decimal("0.40"), size=Decimal("30"))
    assert market_hourly_prices(conn, m, days=30, now=NOW)["Yes"] == [(HOUR_START, Decimal("0.35"))]


def test_hourly_prices_window_outcomes_and_order(conn):
    m = add_market(conn)
    yes = add_token(conn, m, outcome="Yes", outcome_index=0)
    no = add_token(conn, m, outcome="No", outcome_index=1)
    other = add_token(conn, add_market(conn), outcome="Yes")
    w = add_wallet(conn)
    add_trade(conn, w, yes, ts=NOW - 2 * HOUR, price=Decimal("0.6"))
    add_trade(conn, w, yes, ts=NOW - HOUR, price=Decimal("0.7"))
    add_trade(conn, w, no, ts=NOW - HOUR, price=Decimal("0.3"))
    add_trade(conn, w, yes, ts=NOW - 31 * DAY, price=Decimal("0.1"))  # before the window
    add_trade(conn, w, yes, ts=NOW + HOUR, price=Decimal("0.9"))  # after `now`
    add_trade(conn, w, other, ts=NOW - HOUR, price=Decimal("0.2"))  # other market
    prices = market_hourly_prices(conn, m, days=30, now=NOW)
    h1 = (NOW - HOUR).replace(minute=0, second=0)
    h2 = (NOW - 2 * HOUR).replace(minute=0, second=0)
    assert list(prices) == ["Yes", "No"]
    assert prices["Yes"] == [(h2, Decimal("0.6")), (h1, Decimal("0.7"))]
    assert prices["No"] == [(h1, Decimal("0.3"))]


def test_hourly_prices_read_only_the_newest_trades_of_each_token(conn):
    # A very busy market: per token only the newest `max_trades` trades are read. The oldest
    # hour of a cut sample may be incomplete and is left out.
    m = add_market(conn)
    yes = add_token(conn, m, outcome="Yes", outcome_index=0)
    no = add_token(conn, m, outcome="No", outcome_index=1)
    w = add_wallet(conn)
    for hours_ago in (3, 2, 1):
        for _ in range(3):
            add_trade(conn, w, yes, ts=HOUR_START - hours_ago * HOUR, price=Decimal("0.6"))
    add_trade(conn, w, no, ts=HOUR_START - 3 * HOUR, price=Decimal("0.4"))
    h1, h2, h3 = (HOUR_START - n * HOUR for n in (1, 2, 3))
    prices = market_hourly_prices(conn, m, days=30, now=NOW, max_trades=5)
    assert prices["Yes"] == [(h1, Decimal("0.6"))]  # six read; the older hour may be partial
    assert prices["No"] == [(h3, Decimal("0.4"))]  # not cut: complete
    prices = market_hourly_prices(conn, m, days=30, now=NOW, max_trades=9)
    assert [h for h, _ in prices["Yes"]] == [h3, h2, h1]
    # More trades in one hour than the sample holds: that hour is all there is.
    assert market_hourly_prices(conn, m, days=30, now=NOW, max_trades=2)["Yes"] == [
        (h1, Decimal("0.6"))
    ]


def test_tokens_without_outcome_get_a_label(conn):
    m = add_market(conn)
    t = add_token(conn, m, outcome=None, outcome_index=None)
    add_trade(conn, add_wallet(conn), t, ts=NOW - HOUR)
    assert list(market_hourly_prices(conn, m, days=30, now=NOW)) == ["Token 1"]


def test_top_positions_are_capped_and_ordered(conn):
    m = add_market(conn)
    yes = add_token(conn, m, outcome="Yes")
    no = add_token(conn, m, outcome="No", final_price=Decimal("1"))
    other = add_token(conn, add_market(conn))
    for i in range(60):
        add_wallet_token_stats(
            conn,
            add_wallet(conn),
            yes if i % 2 else no,
            buy_cash=Decimal(i),
            buy_shares=Decimal(2 * i),
        )
    add_wallet_token_stats(conn, add_wallet(conn), other, buy_cash=Decimal("1000"))
    rows = market_top_positions(conn, m)
    assert len(rows) == 50
    assert [r.buy_cash for r in rows] == [Decimal(i) for i in range(59, 9, -1)]
    first = rows[0]
    assert first.outcome == "Yes" and first.avg_buy_price == Decimal("0.5")
    assert first.net_shares == Decimal("118")
    assert rows[1].outcome == "No" and rows[1].final_price == Decimal("1")


def test_position_without_buys_has_no_average_price(conn):
    m = add_market(conn)
    t = add_token(conn, m)
    add_wallet_token_stats(
        conn, add_wallet(conn, address=W2, name="bob"), t, sell_shares=Decimal("5")
    )
    [row] = market_top_positions(conn, m)
    assert row.avg_buy_price is None and row.net_shares == Decimal("-5")
    assert row.wallet_address == W2 and row.wallet_name == "bob"


def test_position_reads_the_same_on_the_market_and_the_wallet_page(client, conn):
    m = add_market(conn, condition_id=C1)
    t = add_token(conn, m, outcome="Yes")
    w = add_wallet(conn, address=W1)
    add_wallet_token_stats(conn, w, t, buy_shares=Decimal("20000"), buy_cash=Decimal("7000.129"))
    cells = '<td class="num">0.3500</td>', '<td class="num">open</td>'  # average, final price
    for path in (f"/markets/{C1}", f"/wallets/{W1}"):
        body = client.get(path).text
        assert all(cell in body for cell in cells), path


def test_market_signals_only_this_market_by_score(conn):
    m = add_market(conn)
    w = add_wallet(conn)
    low = add_signal(conn, w, market_id=m, score=20, severity="low")
    high = add_signal(conn, w, market_id=m, score=90, severity="high")
    add_signal(conn, w, market_id=add_market(conn), score=99, severity="high")
    add_signal(conn, w, score=95, severity="high")  # no market
    assert [s.id for s in market_signals(conn, m)] == [high, low]
    assert len(market_signals(conn, m, limit=1)) == 1


def test_resolved_market_shows_final_prices(client, conn):
    m = add_market(
        conn,
        condition_id=C1,
        title="Resolved question",
        closed=True,
        resolution_status="resolved",
        resolved_at=NOW - DAY,
    )
    add_token(conn, m, outcome="Yes", resolved=True, final_price=Decimal("1"))
    add_token(conn, m, outcome="No", resolved=True, final_price=Decimal("0"))
    market = get_market(conn, C1)
    assert [(t.outcome, t.resolved, t.final_price) for t in market.tokens] == [
        ("Yes", True, Decimal("1")),
        ("No", True, Decimal("0")),
    ]
    body = client.get(f"/markets/{C1}").text
    assert "resolved" in body
    assert re.search(r"<td>Yes</td>\s*<td[^>]*>1</td>", body)
    assert re.search(r"<td>No</td>\s*<td[^>]*>0</td>", body)


def test_old_market_chart_ends_at_last_trade(client, conn):
    last = NOW - 60 * DAY
    m = add_market(conn, condition_id=C1, last_trade_ts=last)
    t = add_token(conn, m, outcome="Yes")
    add_trade(conn, add_wallet(conn), t, ts=last, price=Decimal("0.25"))
    spec = chart_spec(client.get(f"/markets/{C1}").text, "market-prices")
    assert spec["datasets"][0]["data"] == ["0.2500"]


def test_market_without_metadata_renders(client, conn):
    # only condition_id and feed title; a token without outcome
    m = add_market(conn, condition_id=C2, title="Feed title only")
    add_token(conn, m, outcome=None, outcome_index=None)
    r = client.get(f"/markets/{C2}")
    assert r.status_code == 200
    assert "Feed title only" in r.text
    assert "No positions recorded." in r.text and "No signals for this market." in r.text
    assert "No trades in the last 30 days" in r.text
    assert "polymarket.com/event" not in r.text
    market = get_market(conn, C2)
    assert market.tags == [] and market.tokens[0].outcome is None


def test_market_without_title_or_tokens_renders(client, conn):
    add_market(conn, condition_id=C2)
    r = client.get(f"/markets/{C2}")
    assert r.status_code == 200 and C2 in r.text


def test_combo_and_uppercase_condition_ids(client, conn):
    add_market(conn, condition_id=COMBO, title="A AND B")
    add_market(conn, condition_id=C1, title="Normal")
    assert len(COMBO) == 64
    assert client.get(f"/markets/{COMBO}").status_code == 200
    assert "A AND B" in client.get(f"/markets/{COMBO.upper().replace('0X', '0x')}").text
    assert "Normal" in client.get(f"/markets/0X{C1[2:].upper()}").text
    assert get_market(conn, COMBO.upper()).condition_id == COMBO


def test_hostile_title_is_escaped(client, conn):
    add_market(conn, condition_id=C1, title="<script>alert(1)</script>")
    body = client.get(f"/markets/{C1}").text
    assert "<script>alert(1)</script>" not in body
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body


def test_chart_json_cannot_close_its_script_element(client, conn):
    hostile = "</script><script>alert(1)</script>"
    m = add_market(conn, condition_id=C1, title=hostile, last_trade_ts=NOW)
    t = add_token(conn, m, outcome=hostile)
    add_tag(conn, m, label=hostile, slug="x")
    add_trade(conn, add_wallet(conn, address=W1, name=hostile), t, ts=NOW - HOUR)
    body = client.get(f"/markets/{C1}").text
    assert hostile not in body and "<script>alert(1)" not in body
    assert body.count("</script>") == body.count("<script")
    assert chart_spec(body, "market-prices")["datasets"][0]["label"] == hostile


def test_unknown_and_malformed_ids_are_404(client):
    assert client.get("/markets/0x" + "0" * 64).status_code == 404
    assert client.get("/markets/0x12").status_code == 404
    for bad in ("0x" + "g" * 64, "0x" + "0" * 65, "x" * 66, "0x" + "0" * 64 + "%0A", "%00"):
        assert client.get(f"/markets/{bad}").status_code == 404


def test_get_market_rejects_malformed_text(conn):
    add_market(conn, condition_id=C1)
    assert get_market(conn, C1 + "\n") is None
    assert get_market(conn, "0x12") is None
    assert get_market(conn, "0x" + "0" * 64) is None


def test_hourly_timestamps_are_utc(conn):
    m = add_market(conn)
    t = add_token(conn, m, outcome="Yes")
    add_trade(conn, add_wallet(conn), t, ts=NOW - HOUR)
    [(hour, _)] = market_hourly_prices(conn, m, days=30, now=NOW)["Yes"]
    assert hour.utcoffset() == UTC.utcoffset(None) and isinstance(hour, datetime)
