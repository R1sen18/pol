import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import httpx

from polscan.polymarket.data_api import DataApi
from polscan.polymarket.http import ApiClient
from polscan.polymarket.types import Deposit, ResolutionInfo, TokenInfo, UserStats

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "data_api"
TOKENS = (FIXTURES / "tokens.json").read_bytes()
RESOLUTIONS = (FIXTURES / "resolutions.json").read_bytes()
USER_STATS = (FIXTURES / "user_stats.json").read_bytes()
USER_STATS_UNKNOWN = (FIXTURES / "user_stats_unknown.json").read_bytes()
DEPOSITS = (FIXTURES / "deposits.json").read_bytes()
UNKNOWN = "0x" + "0" * 39 + "1"
W = json.loads(USER_STATS)["data"]["proxy_wallet"]


def load(body: bytes):
    return json.loads(body, parse_float=Decimal)


def make_api(handler):
    """DataApi on a mock transport; `requests` collects the URL of every request sent."""
    requests: list[str] = []

    def recording(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        return handler(request)

    client = ApiClient(
        "https://api.test/v2",
        min_interval=0.0,
        transport=httpx.MockTransport(recording),
        sleep=lambda _: None,
    )
    return DataApi(client), requests


def serve(body: bytes):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body, headers={"Content-Type": "application/json"})

    return handler


def test_get_tokens_batches_by_50_and_parses():
    api, requests = make_api(serve(TOKENS))
    out = api.get_tokens([str(i) for i in range(120)])
    assert len(requests) == 3
    sizes = [len(httpx.URL(u).params["token_id"].split(",")) for u in requests]
    assert sizes == [50, 50, 20]
    assert isinstance(out[0], TokenInfo) and len(out[0].condition_id) == 66


def test_get_tokens_matches_fixture_values():
    api, _ = make_api(serve(TOKENS))
    out = api.get_tokens(["1"])
    raw = load(TOKENS)["data"]
    assert len(out) == len(raw)
    for token, src in zip(out, raw, strict=True):
        assert token.token_id == src["token_id"]
        assert token.condition_id == src["condition_id"].lower()
        assert token.outcome == (src["outcome"] or None)
        assert token.outcome_index == src["outcome_index"]
        assert token.resolved is src["resolved"]
        assert token.event_id == src["event_id"]
        if src["final_price"] is None:
            assert token.final_price is None
        else:
            assert token.final_price == Decimal(str(src["final_price"]))
            assert isinstance(token.final_price, Decimal)


def test_get_tokens_accepts_final_price_as_string_or_number():
    body = {
        "data": [
            {
                "token_id": "11",
                "condition_id": "0x" + "a" * 64,
                "outcome": "Yes",
                "outcome_index": 0,
                "resolved": True,
                "final_price": "0.0",
                "event_id": 7,
                "unknown_field": 1,
            },
            {
                "token_id": "12",
                "condition_id": "0x" + "a" * 64,
                "outcome": "No",
                "outcome_index": 1,
                "resolved": True,
                "final_price": 0.5,
                "event_id": None,
            },
        ]
    }
    api, _ = make_api(serve(json.dumps(body).encode()))
    a, b = api.get_tokens(["11", "12"])
    assert a.final_price == Decimal("0.0") and b.final_price == Decimal("0.5")
    assert isinstance(b.final_price, Decimal) and b.event_id is None


def test_get_tokens_empty_input_sends_nothing():
    api, requests = make_api(serve(TOKENS))
    assert api.get_tokens([]) == [] and requests == []


def test_get_resolutions_skips_malformed_ids_and_keeps_the_rest():
    good = "0x" + "a" * 64
    short = "0x" + "b" * 62  # not "a" * 62, which is a substring of `good`
    api, requests = make_api(serve(RESOLUTIONS))
    api.get_resolutions([good, short])
    assert len(requests) == 1 and short not in requests[0] and good in requests[0]


def test_get_resolutions_batches_by_20():
    ids = [f"0x{i:064x}" for i in range(45)]
    api, requests = make_api(serve(RESOLUTIONS))
    api.get_resolutions(ids)
    sizes = [len(httpx.URL(u).params["condition"].split(",")) for u in requests]
    assert sizes == [20, 20, 5]


def test_get_resolutions_only_malformed_ids_sends_nothing():
    api, requests = make_api(serve(RESOLUTIONS))
    assert api.get_resolutions(["0x" + "a" * 62]) == [] and requests == []


def test_resolved_at_is_aware_utc():
    ids = [r["condition_id"] for r in load(RESOLUTIONS)["data"]]
    api, _ = make_api(serve(RESOLUTIONS))
    out = api.get_resolutions(ids)
    assert all(isinstance(x, ResolutionInfo) for x in out)
    r = next(x for x in out if x.resolved_at)
    assert r.resolved_at.tzinfo is not None and r.resolved_at.utcoffset().total_seconds() == 0
    src = next(s for s in load(RESOLUTIONS)["data"] if s["condition_id"] == r.condition_id)
    assert r.resolved_at == datetime.fromisoformat(src["resolved_at"])
    assert r.status == src["status"]


def test_unknown_user_returns_none():
    api, requests = make_api(serve(USER_STATS_UNKNOWN))
    assert api.get_user_stats(UNKNOWN) is None
    assert httpx.URL(requests[0]).params["user"] == UNKNOWN


def test_user_stats_with_null_all_time_pnl():
    # fixture copy with "all_time_pnl": null
    body = load(USER_STATS)
    body["data"]["all_time_pnl"] = None
    api, _ = make_api(serve(json.dumps(body, default=str).encode()))
    s = api.get_user_stats(W)
    assert (s.realized_pnl, s.volume_usdc) == (None, None)
    assert s.distinct_markets == body["data"]["trades"]


def test_user_stats_maps_trades_to_distinct_markets():
    fixture = load(USER_STATS)
    api, _ = make_api(serve(USER_STATS))
    s = api.get_user_stats(W)
    assert isinstance(s, UserStats)
    assert s.distinct_markets == fixture["data"]["trades"]
    assert s.realized_pnl == fixture["data"]["all_time_pnl"]["realized_pnl"]
    assert s.volume_usdc == fixture["data"]["all_time_pnl"]["volume_usdc"]
    assert isinstance(s.realized_pnl, Decimal) and isinstance(s.volume_usdc, Decimal)
    assert s.join_date == datetime.fromtimestamp(fixture["data"]["join_date"], UTC)
    assert s.raw == fixture["data"]


def test_user_stats_null_join_date():
    body = load(USER_STATS)
    body["data"]["join_date"] = None
    api, _ = make_api(serve(json.dumps(body, default=str).encode()))
    assert api.get_user_stats(W).join_date is None


def test_deposits_request_includes_deposit_rows():
    api, requests = make_api(serve(DEPOSITS))
    api.get_deposits(W)
    assert (
        "exclude_deposits_withdrawals=false" in requests[0]
        and "type=DEPOSIT" in requests[0]
        and "start=1" in requests[0]
    )
    params = httpx.URL(requests[0]).params
    assert params["user"] == W and params["limit"] == "1000"


def test_deposits_parse_fixture():
    api, _ = make_api(serve(DEPOSITS))
    out = api.get_deposits(W)
    raw = load(DEPOSITS)["data"]
    assert len(out) == len(raw) > 0
    for dep, src in zip(out, raw, strict=True):
        assert isinstance(dep, Deposit)
        assert dep.transaction_hash == src["transaction_hash"].lower()
        assert dep.ts == datetime.fromtimestamp(src["timestamp"], UTC)
        assert dep.usdc == src["usdc_size"] and isinstance(dep.usdc, Decimal)


def _deposit_page(tx: str, cursor: str | None) -> bytes:
    row = {"type": "DEPOSIT", "timestamp": 1797419452, "usdc_size": 1.5, "transaction_hash": tx}
    return json.dumps({"data": [row], "pagination": {"next_cursor": cursor}}).encode()


def test_deposits_follow_cursors_with_same_filters_up_to_max_pages():
    def handler(request: httpx.Request) -> httpx.Response:
        n = int(request.url.params.get("cursor", "0"))
        return httpx.Response(200, content=_deposit_page(f"0x{n:064x}", str(n + 1)))

    api, requests = make_api(handler)
    out = api.get_deposits(W, max_pages=3)
    assert len(requests) == 3 and len(out) == 3
    for url in requests[1:]:
        params = httpx.URL(url).params
        assert params["user"] == W and params["type"] == "DEPOSIT"
        assert params["exclude_deposits_withdrawals"] == "false" and params["start"] == "1"
    assert [httpx.URL(u).params.get("cursor") for u in requests] == [None, "1", "2"]


def test_deposits_stop_when_cursor_is_null():
    def handler(request: httpx.Request) -> httpx.Response:
        cursor = request.url.params.get("cursor")
        return httpx.Response(200, content=_deposit_page("0x" + "b" * 64, None if cursor else "c"))

    api, requests = make_api(handler)
    assert len(api.get_deposits(W)) == 2 and len(requests) == 2
