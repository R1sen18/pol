import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import httpx

from polscan.polymarket.gamma_api import GammaApi
from polscan.polymarket.http import ApiClient
from polscan.polymarket.types import GammaMarket, Tag

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "gamma"
MARKETS = (FIXTURES / "markets.json").read_bytes()
EVENTS = (FIXTURES / "events.json").read_bytes()


def load(body: bytes):
    return json.loads(body, parse_float=Decimal)


def make_gamma(body: bytes):
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        return httpx.Response(200, content=body, headers={"Content-Type": "application/json"})

    client = ApiClient(
        "https://gamma.test",
        min_interval=0.0,
        transport=httpx.MockTransport(handler),
        sleep=lambda _: None,
    )
    return GammaApi(client), requests


def test_gamma_markets_use_repeated_params_and_parse_both_date_formats():
    ids = [m["conditionId"] for m in load(MARKETS)["markets"]]
    gamma, requests = make_gamma(MARKETS)
    out = gamma.get_markets(ids)
    assert requests[0].count("condition_ids=") == len(ids) and "closed=any" in requests[0]
    assert "limit=100" in requests[0] and httpx.URL(requests[0]).path == "/markets/keyset"
    assert all(m.end_date is None or m.end_date.tzinfo for m in out)
    # closedTime uses the "2026-12-17 12:00:38.270822+00" form, endDate the "...Z" form.
    assert all(m.closed_time is None or m.closed_time.tzinfo for m in out)
    assert any(m.closed_time for m in out) and any(m.end_date for m in out)


def test_gamma_markets_match_fixture_values():
    raw = load(MARKETS)["markets"]
    gamma, _ = make_gamma(MARKETS)
    out = gamma.get_markets([m["conditionId"] for m in raw])
    assert len(out) == len(raw)
    for m, src in zip(out, raw, strict=True):
        assert isinstance(m, GammaMarket)
        assert m.condition_id == src["conditionId"].lower()
        assert m.gamma_market_id == int(src["id"])
        assert (m.title, m.slug) == (src["question"], src["slug"])
        assert m.closed is src["closed"] and m.neg_risk is bool(src.get("negRisk"))
        assert m.resolution_status == src.get("resolutionStatus")
        assert m.event_id == int(src["events"][0]["id"])
        assert m.event_slug == src["events"][0]["slug"]
        assert m.start_date == datetime.fromisoformat(src["startDate"])
        assert m.closed_time == datetime.fromisoformat(src["closedTime"])
        if src.get("volumeNum") is None:
            assert m.volume_usd is None
        else:
            assert m.volume_usd == Decimal(str(src["volumeNum"]))
        if src.get("liquidityNum") is None:
            assert m.liquidity_usd is None
        else:
            assert m.liquidity_usd == Decimal(str(src["liquidityNum"]))


def test_gamma_markets_parse_dates_as_utc():
    body = {
        "markets": [
            {
                "id": "5",
                "conditionId": "0x" + "C" * 64,
                "question": "Q",
                "slug": "q",
                "startDate": None,
                "endDate": "2026-12-17T20:00:00Z",
                "closed": False,
                "closedTime": "2026-12-17 11:09:37.221319+00",
                "volumeNum": None,
                "events": [],
            }
        ]
    }
    gamma, _ = make_gamma(json.dumps(body).encode())
    (m,) = gamma.get_markets(["0x" + "c" * 64])
    assert m.end_date == datetime(2026, 12, 17, 20, 0, tzinfo=UTC)
    assert m.closed_time == datetime(2026, 12, 17, 11, 9, 37, 221319, tzinfo=UTC)
    assert m.start_date is None and m.volume_usd is None and m.liquidity_usd is None
    assert m.condition_id == "0x" + "c" * 64
    assert (m.event_id, m.event_slug, m.resolution_status, m.neg_risk) == (None, None, None, False)


def test_gamma_markets_batch_by_90():
    gamma, requests = make_gamma(b'{"markets": []}')
    assert gamma.get_markets([f"0x{i:064x}" for i in range(150)]) == []
    assert [u.count("condition_ids=") for u in requests] == [90, 60]


def test_gamma_markets_request_with_cursor_fits_the_url_limit():
    # The CDN in front of Gamma answers 414 above 8192 bytes; a cursor is about 220 characters.
    gamma, requests = make_gamma(b'{"markets": []}')
    gamma.get_markets([f"0x{i:064x}" for i in range(90)])
    live_url = requests[0].replace("https://gamma.test", "https://gamma-api.polymarket.com")
    assert len(live_url) + len("&after_cursor=") + 300 < 8192


def _market(market_id: int) -> dict:
    return {"id": str(market_id), "conditionId": f"0x{market_id:064x}", "events": []}


def test_gamma_markets_follow_next_cursor_with_the_same_filters():
    pages = {
        None: {"markets": [_market(1), _market(2)], "next_cursor": "c1"},
        "c1": {"markets": [_market(3)], "next_cursor": "c2"},
        "c2": {"markets": []},
    }
    requests: list[httpx.URL] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request.url)
        return httpx.Response(200, json=pages[request.url.params.get("after_cursor")])

    client = ApiClient(
        "https://gamma.test",
        min_interval=0.0,
        transport=httpx.MockTransport(handler),
        sleep=lambda _: None,
    )
    ids = [f"0x{i:064x}" for i in (1, 2, 3)]
    out = GammaApi(client).get_markets(ids)
    assert [m.gamma_market_id for m in out] == [1, 2, 3]
    assert [u.params.get("after_cursor") for u in requests] == [None, "c1", "c2"]
    for url in requests:
        assert url.params.get_list("condition_ids") == ids
        assert url.params["closed"] == "any" and url.params["limit"] == "100"


def test_gamma_markets_stop_on_an_empty_page_that_still_names_a_cursor():
    gamma, requests = make_gamma(b'{"markets": [], "next_cursor": "again"}')
    assert gamma.get_markets(["0x" + "c" * 64]) == [] and len(requests) == 1


def test_gamma_event_tags():
    event_id = int(load(EVENTS)["events"][0]["id"])
    gamma, requests = make_gamma(EVENTS)
    tags = gamma.get_event_tags([event_id])
    assert all(isinstance(t, Tag) for t in tags[event_id])
    assert httpx.URL(requests[0]).path == "/events/keyset"
    assert requests[0].count("id=") == 1 and "closed=any" in requests[0]
    src = load(EVENTS)["events"][0]["tags"]
    assert [(t.id, t.label, t.slug) for t in tags[event_id]] == [
        (int(s["id"]), s["label"], s["slug"]) for s in src
    ]


def test_gamma_event_tags_batch_by_50_and_key_every_returned_event():
    gamma, requests = make_gamma(EVENTS)
    tags = gamma.get_event_tags(list(range(1, 61)))
    assert len(requests) == 2
    assert [httpx.URL(u).params.get_list("id") for u in requests][1] == [
        str(i) for i in range(51, 61)
    ]
    assert set(tags) == {int(e["id"]) for e in load(EVENTS)["events"]}
