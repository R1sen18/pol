import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from polscan.polymarket.data_api import DataApi
from polscan.polymarket.http import ApiClient, ApiError, CursorRejected

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "data_api"
PAGE_1 = (FIXTURES / "trades_page_1.json").read_bytes()
PAGE_2 = (FIXTURES / "trades_page_2.json").read_bytes()


def make_api(handler, **kwargs):
    sent: list[httpx.Request] = []

    def recording(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return handler(request)

    client = ApiClient(
        "https://api.test/v2",
        min_interval=0.0,
        transport=httpx.MockTransport(recording),
        sleep=lambda _: None,
    )
    return DataApi(client, **kwargs), sent


def serve_fixtures(request: httpx.Request) -> httpx.Response:
    assert request.url.path == "/v2/trades"
    body = PAGE_2 if "cursor" in request.url.params else PAGE_1
    return httpx.Response(200, content=body, headers={"Content-Type": "application/json"})


def test_recorded_fixtures_are_ascii():
    # Repository rule: ASCII only. record_fixtures.py escapes other characters as \uXXXX.
    for path in sorted(FIXTURES.parent.rglob("*.json")):
        assert path.read_bytes().isascii(), path


def test_first_page_parses_rows():
    api, _ = make_api(serve_fixtures)
    page = api.fetch_trades_page()
    assert len(page.rows) == 50 and page.request_cursor is None and page.next_cursor
    r = page.rows[0]
    assert isinstance(r.price, Decimal) and r.side in {"BUY", "SELL"}
    assert r.proxy_wallet == r.proxy_wallet.lower() and len(r.transaction_hash) == 66


def test_rows_match_fixture_values():
    api, _ = make_api(serve_fixtures)
    page = api.fetch_trades_page()
    raw = json.loads(PAGE_1, parse_float=Decimal)
    assert page.next_cursor == raw["pagination"]["next_cursor"]
    for row, src in zip(page.rows, raw["data"], strict=True):
        assert row.proxy_wallet == src["proxy_wallet"].lower()
        assert row.condition_id == src["condition_id"].lower()
        assert row.transaction_hash == src["transaction_hash"].lower()
        assert row.token_id == src["token_id"]
        assert row.size == src["size"] and isinstance(row.size, Decimal)
        assert row.price == src["price"]
        assert row.timestamp == src["timestamp"] and isinstance(row.timestamp, int)
        assert row.outcome_index == src["outcome_index"]
        assert (row.title, row.slug, row.event_slug, row.outcome) == (
            src["title"],
            src["slug"],
            src["event_slug"],
            src["outcome"],
        )
        assert (row.name, row.pseudonym) == (src["name"], src["pseudonym"])


def test_second_page_carries_request_cursor():
    api, _ = make_api(serve_fixtures)
    first = api.fetch_trades_page()
    second = api.fetch_trades_page(first.next_cursor)
    assert second.request_cursor == first.next_cursor
    assert len(second.rows) == 50
    assert second.rows[0].timestamp <= first.rows[-1].timestamp


def test_first_request_params():
    api, sent = make_api(serve_fixtures)
    api.fetch_trades_page()
    sent_params = dict(sent[0].url.params.multi_items())
    assert sent_params == {"taker_only": "false", "limit": "1000"}


def test_page_limit_is_configurable():
    api, sent = make_api(serve_fixtures, page_limit=50)
    api.fetch_trades_page()
    assert dict(sent[0].url.params.multi_items())["limit"] == "50"


def test_cursor_request_omits_limit():
    api, sent = make_api(serve_fixtures)
    api.fetch_trades_page("abc")
    sent_params = dict(sent[0].url.params.multi_items())
    assert sent_params == {"taker_only": "false", "cursor": "abc"}


def test_rejected_cursor_raises_cursor_rejected():
    body = {"error": "invalid cursor", "code": "invalid_request", "retryable": False}
    api, _ = make_api(lambda request: httpx.Response(400, json=body))
    with pytest.raises(CursorRejected) as e:
        api.fetch_trades_page("stale")
    assert e.value.status == 400 and e.value.code == "invalid_request"


def test_400_without_cursor_is_plain_api_error():
    body = {"error": "bad", "code": "invalid_request", "retryable": False}
    api, _ = make_api(lambda request: httpx.Response(400, json=body))
    with pytest.raises(ApiError) as e:
        api.fetch_trades_page()
    assert not isinstance(e.value, CursorRejected)


def test_empty_page_with_cursor():
    body = {"data": [], "pagination": {"limit": 1000, "has_more": True, "next_cursor": "n2"}}
    api, _ = make_api(lambda request: httpx.Response(200, json=body))
    page = api.fetch_trades_page("n1")
    assert page.rows == [] and page.next_cursor == "n2" and page.request_cursor == "n1"


def test_last_page_has_no_next_cursor():
    body = {"data": [], "pagination": {"limit": 1000, "has_more": False, "next_cursor": None}}
    api, _ = make_api(lambda request: httpx.Response(200, json=body))
    assert api.fetch_trades_page().next_cursor is None
