import re
from datetime import date

from factories import add_market, add_signal, add_tag, add_wallet
from helpers import DAY, NOW, W1, W2

from polscan.web.paging import decode_cursor, encode_cursor
from polscan.web.queries.signals import SignalFilter, list_signals

DISCLAIMER = "Signals are statistical indicators for manual review, not evidence of wrongdoing."


def ids_in(body: str) -> list[int]:
    return [int(x) for x in re.findall(r'data-signal-id="(\d+)"', body)]


def test_empty_state(client):
    r = client.get("/signals")
    assert r.status_code == 200 and "No signals match" in r.text
    assert DISCLAIMER in r.text


def test_filters_combine(client, conn):
    w = add_wallet(conn, address=W1, name="alice")
    add_signal(conn, w, detector="insider", score=80, severity="high", dedup_key="a")
    add_signal(conn, w, detector="skill", score=55, severity="medium", dedup_key="b")
    add_signal(
        conn, w, detector="insider", score=35, severity="low", dedup_key="c", status="dismissed"
    )
    text_ = client.get("/signals", params={"detector": "insider", "min_score": 50}).text
    assert text_.count('data-signal-id="') == 1 and "alice" in text_


def test_each_filter_narrows(client, conn):
    w = add_wallet(conn)
    a = add_signal(conn, w, score=80, severity="high", status="watching", outcome="won")
    b = add_signal(conn, w, score=40, severity="low", outcome="open", created_at=NOW - 3 * DAY)
    assert ids_in(client.get("/signals", params={"severity": "high"}).text) == [a]
    assert ids_in(client.get("/signals", params={"status": "new"}).text) == [b]
    assert ids_in(client.get("/signals", params={"outcome": "won"}).text) == [a]
    day = (NOW - 3 * DAY).date()
    params = {"date_from": day.isoformat(), "date_to": day.isoformat()}
    assert ids_in(client.get("/signals", params=params).text) == [b]


def test_empty_form_values_mean_no_filter(client, conn):
    a = add_signal(conn, add_wallet(conn), score=60)
    params = {
        "detector": "",
        "severity": "",
        "status": "",
        "outcome": "",
        "tag": "",
        "date_from": "",
        "date_to": "",
        "min_score": "",
        "sort": "",
    }
    r = client.get("/signals", params=params)
    assert r.status_code == 200 and ids_in(r.text) == [a]


def test_tag_filter(client, conn):
    w = add_wallet(conn)
    politics = add_market(conn, title="Election")
    sports = add_market(conn, title="Final")
    add_tag(conn, politics, slug="politics", label="Politics")
    add_tag(conn, sports, slug="sports", label="Sports")
    a = add_signal(conn, w, market_id=politics, score=70, severity="high")
    add_signal(conn, w, market_id=sports, score=70, severity="high")
    add_signal(conn, w, score=70, severity="high")
    assert ids_in(client.get("/signals", params={"tag": "politics"}).text) == [a]


def test_sort_by_score_and_by_time(client, conn):
    w = add_wallet(conn)
    old_high = add_signal(conn, w, score=90, severity="high", created_at=NOW - 2 * DAY)
    new_low = add_signal(conn, w, score=40, severity="low", created_at=NOW)
    assert ids_in(client.get("/signals").text) == [old_high, new_low]
    assert ids_in(client.get("/signals", params={"sort": "time"}).text) == [new_low, old_high]


def test_row_shows_wallets_market_and_reasons(client, conn):
    w = add_wallet(conn, address=W1, name="alice")
    r = add_wallet(conn, address=W2)
    m = add_market(conn, title="Will it rain?")
    add_signal(
        conn,
        w,
        detector="wash_pair",
        related_wallet_id=r,
        market_id=m,
        score=60,
        reasons=["Pair traded 40 fills"],
    )
    body = client.get("/signals").text
    assert f'href="/wallets/{W1}"' in body and f'href="/wallets/{W2}"' in body
    assert "Will it rain?" in body and "Pair traded 40 fills" in body
    assert "Concentrated pair trading" in body


def test_keyset_paging_covers_all_rows_once(client, conn):
    w = add_wallet(conn)
    for i in range(120):
        add_signal(conn, w, score=30 + i % 7, dedup_key=str(i))
    seen, cursor = [], None
    for _ in range(3):
        page = list_signals(conn, SignalFilter(), cursor)
        seen += [r.id for r in page.rows]
        cursor = decode_cursor(page.next_cursor)
    assert len(seen) == len(set(seen)) == 120 and page.next_cursor is None


def test_keyset_paging_by_time(conn):
    w = add_wallet(conn)
    for i in range(70):
        add_signal(conn, w, created_at=NOW - (i % 5) * DAY)
    seen, cursor = [], None
    for _ in range(2):
        page = list_signals(conn, SignalFilter(sort="time"), cursor)
        seen += [r.id for r in page.rows]
        cursor = decode_cursor(page.next_cursor)
    assert len(seen) == len(set(seen)) == 70 and page.next_cursor is None


def test_next_link_keeps_filters(client, conn):
    w = add_wallet(conn)
    for _ in range(55):
        add_signal(conn, w, detector="skill", score=50)
    body = client.get("/signals", params={"detector": "skill"}).text
    assert "detector=skill" in body and "cursor=" in body


def test_htmx_request_returns_partial(client):
    r = client.get("/signals", headers={"HX-Request": "true"})
    assert "<html" not in r.text and "<table" in r.text


def test_page_and_partial_are_not_mixed_up_by_a_cache(client):
    # The filter form pushes the URL of its partial into the history. Without `Vary` the browser
    # answers a later full load of that URL (Back from a signal) with the cached partial.
    for headers in ({}, {"HX-Request": "true"}):
        assert client.get("/signals", headers=headers).headers["vary"] == "HX-Request"


def test_hostile_wallet_name_is_escaped(client, conn):
    add_signal(conn, add_wallet(conn, name="<script>alert(1)</script>"), score=90, severity="high")
    body = client.get("/signals").text
    assert (
        "<script>alert(1)</script>" not in body and "&lt;script&gt;alert(1)&lt;/script&gt;" in body
    )


def test_bad_inputs(client):
    assert client.get("/signals", params={"min_score": "abc"}).status_code == 422
    assert client.get("/signals", params={"cursor": "garbage!"}).status_code == 400
    assert client.get("/signals", params={"severity": "extreme"}).status_code == 422
    assert client.get("/signals", params={"sort": "name"}).status_code == 422
    assert client.get("/signals", params={"date_from": "yesterday"}).status_code == 422
    assert client.get("/signals", params={"min_score": "101"}).status_code == 422
    assert client.get("/signals", params={"tag": "a\x00b"}).status_code == 422


def test_cursor_that_does_not_fit_the_sort_order_is_400(client):
    for sort, values in [
        ("score", ["x", 1]),
        ("score", [1]),
        ("time", [1, 2]),
        ("time", ["not a time", 2]),
        ("time", ["2026-12-17T10:00:00", 2]),  # no zone
        ("score", [1, 2, 3]),
    ]:
        r = client.get("/signals", params={"sort": sort, "cursor": encode_cursor(values)})
        assert r.status_code == 400, (sort, values)


def test_date_filter_is_inclusive(conn):
    w = add_wallet(conn)
    a = add_signal(conn, w, created_at=NOW.replace(hour=23, minute=59))
    d = NOW.date()
    rows = list_signals(conn, SignalFilter(date_from=d, date_to=d), None).rows
    assert [r.id for r in rows] == [a]
    rows = list_signals(conn, SignalFilter(date_to=date.fromordinal(d.toordinal() - 1)), None)
    assert rows.rows == []


def test_date_filter_at_the_calendar_limits_is_not_a_server_error(client, conn):
    a = add_signal(conn, add_wallet(conn))
    for params in ({"date_to": "9999-12-31"}, {"date_from": "0001-01-01", "date_to": "9999-12-31"}):
        r = client.get("/signals", params=params)
        assert r.status_code == 200 and ids_in(r.text) == [a], params
    assert ids_in(client.get("/signals", params={"date_from": "9999-12-31"}).text) == []
    assert ids_in(client.get("/signals", params={"date_to": "0001-01-01"}).text) == []


def test_status_open_means_new_or_watching(client, conn):
    w = add_wallet(conn)
    new = add_signal(conn, w, score=10, status="new")
    watching = add_signal(conn, w, score=20, status="watching")
    add_signal(conn, w, score=30, status="dismissed")
    add_signal(conn, w, score=40, status="escalated")
    r = client.get("/signals", params={"status": "open"})
    assert ids_in(r.text) == [watching, new]
    assert '<option value="open" selected>' in r.text


def test_ascending_order_pages_through_every_signal(client, conn):
    w = add_wallet(conn)
    ids = [add_signal(conn, w, score=score) for score in (50, 10, 50, 30)]
    by_score = [ids[1], ids[3], ids[0], ids[2]]
    assert ids_in(client.get("/signals", params={"dir": "asc"}).text) == by_score
    assert ids_in(client.get("/signals", params={"sort": "time", "dir": "asc"}).text) == sorted(ids)
    first = list_signals(conn, SignalFilter(dir="asc"), None, limit=3)
    rest = list_signals(conn, SignalFilter(dir="asc"), decode_cursor(first.next_cursor), limit=3)
    assert [r.id for r in first.rows + rest.rows] == by_score and rest.next_cursor is None
    by_time = list_signals(conn, SignalFilter(sort="time", dir="asc"), None, limit=3)
    rest = list_signals(
        conn, SignalFilter(sort="time", dir="asc"), decode_cursor(by_time.next_cursor), limit=3
    )
    assert [r.id for r in by_time.rows + rest.rows] == sorted(ids)
    assert client.get("/signals", params={"dir": "sideways"}).status_code == 422


def test_column_headers_sort_on_the_server(client, conn):
    add_signal(conn, add_wallet(conn), score=10)
    body = client.get("/signals", params={"severity": "medium"}).text
    # Sorted by score, highest first: the score header reverses, the time header starts newest.
    assert 'aria-sort="descending"' in body
    assert 'href="/signals?severity=medium&amp;min_score=0&amp;sort=score&amp;dir=asc"' in body
    assert 'href="/signals?severity=medium&amp;min_score=0&amp;sort=time&amp;dir=desc"' in body
    body = client.get("/signals", params={"sort": "time", "dir": "asc"}).text
    assert 'aria-sort="ascending"' in body
    assert 'href="/signals?min_score=0&amp;sort=time&amp;dir=desc"' in body
