import re
from datetime import UTC, datetime
from decimal import Decimal

from factories import add_market, add_token, add_trade, add_wallet
from helpers import HOUR, NOW, SEC, W1, W2

from polscan.web.paging import decode_cursor, encode_cursor
from polscan.web.queries.trades import TradeFilter, list_trades, time_window


def tx_hashes(body: str) -> list[str]:
    return re.findall(r'href="https://polygonscan.com/tx/(0x[0-9a-f]+)"', body)


def seed_market(conn, title="Will it rain?", n_tokens=2):
    m = add_market(conn, title=title)
    tokens = [
        add_token(conn, m, outcome=o, outcome_index=i)
        for i, o in enumerate(["Yes", "No", "Maybe"][:n_tokens])
    ]
    return m, tokens


def test_filter_by_wallet_side_and_min_cash(conn):
    w1 = add_wallet(conn, address=W1)
    w2 = add_wallet(conn, address=W2)
    _, (yes, no) = seed_market(conn)
    add_trade(conn, w1, yes, ts=NOW - HOUR, side=1, cash_usd=Decimal("250"))
    add_trade(conn, w1, no, ts=NOW - 2 * HOUR, side=1, cash_usd=Decimal("100"))
    add_trade(conn, w1, yes, ts=NOW - 3 * HOUR, side=1, cash_usd=Decimal("99.99"))
    add_trade(conn, w1, yes, ts=NOW - 4 * HOUR, side=-1, cash_usd=Decimal("500"))
    add_trade(conn, w2, yes, ts=NOW - HOUR, side=1, cash_usd=Decimal("700"))
    f = TradeFilter(wallet=W1, side="BUY", min_cash=Decimal("100"))
    page = list_trades(conn, f, None, now=NOW)
    # TradeView (shared with the signal pages) spells the side in lower case.
    assert [(t.side, t.cash_usd) for t in page.rows] == [
        ("buy", Decimal("250")),
        ("buy", Decimal("100")),
    ]
    assert all(t.wallet_address == W1 for t in page.rows)


def test_wallet_filter_ignores_case(conn):
    w = add_wallet(conn, address="0x" + "ab" * 20)
    _, (yes, _no) = seed_market(conn)
    add_trade(conn, w, yes, ts=NOW - HOUR)
    for spelled in ("0x" + "ab" * 20, "0x" + "AB" * 20, " 0x" + "aB" * 20 + " "):
        assert len(list_trades(conn, TradeFilter(wallet=spelled), None, now=NOW).rows) == 1


def test_market_filter_covers_all_tokens_of_the_market(conn):
    w = add_wallet(conn)
    m, (yes, no, maybe) = seed_market(conn, n_tokens=3)
    _, (other, _o2) = seed_market(conn, title="Other")
    add_trade(conn, w, yes, ts=NOW - HOUR)
    add_trade(conn, w, no, ts=NOW - 2 * HOUR)
    add_trade(conn, w, maybe, ts=NOW - 3 * HOUR)
    add_trade(conn, w, other, ts=NOW - HOUR)
    cid = conn.exec_driver_sql("SELECT condition_id FROM markets WHERE id = %s", (m,)).scalar()
    page = list_trades(conn, TradeFilter(market=cid.upper().replace("0X", "0x")), None, now=NOW)
    assert [t.outcome for t in page.rows] == ["Yes", "No", "Maybe"]
    assert {t.market_title for t in page.rows} == {"Will it rain?"}


def test_wallet_or_market_filter_is_not_clamped(conn):
    w = add_wallet(conn, address=W1)
    _, (yes, _no) = seed_market(conn)
    add_trade(conn, w, yes, ts=NOW - HOUR)
    add_trade(conn, w, yes, ts=NOW - 30 * 24 * HOUR)
    assert len(list_trades(conn, TradeFilter(wallet=W1), None, now=NOW).rows) == 2


def test_unfiltered_query_is_clamped_to_24_hours(conn):
    w = add_wallet(conn)
    _, (yes, _no) = seed_market(conn)
    add_trade(conn, w, yes, ts=NOW - HOUR)
    add_trade(conn, w, yes, ts=NOW - 30 * HOUR)
    assert len(list_trades(conn, TradeFilter(), None, now=NOW).rows) == 1


def test_clamp_ends_at_ts_to_and_overrides_an_earlier_ts_from(conn):
    w = add_wallet(conn)
    _, (yes, _no) = seed_market(conn)
    for hours in (1, 30, 50, 80):
        add_trade(conn, w, yes, ts=NOW - hours * HOUR)
    f = TradeFilter(ts_from=NOW - 100 * HOUR, ts_to=NOW - 29 * HOUR)
    rows = list_trades(conn, f, None, now=NOW).rows
    assert [r.ts for r in rows] == [NOW - 30 * HOUR, NOW - 50 * HOUR]
    assert time_window(f, NOW) == (NOW - 53 * HOUR, NOW - 29 * HOUR)
    # A ts_from inside the 24 hours narrows the window further.
    f = TradeFilter(ts_from=NOW - 2 * HOUR)
    assert time_window(f, NOW) == (NOW - 2 * HOUR, NOW)


def test_time_window_near_the_minimum_date_does_not_overflow():
    tiny = datetime(1, 1, 1, 1, tzinfo=UTC)
    lo, hi = time_window(TradeFilter(ts_to=tiny), NOW)
    assert hi == tiny and lo <= hi


def test_paging_over_identical_timestamps(conn):
    w = add_wallet(conn)
    _, (yes, _no) = seed_market(conn)
    for _ in range(120):
        add_trade(conn, w, yes, ts=NOW - SEC)
    seen, cursor, pages = [], None, 0
    while True:
        page = list_trades(conn, TradeFilter(), cursor, now=NOW)
        pages += 1
        seen += [t.tx_hash for t in page.rows]
        if page.next_cursor is None:
            break
        cursor = decode_cursor(page.next_cursor)
    assert pages == 3 and len(seen) == len(set(seen)) == 120


def test_paging_by_market_over_several_tokens(conn):
    w = add_wallet(conn)
    m, (yes, no) = seed_market(conn)
    for i in range(60):
        add_trade(conn, w, yes if i % 2 else no, ts=NOW - (i % 7) * SEC)
    cid = conn.exec_driver_sql("SELECT condition_id FROM markets WHERE id = %s", (m,)).scalar()
    seen, cursor = [], None
    for _ in range(2):
        page = list_trades(conn, TradeFilter(market=cid), cursor, now=NOW)
        seen += [(t.ts, t.tx_hash) for t in page.rows]
        cursor = decode_cursor(page.next_cursor) if page.next_cursor else None
    assert len(seen) == len(set(seen)) == 60 and page.next_cursor is None
    stamps = [ts for ts, _ in seen]
    assert stamps == sorted(stamps, reverse=True)


def test_empty_state(client):
    r = client.get("/trades")
    assert r.status_code == 200 and "No trades match" in r.text
    assert "24 hours" in r.text


def test_page_lists_trades(client, conn):
    w = add_wallet(conn, address=W1)
    _, (yes, _no) = seed_market(conn, title="<script>alert(1)</script>")
    add_trade(conn, w, yes, ts=NOW - HOUR, tx_hash="0x" + "ab" * 32)
    r = client.get("/trades", params={"ts_to": NOW.isoformat()})
    assert r.status_code == 200 and tx_hashes(r.text) == ["0x" + "ab" * 32]
    assert "<script>alert(1)</script>" not in r.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in r.text


def test_unknown_wallet_gives_empty_page(client):
    r = client.get("/trades", params={"wallet": "0x" + "9" * 40})
    assert r.status_code == 200 and "No trades match" in r.text
    assert "No wallet with this address" in r.text


def test_unknown_market_gives_empty_page(client):
    r = client.get("/trades", params={"market": "0x12"})
    assert r.status_code == 200 and "No trades match" in r.text
    assert "No market with this condition id" in r.text


def test_empty_form_values_mean_no_filter(client, conn):
    w = add_wallet(conn)
    _, (yes, _no) = seed_market(conn)
    add_trade(conn, w, yes, ts=NOW - HOUR)
    params = {"wallet": "", "market": "", "side": "", "min_cash": "", "ts_from": "", "ts_to": ""}
    params["ts_to"] = NOW.isoformat()
    r = client.get("/trades", params=params)
    assert r.status_code == 200 and len(tx_hashes(r.text)) == 1


def test_naive_times_from_the_form_are_utc(client, conn):
    w = add_wallet(conn)
    _, (yes, _no) = seed_market(conn)
    add_trade(conn, w, yes, ts=NOW - HOUR)
    naive = (NOW - 30 * 60 * SEC).replace(tzinfo=None).strftime("%Y-%m-%dT%H:%M")
    assert tx_hashes(client.get("/trades", params={"ts_to": naive}).text) != []
    naive = (NOW - 90 * 60 * SEC).replace(tzinfo=None).strftime("%Y-%m-%dT%H:%M")
    assert tx_hashes(client.get("/trades", params={"ts_to": naive}).text) == []


def test_next_link_keeps_filters_and_pages(client, conn):
    w = add_wallet(conn, address=W1)
    _, (yes, _no) = seed_market(conn)
    for i in range(55):
        add_trade(conn, w, yes, ts=NOW - i * SEC, side=-1)
    r = client.get("/trades", params={"wallet": W1, "side": "SELL"})
    assert len(tx_hashes(r.text)) == 50
    m = re.search(r'href="(/trades\?[^"]*cursor=[^"]*)"', r.text)
    assert m and "side=SELL" in m.group(1) and f"wallet={W1}" in m.group(1)
    r2 = client.get(m.group(1).replace("&amp;", "&"))
    assert len(tx_hashes(r2.text)) == 5 and "cursor=" not in r2.text


def test_htmx_request_returns_partial(client):
    r = client.get("/trades", headers={"HX-Request": "true"})
    assert r.status_code == 200 and "<html" not in r.text and "No trades match" in r.text


def test_page_and_partial_are_not_mixed_up_by_a_cache(client):
    for headers in ({}, {"HX-Request": "true"}):
        assert client.get("/trades", headers=headers).headers["vary"] == "HX-Request"


def test_bad_filter_values(client):
    assert client.get("/trades", params={"side": "HOLD"}).status_code == 422
    assert client.get("/trades", params={"min_cash": "abc"}).status_code == 422
    assert client.get("/trades", params={"min_cash": "-1"}).status_code == 422
    assert client.get("/trades", params={"min_cash": "NaN"}).status_code == 422
    assert client.get("/trades", params={"min_cash": "Infinity"}).status_code == 422
    assert client.get("/trades", params={"min_cash": "1e999999"}).status_code == 422
    assert client.get("/trades", params={"min_cash": "1e-999999"}).status_code == 422
    assert client.get("/trades", params={"ts_from": "yesterday"}).status_code == 422
    assert client.get("/trades", params={"ts_to": "2026-13-45"}).status_code == 422
    assert client.get("/trades", params={"wallet": "a\x00b"}).status_code == 422
    assert client.get("/trades", params={"market": "x" * 1000}).status_code == 422
    assert client.get("/trades", params={"cursor": "garbage!"}).status_code == 400


def test_extreme_times_are_not_server_errors(client):
    for params in (
        {"ts_to": "0001-01-01T00:00:00Z"},
        {"ts_from": "9999-12-31T23:59:59Z"},
        {"ts_to": "9999-12-31T23:59:59+00:00"},
        {"ts_from": "0001-01-01T00:00:00+14:00"},
    ):
        r = client.get("/trades", params=params)
        assert r.status_code in (200, 422), params


def test_cursor_that_does_not_fit_is_400(client):
    for values in [
        [1, "ab"],
        ["2026-12-17T10:00:00+00:00"],
        ["2026-12-17T10:00:00+00:00", "zz"],
        ["2026-12-17T10:00:00+00:00", 5],
        ["not a time", "ab"],
        ["2026-12-17T10:00:00", "ab"],  # no zone
        ["2026-12-17T10:00:00+00:00", "ab", "cd"],
    ]:
        r = client.get("/trades", params={"cursor": encode_cursor(values)})
        assert r.status_code == 400, values


def test_cursor_is_checked_when_the_wallet_or_market_is_unknown(client, conn):
    add_market(conn, condition_id="0x" + "cd" * 32)  # known, without tokens
    bad = encode_cursor([1, 2])
    for params in (
        {"wallet": "0x" + "9" * 40},
        {"market": "0x" + "9" * 64},
        {"market": "0x" + "cd" * 32},
    ):
        assert client.get("/trades", params={**params, "cursor": bad}).status_code == 400, params
