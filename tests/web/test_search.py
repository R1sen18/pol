from factories import add_market, add_wallet
from helpers import C1, W1

from polscan.web.queries.search import MAX_QUERY_LENGTH, search


def test_full_address_redirects_to_wallet(client, conn):
    add_wallet(conn, address=W1)
    r = client.get("/search", params={"q": W1.upper().replace("0X", "0x")}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/wallets/{W1}"


def test_unknown_full_address_gives_no_results(client, conn):
    r = client.get("/search", params={"q": "0x" + "9" * 40}, follow_redirects=False)
    assert r.status_code == 200 and "No results" in r.text


def test_condition_id_redirects_to_market(client, conn):
    add_market(conn, condition_id=C1)
    r = client.get(
        "/search", params={"q": f"  {C1.upper().replace('0X', '0x')}  "}, follow_redirects=False
    )
    assert r.status_code == 303 and r.headers["location"] == f"/markets/{C1}"
    assert search(conn, "0x" + "0" * 64).redirect is None


def test_address_prefix(conn):
    add_wallet(conn, address="0xabc123" + "0" * 34)
    add_wallet(conn, address="0xabd999" + "0" * 34)
    assert [w.address[:8] for w in search(conn, "0xabc1").wallets] == ["0xabc123"]
    assert [w.address[:8] for w in search(conn, "0xABC1").wallets] == ["0xabc123"]


def test_text_matches_names_and_titles_case_insensitively(conn):
    add_wallet(conn, name="AlphaRaccoon")
    add_wallet(conn, pseudonym="raccoon-fan")
    add_market(conn, title="Will the raccoon win?")
    add_market(conn, slug="the-raccoon-market")
    add_market(conn, title="Unrelated")
    r = search(conn, "RACCOON")
    assert len(r.wallets) == 2 and len(r.markets) == 2


def test_wildcards_are_literal(conn):
    add_market(conn, title="100% sure")
    add_market(conn, title="1000 sure")
    add_market(conn, title="axb")
    add_market(conn, title="back\\slash")
    assert [m.title for m in search(conn, "100%").markets] == ["100% sure"]
    assert search(conn, "a_b").markets == []
    assert [m.title for m in search(conn, "k\\s").markets] == ["back\\slash"]
    assert search(conn, "k\\\\s").markets == []


def test_results_are_limited(conn):
    for n in range(5):
        add_wallet(conn, name=f"limit wallet {n}")
        add_market(conn, title=f"limit market {n}")
    r = search(conn, "limit", limit=3)
    assert len(r.wallets) == 3 and len(r.markets) == 3


def test_long_query_is_cut(conn):
    add_market(conn, title="x" * MAX_QUERY_LENGTH)
    assert len(search(conn, "x" * (MAX_QUERY_LENGTH + 50)).markets) == 1


def test_short_query_message(client):
    assert "Enter at least 3 characters." in client.get("/search", params={"q": "ab"}).text
    assert "Enter at least 3 characters." in client.get("/search").text


def test_no_results_page(client):
    assert "No results" in client.get("/search", params={"q": "zzzzzz"}).text


def test_result_page_links_and_escapes(client, conn):
    add_wallet(conn, address=W1, name="<script>alert(1)</script> fox")
    add_market(conn, condition_id=C1, title="<b>fox</b> market", slug="fox-market")
    body = client.get("/search", params={"q": "fox"}).text
    assert f'href="/wallets/{W1}"' in body and f'href="/markets/{C1}"' in body
    assert "<script>alert(1)</script>" not in body and "&lt;script&gt;" in body
    assert "<b>fox</b>" not in body and 'value="fox"' in body
