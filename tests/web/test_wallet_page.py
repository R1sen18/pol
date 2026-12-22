import json
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from factories import (
    add_deposit,
    add_market,
    add_pair_daily,
    add_signal,
    add_token,
    add_trade,
    add_wallet,
    add_wallet_token_stats,
)
from helpers import DAY, HOUR, NOW, W1, W2, W3, one

from polscan.web.queries.wallets import (
    get_wallet,
    wallet_counterparties,
    wallet_daily_cash,
    wallet_deposits,
    wallet_positions,
    wallet_signals,
)
from polscan.web.routes import wallets as wallet_routes

DISCLAIMER = "Signals are statistical indicators for manual review, not evidence of wrongdoing."
D2 = NOW.date()
D1 = D2 - timedelta(days=1)
DAY2 = datetime.combine(D2, datetime.min.time(), tzinfo=UTC)
HOSTILE = "<script>alert(1)</script>"


def _chart(body: str, chart_id: str) -> dict:
    match = re.search(
        rf'<script type="application/json" id="{chart_id}">(.*?)</script>', body, re.S
    )
    assert match is not None
    return json.loads(match.group(1))


def _seed_full(conn) -> int:
    """W1 with stats, two positions, three trades on two days, one deposit, one signal and one
    counterparty."""
    w = add_wallet(
        conn,
        address=W1,
        name="alice",
        join_date=NOW - 400 * DAY,
        distinct_markets=12,
        realized_pnl=Decimal("1234.5"),
        volume_usdc=Decimal("98765"),
        stats_fetched_at=NOW - HOUR,
    )
    m1 = add_market(conn, title="Will it rain?")
    m2 = add_market(conn, title="Who wins the cup?")
    yes = add_token(conn, m1, outcome="Yes", resolved=True, final_price=Decimal("1"))
    other = add_token(conn, m2, outcome="Team A")
    add_wallet_token_stats(
        conn,
        w,
        yes,
        buy_shares=Decimal("100"),
        buy_cash=Decimal("35"),
        sell_shares=Decimal("20"),
        sell_cash=Decimal("12"),
        n_fills=3,
    )
    add_wallet_token_stats(conn, w, other, buy_shares=Decimal("10"), buy_cash=Decimal("5"))
    add_trade(conn, w, yes, ts=DAY2 - 20 * HOUR, side=1, size=Decimal("60"), price=Decimal("0.5"))
    add_trade(conn, w, yes, ts=DAY2 + HOUR, side=-1, size=Decimal("20"), price=Decimal("0.6"))
    add_trade(conn, w, other, ts=DAY2 + HOUR, side=1, size=Decimal("10"), price=Decimal("0.5"))
    add_deposit(conn, w, tx_hash="0x" + "ab" * 32, ts=NOW - 2 * DAY, usdc=Decimal("500"))
    add_signal(conn, w, detector="skill", score=72, severity="high", reasons=["20 wins"])
    add_pair_daily(
        conn,
        wallet_lo=w,
        wallet_hi=add_wallet(conn, address=W2),
        market_id=m1,
        day=D2,
        n_fills=4,
        cash_usd=Decimal("40"),
    )
    return w


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch):
    monkeypatch.setattr(wallet_routes, "utc_now", lambda: NOW)


def test_wallet_page_sections(client, conn):
    _seed_full(conn)
    r = client.get(f"/wallets/{W1}")
    assert r.status_code == 200
    body = r.text
    for needle in (
        "Positions",
        "Deposits",
        "Counterparties",
        "Signals",
        'data-chart="wallet-daily-cash"',
    ):
        assert needle in body
    assert DISCLAIMER in body
    assert "alice" in body and "Will it rain?" in body and "Who wins the cup?" in body
    assert "Unusual win rate" in body and "20 wins" in body
    assert f'href="/wallets/{W2}"' in body
    assert f'href="https://polymarket.com/profile/{W1}"' in body
    assert f'href="/trades?wallet={W1}"' in body
    assert "$500.00" in body and "$1,234.50" in body
    chart = _chart(body, "wallet-daily-cash")
    assert chart["labels"] == [D1.isoformat(), D2.isoformat()]
    assert [d["data"] for d in chart["datasets"]] == [["30.0", "5.0"], ["0", "12.0"]]
    assert chart["links"][0] == (
        f"/trades?wallet={W1}&ts_from={D1.isoformat()}T00%3A00%3A00"
        f"&ts_to={D1.isoformat()}T23%3A59%3A59"
    )


def test_daily_cash_series(conn):
    w = add_wallet(conn)
    m = add_market(conn)
    t = add_token(conn, m)
    add_trade(conn, w, t, ts=DAY2 - 20 * HOUR, side=1, cash_usd=Decimal("30"))
    add_trade(conn, w, t, ts=DAY2 + HOUR, side=1, cash_usd=Decimal("5"))
    add_trade(conn, w, t, ts=DAY2 + HOUR, side=-1, cash_usd=Decimal("12"))
    add_trade(conn, w, t, ts=NOW - 100 * DAY, side=1, cash_usd=Decimal("7"))  # outside 90 days
    add_trade(conn, add_wallet(conn), t, ts=NOW, cash_usd=Decimal("99"))  # other wallet
    assert wallet_daily_cash(conn, w, days=90, now=NOW) == [
        (D1, Decimal("30"), Decimal("0")),
        (D2, Decimal("5"), Decimal("12")),
    ]


def test_daily_cash_reads_only_the_newest_trades_and_drops_the_partial_day(conn):
    # A market maker: the series is built from the newest `max_trades` trades only. The oldest
    # day of that sample may be incomplete and is left out.
    w = add_wallet(conn)
    t = add_token(conn, add_market(conn))
    for day_offset in (2, 1, 0):
        for _ in range(3):
            add_trade(conn, w, t, ts=DAY2 - day_offset * DAY, side=1, cash_usd=Decimal("1"))
    assert wallet_daily_cash(conn, w, days=90, now=NOW, max_trades=5) == [
        (D2, Decimal("3"), Decimal("0")),
    ]
    assert wallet_daily_cash(conn, w, days=90, now=NOW, max_trades=9) == [
        (D2 - timedelta(days=2), Decimal("3"), Decimal("0")),
        (D1, Decimal("3"), Decimal("0")),
        (D2, Decimal("3"), Decimal("0")),
    ]


def test_daily_cash_keeps_the_only_day_of_a_cut_sample(conn):
    # More trades in one day than the sample holds: the day is partial, but it is all there is.
    w = add_wallet(conn)
    t = add_token(conn, add_market(conn))
    for _ in range(4):
        add_trade(conn, w, t, ts=DAY2 + HOUR, side=1, cash_usd=Decimal("1"))
    assert wallet_daily_cash(conn, w, days=90, now=NOW, max_trades=3) == [
        (D2, Decimal("4"), Decimal("0")),
    ]


def test_positions_are_capped_and_ordered(conn):
    w = add_wallet(conn)
    for i in range(130):
        t = add_token(conn, add_market(conn))
        add_wallet_token_stats(conn, w, t, buy_shares=Decimal(i + 1), buy_cash=Decimal(i * 7 % 130))
    rows = wallet_positions(conn, w)
    assert len(rows) == 100 and rows[0].buy_cash >= rows[-1].buy_cash
    assert [r.buy_cash for r in rows] == sorted((r.buy_cash for r in rows), reverse=True)


def test_position_values(conn):
    w = _seed_full(conn)
    first, second = wallet_positions(conn, w)
    assert first.market_title == "Will it rain?" and first.outcome == "Yes"
    assert first.net_shares == Decimal("80") and first.avg_buy_price == Decimal("0.35")
    assert first.final_price == Decimal("1") and first.sell_cash == Decimal("12")
    assert second.final_price is None and second.sell_shares == Decimal("0")


def test_counterparties_from_pair_daily(conn):
    w = add_wallet(conn, address=W1)
    lo = add_wallet(conn, address=W2)  # lower id than W3
    hi = add_wallet(conn, address=W3)
    m = add_market(conn)
    # W1 is wallet_hi for W2 and wallet_lo for W3 (ids are not ordered by address here)
    a, b = sorted((w, lo))
    add_pair_daily(conn, wallet_lo=a, wallet_hi=b, market_id=m, day=D2, n_fills=2, cash_usd=10)
    add_pair_daily(conn, wallet_lo=a, wallet_hi=b, market_id=m, day=D1, n_fills=1, cash_usd=5)
    a, b = sorted((w, hi))
    add_pair_daily(conn, wallet_lo=a, wallet_hi=b, market_id=m, day=D2, n_fills=7, cash_usd=50)
    add_pair_daily(conn, wallet_lo=w, wallet_hi=w, market_id=m, day=D2, cash_usd=999)  # self
    a, b = sorted((w, lo))
    old = D2 - timedelta(days=40)
    add_pair_daily(conn, wallet_lo=a, wallet_hi=b, market_id=m, day=old, cash_usd=1000)
    rows = wallet_counterparties(conn, w, days=30, now=NOW)
    assert [(r.address, r.n_fills, r.cash_usd) for r in rows] == [
        (W3, 7, Decimal("50")),
        (W2, 3, Decimal("15")),
    ]
    assert len(wallet_counterparties(conn, w, days=30, now=NOW, limit=1)) == 1


def test_deposits_newest_first(conn):
    w = add_wallet(conn)
    add_deposit(conn, w, tx_hash="0x" + "01" * 32, ts=NOW - DAY, usdc=Decimal("1"))
    add_deposit(conn, w, tx_hash="0x" + "02" * 32, ts=NOW, usdc=Decimal("2"))
    add_deposit(conn, add_wallet(conn), ts=NOW)
    rows = wallet_deposits(conn, w)
    assert [(r.tx_hash, r.usdc) for r in rows] == [
        ("0x" + "02" * 32, Decimal("2")),
        ("0x" + "01" * 32, Decimal("1")),
    ]
    assert len(wallet_deposits(conn, w, limit=1)) == 1


def test_signals_include_related_wallet(conn):
    w = add_wallet(conn, address=W1)
    other = add_wallet(conn, address=W2)
    lo, hi = sorted((w, other))
    own = add_signal(conn, w, detector="insider", score=40, severity="low")
    pair = add_signal(
        conn, lo, related_wallet_id=hi, detector="wash_pair", score=80, severity="high"
    )
    add_signal(conn, add_wallet(conn), score=90, severity="high")  # unrelated
    assert [s.id for s in wallet_signals(conn, w)] == [pair, own]
    assert [s.id for s in wallet_signals(conn, other)] == [pair]


def test_address_is_case_insensitive(client, conn):
    add_wallet(conn, address="0x" + "ab" * 20)
    assert client.get("/wallets/0x" + "AB" * 20).status_code == 200
    assert client.get("/wallets/0X" + "Ab" * 20).status_code == 404  # prefix must be 0x
    assert get_wallet(conn, "0x" + "aB" * 20).address == "0x" + "ab" * 20


def test_unknown_and_malformed_addresses_are_404(client, conn):
    assert client.get("/wallets/0x" + "9" * 40).status_code == 404
    assert client.get("/wallets/xyz").status_code == 404
    for bad in ("0x" + "1" * 39, "0x" + "1" * 41, "0x" + "g" * 40, "0x" + "1" * 39 + "%00"):
        assert client.get(f"/wallets/{bad}").status_code == 404
    assert client.post("/wallets/xyz/request-stats").status_code == 404
    assert client.post("/wallets/0x" + "9" * 40 + "/request-stats").status_code == 404
    assert get_wallet(conn, "0x" + "1" * 40 + "\n") is None


def test_wallet_without_stats_shows_request_button_and_post_sets_flag(client, conn):
    w = add_wallet(conn, address=W1)
    body = client.get(f"/wallets/{W1}").text
    assert f'action="/wallets/{W1}/request-stats"' in body and "No stats fetched yet." in body
    r = client.post(
        f"/wallets/{W1.upper().replace('0X', '0x')}/request-stats", follow_redirects=False
    )
    assert r.status_code == 303 and r.headers["location"] == f"/wallets/{W1}"
    (requested,) = one(conn, "SELECT stats_requested_at FROM wallets WHERE id = :w", w=w)
    assert requested is not None
    assert "Stats requested" in client.get(f"/wallets/{W1}").text


def test_request_stats_keeps_the_time_of_a_pending_request(client, conn):
    # The enrich loop serves the oldest request first: asking again must not move a waiting
    # wallet to the end of the queue.
    waiting = add_wallet(conn, address=W1, stats_requested_at=NOW - 3 * HOUR)
    again = add_wallet(
        conn, address=W2, stats_requested_at=NOW - 3 * HOUR, stats_fetched_at=NOW - 2 * HOUR
    )
    refetch = add_wallet(
        conn, address=W3, stats_requested_at=NOW - HOUR, stats_fetched_at=NOW - 2 * HOUR
    )
    for address in (W1, W2, W3):
        r = client.post(f"/wallets/{address}/request-stats", follow_redirects=False)
        assert r.status_code == 303
    sql = "SELECT stats_requested_at FROM wallets WHERE id = :w"
    assert one(conn, sql, w=waiting) == (NOW - 3 * HOUR,)
    assert one(conn, sql, w=again) == (NOW,)  # answered before: a new request
    assert one(conn, sql, w=refetch) == (NOW - HOUR,)


def test_request_stats_with_foreign_origin_is_refused(client, conn):
    w = add_wallet(conn, address=W1)
    r = client.post(f"/wallets/{W1}/request-stats", headers={"Origin": "http://evil.example"})
    assert r.status_code == 403
    assert one(conn, "SELECT stats_requested_at FROM wallets WHERE id = :w", w=w) == (None,)


def test_empty_wallet_renders(client, conn):
    add_wallet(conn, address=W1)
    r = client.get(f"/wallets/{W1}")
    assert r.status_code == 200
    for text in (
        "No positions recorded.",
        "No trades in the last 90 days.",
        "No deposits recorded.",
        "No counterparties in the last 30 days.",
        "No signals for this wallet.",
    ):
        assert text in r.text
    assert _chart(r.text, "wallet-daily-cash")["labels"] == []


def test_hostile_pseudonym_is_escaped(client, conn):
    w = add_wallet(conn, address=W1, name=HOSTILE, pseudonym=HOSTILE)
    m = add_market(conn, title=HOSTILE)
    t = add_token(conn, m, outcome=HOSTILE)
    add_wallet_token_stats(conn, w, t, buy_shares=Decimal("1"), buy_cash=Decimal("1"))
    add_signal(conn, w, market_id=m, reasons=[HOSTILE])
    body = client.get(f"/wallets/{W1}").text
    assert HOSTILE not in body
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body
