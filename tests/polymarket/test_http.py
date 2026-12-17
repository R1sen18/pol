from decimal import Decimal

import httpx
import pytest

from polscan.polymarket.http import MAX_RETRY_AFTER, ApiClient, ApiError


def make_client(responses, *, max_retries=6, min_interval=0.0, clock=None):
    """Client whose transport answers with `responses` in order (the last one repeats)."""
    sleeps: list[float] = []
    requests: list[httpx.Request] = []
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, Exception):
            raise item
        return item

    client = ApiClient(
        "https://api.test/v2",
        min_interval=min_interval,
        max_retries=max_retries,
        transport=httpx.MockTransport(handler),
        sleep=sleeps.append,
        clock=clock or (lambda: 0.0),
    )
    return client, sleeps, requests


def test_429_waits_retry_after_then_succeeds():
    client, sleeps, _ = make_client(
        [
            httpx.Response(429, headers={"Retry-After": "7"}, json={"error": "slow down"}),
            httpx.Response(200, json={"data": []}),
        ]
    )
    assert client.get_json("/x") == {"data": []}
    assert sleeps == [7.0] and client.retries == 1


def test_503_without_header_waits_default():
    client, sleeps, _ = make_client(
        [httpx.Response(503, text="unavailable"), httpx.Response(200, json={"data": []})]
    )
    assert client.get_json("/x") == {"data": []}
    assert sleeps == [5.0]


@pytest.mark.parametrize("value", ["Wed, 21 Oct 2026 07:28:00 GMT", "soon", "", "nan", "inf"])
def test_unusable_retry_after_waits_default(value):
    client, sleeps, _ = make_client(
        [
            httpx.Response(429, headers={"Retry-After": value}, json={"error": "slow down"}),
            httpx.Response(200, json={"data": []}),
        ]
    )
    assert client.get_json("/x") == {"data": []}
    assert sleeps == [5.0]


def test_429_after_max_retries_raises_api_error():
    client, sleeps, requests = make_client(
        [httpx.Response(429, headers={"Retry-After": "2"}, json={"code": "rate_limited"})],
        max_retries=2,
    )
    with pytest.raises(ApiError) as e:
        client.get_json("/x")
    assert e.value.status == 429 and e.value.code == "rate_limited"
    assert sleeps == [2.0, 2.0] and len(requests) == 3 and client.retries == 2


def test_500_backs_off_exponentially_then_raises():
    client, sleeps, requests = make_client([httpx.Response(500, text="boom")], max_retries=3)
    with pytest.raises(ApiError) as e:
        client.get_json("/x")
    assert e.value.status == 500 and sleeps == [1.0, 2.0, 4.0]
    assert len(requests) == 4 and client.retries == 3


def test_transport_error_is_retried():
    client, sleeps, _ = make_client(
        [httpx.ConnectError("refused"), httpx.Response(200, json={"data": [1]})]
    )
    assert client.get_json("/x") == {"data": [1]}
    assert sleeps == [1.0] and client.retries == 1


def test_transport_error_after_max_retries_raises_api_error():
    client, sleeps, _ = make_client([httpx.ReadTimeout("slow")], max_retries=2)
    with pytest.raises(ApiError) as e:
        client.get_json("/x")
    assert e.value.status == 0 and e.value.code is None and "ReadTimeout" in e.value.message
    assert sleeps == [1.0, 2.0]


def test_400_raises_immediately_with_code():
    body = {"error": "bad", "code": "invalid_request", "retryable": False, "trace_id": "t"}
    client, sleeps, _ = make_client([httpx.Response(400, json=body)])
    with pytest.raises(ApiError) as e:
        client.get_json("/x")
    assert e.value.status == 400
    assert e.value.code == "invalid_request" and e.value.message == "bad"
    assert sleeps == []


def test_404_without_json_body_raises_without_code():
    client, sleeps, _ = make_client([httpx.Response(404, text="not found")])
    with pytest.raises(ApiError) as e:
        client.get_json("/x")
    assert e.value.status == 404 and e.value.code is None and sleeps == []


def test_numbers_are_decimal():
    client, _, _ = make_client(
        [httpx.Response(200, content=b'{"data": [{"price": 0.8200000001, "n": 3}]}')]
    )
    data = client.get_json("/x")["data"][0]
    assert data["price"] == Decimal("0.8200000001") and isinstance(data["price"], Decimal)
    assert data["n"] == 3


def test_min_interval_is_respected():
    times = iter([10.0, 10.05, 10.2])
    client, sleeps, _ = make_client(
        [httpx.Response(200, json={"data": []})], min_interval=0.2, clock=lambda: next(times)
    )
    client.get_json("/x")
    client.get_json("/x")
    assert sleeps == [pytest.approx(0.15)]


def test_retry_waits_at_least_min_interval_after_the_failed_request():
    # request at 10.0 fails; the retry sleep is recorded but the fake clock has only reached 10.1
    times = iter([10.0, 10.1, 10.2])
    client, sleeps, _ = make_client(
        [
            httpx.Response(429, headers={"Retry-After": "0"}, json={"error": "slow down"}),
            httpx.Response(200, json={"data": []}),
        ],
        min_interval=0.2,
        clock=lambda: next(times),
    )
    client.get_json("/x")
    assert sleeps == [0.0, pytest.approx(0.1)]


def test_request_url_params_and_headers():
    client, _, requests = make_client([httpx.Response(200, json={"data": []})])
    client.get_json("/trades", [("a", "1"), ("b", "x y")])
    (request,) = requests
    assert request.url.path == "/v2/trades"
    assert request.url.params.multi_items() == [("a", "1"), ("b", "x y")]
    assert request.headers["User-Agent"] == "polscan"
    assert request.headers["Accept-Encoding"] == "gzip"


def test_retry_after_is_capped():
    # A wrong or hostile header must not put the process to sleep for hours.
    client, sleeps, _ = make_client(
        [
            httpx.Response(429, headers={"Retry-After": "86400"}, json={"error": "slow down"}),
            httpx.Response(200, json={"data": []}),
        ]
    )
    assert client.get_json("/x") == {"data": []}
    assert sleeps == [MAX_RETRY_AFTER] and MAX_RETRY_AFTER == 300.0
