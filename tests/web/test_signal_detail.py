import re
from datetime import UTC, datetime

import pytest
from factories import add_market, add_signal, add_token, add_trade, add_wallet
from helpers import DAY, HOUR, NOW, TX0, TX1, TX2, TX3, TX4, W1, W2, W3, one

from polscan.web.queries.signals import get_signal, set_review, signal_trades

DISCLAIMER = "Signals are statistical indicators for manual review, not evidence of wrongdoing."
DAY0 = datetime.combine(NOW.date(), datetime.min.time(), tzinfo=UTC)


@pytest.fixture
def sid(conn):
    return add_signal(conn, add_wallet(conn), score=60)


def tx_links(body: str) -> list[str]:
    return re.findall(r"polygonscan\.com/tx/(0x[0-9a-f]+)", body)


def test_detail_shows_features_reasons_and_trades(client, conn):
    w = add_wallet(conn, address=W1, name="alice")
    m = add_market(conn, title="Will it rain?")
    yes = add_token(conn, m, outcome="Yes")
    no = add_token(conn, m, outcome="No")
    add_trade(conn, w, yes, ts=NOW - HOUR, tx_hash=TX0)
    add_trade(conn, w, yes, ts=NOW, tx_hash=TX1, side=-1)
    add_trade(conn, w, no, ts=NOW, tx_hash=TX2)  # other token of the market
    add_trade(conn, add_wallet(conn), yes, ts=NOW, tx_hash=TX3)  # other wallet
    sid = add_signal(
        conn,
        w,
        detector="insider",
        market_id=m,
        token_id=yes,
        score=75,
        severity="high",
        outcome="open",
        features={"points": {"fresh": 25}, "buy_cash": "12000.50", "first_fill": "2026-12-17"},
        reasons=["Wallet was 0.5 days old at its first fill"],
    )
    body = client.get(f"/signals/{sid}").text
    assert (
        "Wallet was 0.5 days old at its first fill" in body
        and body.count("polygonscan.com/tx/0x") == 2
    )
    assert tx_links(body) == [TX1, TX0]  # newest first
    assert DISCLAIMER in body
    assert "points.fresh" in body and "12000.50" in body
    assert f'href="/wallets/{W1}"' in body and "alice" in body and "Will it rain?" in body
    assert "Early large position" in body


def test_unknown_feature_shapes_render(client, conn):
    sid = add_signal(
        conn,
        add_wallet(conn),
        detector="future_detector",
        features={"list": [1, "two"], "nested": {"deep": {"x": None}}, "flag": True},
        reasons="not a list",
    )
    r = client.get(f"/signals/{sid}")
    assert r.status_code == 200
    assert "nested.deep.x" in r.text and "future_detector" in r.text and "not a list" in r.text


# 5000 digits: more than Python converts to an int (`sys.get_int_max_str_digits`).
@pytest.mark.parametrize(
    "path", ["999999", "abc", "-1", "0", "99999999999999999999999", "1.5", "9" * 5000]
)
def test_unknown_signal_is_404(client, path):
    assert client.get(f"/signals/{path}").status_code == 404


@pytest.mark.parametrize("path", ["999999", "abc", "9" * 5000])
def test_review_of_unknown_signal_is_404(client, path):
    r = client.post(f"/signals/{path}/review", data={"status": "watching", "note": ""})
    assert r.status_code == 404


def test_review_updates_status_and_note(client, conn, sid):
    r = client.post(
        f"/signals/{sid}/review",
        data={"status": "watching", "note": "check again after resolution"},
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"] == f"/signals/{sid}"
    assert one(conn, "SELECT status, note FROM signals WHERE id = :i", i=sid) == (
        "watching",
        "check again after resolution",
    )


@pytest.mark.parametrize("status", ["new", "watching", "dismissed", "escalated"])
def test_review_accepts_every_status(client, conn, sid, status):
    r = client.post(f"/signals/{sid}/review", data={"status": status, "note": "x"})
    assert r.status_code == 200
    assert one(conn, "SELECT status FROM signals WHERE id = :i", i=sid) == (status,)


def test_review_with_htmx_returns_the_form_partial(client, conn, sid):
    r = client.post(
        f"/signals/{sid}/review",
        data={"status": "escalated", "note": "look at funding"},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200 and "<html" not in r.text
    assert "<form" in r.text and "look at funding" in r.text and "Saved" in r.text


@pytest.mark.parametrize("status", ["guilty", "", "NEW"])
def test_review_rejects_unknown_status(client, conn, sid, status):
    assert (
        client.post(f"/signals/{sid}/review", data={"status": status, "note": ""}).status_code
        == 422
    )
    assert one(conn, "SELECT status FROM signals WHERE id = :i", i=sid) == ("new",)


def test_review_without_status_is_422(client, sid):
    assert client.post(f"/signals/{sid}/review", data={"note": "x"}).status_code == 422


def test_cross_site_post_is_rejected(client, conn, sid):
    r = client.post(
        f"/signals/{sid}/review",
        data={"status": "dismissed", "note": ""},
        headers={"Origin": "https://evil.example"},
    )
    assert r.status_code == 403
    assert one(conn, "SELECT status FROM signals WHERE id = :i", i=sid) == ("new",)


def test_same_origin_post_is_accepted(client, conn, sid):
    r = client.post(
        f"/signals/{sid}/review",
        data={"status": "dismissed", "note": ""},
        headers={"Origin": "http://localhost"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert one(conn, "SELECT status FROM signals WHERE id = :i", i=sid) == ("dismissed",)


def test_note_is_escaped(client, conn, sid):
    for note in ("<img src=x onerror=1>", "<script>alert(1)</script>"):
        client.post(f"/signals/{sid}/review", data={"status": "watching", "note": note})
        body = client.get(f"/signals/{sid}").text
        assert note not in body
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body


def test_empty_note_is_null_and_long_note_is_cut(conn, sid):
    assert set_review(conn, sid, "watching", "")
    assert one(conn, "SELECT note FROM signals WHERE id = :i", i=sid) == (None,)
    assert set_review(conn, sid, "watching", "a" * 2500)
    assert one(conn, "SELECT length(note) FROM signals WHERE id = :i", i=sid) == (2000,)


def test_long_note_over_http_is_cut_not_refused(client, conn, sid):
    r = client.post(f"/signals/{sid}/review", data={"status": "watching", "note": "b" * 3000})
    assert r.status_code == 200
    assert one(conn, "SELECT length(note) FROM signals WHERE id = :i", i=sid) == (2000,)


def test_note_with_nul_character_is_stored_without_it(client, conn, sid):
    r = client.post(f"/signals/{sid}/review", data={"status": "watching", "note": "a\x00b"})
    assert r.status_code == 200
    assert one(conn, "SELECT note FROM signals WHERE id = :i", i=sid) == ("ab",)


def test_set_review_on_missing_signal_returns_false(conn):
    assert set_review(conn, 999999, "watching", "x") is False


def test_set_review_changes_only_status_and_note(conn):
    w = add_wallet(conn)
    sid = add_signal(conn, w, score=61, features={"a": 1}, reasons=["r"])
    before = one(
        conn, "SELECT score, features, reasons, updated_at FROM signals WHERE id = :i", i=sid
    )
    assert set_review(conn, sid, "escalated", "n")
    after = one(
        conn, "SELECT score, features, reasons, updated_at FROM signals WHERE id = :i", i=sid
    )
    assert before == after


def test_wash_pair_detail_lists_trades_of_both_wallets_on_that_day_only(client, conn):
    a = add_wallet(conn, address=W1)
    b = add_wallet(conn, address=W2)
    c = add_wallet(conn, address=W3)
    m = add_market(conn)
    other = add_market(conn)
    yes = add_token(conn, m, outcome="Yes")
    no = add_token(conn, m, outcome="No")
    elsewhere = add_token(conn, other)
    add_trade(conn, a, yes, ts=DAY0 + HOUR, tx_hash=TX0)
    add_trade(conn, b, no, ts=DAY0 + 2 * HOUR, tx_hash=TX1, side=-1)
    add_trade(conn, a, yes, ts=DAY0 - HOUR, tx_hash=TX2)  # day before
    add_trade(conn, b, yes, ts=DAY0 + DAY, tx_hash=TX3)  # day after
    add_trade(conn, c, yes, ts=DAY0 + HOUR, tx_hash=TX4)  # third wallet
    add_trade(conn, a, elsewhere, ts=DAY0 + HOUR)  # other market
    sid = add_signal(
        conn,
        a,
        detector="wash_pair",
        related_wallet_id=b,
        market_id=m,
        window_day=NOW.date(),
        score=70,
        severity="high",
    )
    body = client.get(f"/signals/{sid}").text
    assert sorted(tx_links(body)) == sorted([TX0, TX1])
    assert f'href="/wallets/{W2}"' in body


def test_wash_self_lists_the_wallets_trades_that_day(conn):
    a = add_wallet(conn)
    m = add_market(conn)
    t = add_token(conn, m)
    add_trade(conn, a, t, ts=DAY0 + HOUR, tx_hash=TX0)
    add_trade(conn, a, t, ts=DAY0 + HOUR, tx_hash=TX1, side=-1)
    sid = add_signal(
        conn, a, detector="wash_self", related_wallet_id=a, market_id=m, window_day=NOW.date()
    )
    trades = signal_trades(conn, get_signal(conn, sid))
    assert sorted(t.tx_hash for t in trades) == sorted([TX0, TX1])
    assert {t.side for t in trades} == {"buy", "sell"}


def test_skill_signal_has_no_trades(client, conn):
    w = add_wallet(conn)
    add_trade(conn, w, add_token(conn, add_market(conn)))
    sid = add_signal(conn, w, detector="skill", features={"z": "3.4", "positions": 25})
    assert signal_trades(conn, get_signal(conn, sid)) == []
    r = client.get(f"/signals/{sid}")
    assert r.status_code == 200 and "polygonscan.com/tx/" not in r.text


def test_get_signal_fields(conn):
    w = add_wallet(conn, address=W1, name="bob")
    m = add_market(conn, title="T")
    t = add_token(conn, m, outcome="No")
    sid = add_signal(conn, w, market_id=m, token_id=t, features={"k": "v"}, reasons=["r1"])
    s = get_signal(conn, sid)
    assert (s.wallet_address, s.wallet_name, s.market_title, s.token_outcome) == (
        W1,
        "bob",
        "T",
        "No",
    )
    assert (s.features, s.reasons, s.note, s.status) == ({"k": "v"}, ["r1"], None, "new")
    assert get_signal(conn, sid + 1000) is None
