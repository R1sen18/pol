"""Rate-limited JSON HTTP client with retries for the Polymarket APIs."""

import json
import math
import time
from collections.abc import Callable, Sequence
from decimal import Decimal
from typing import Any

import httpx

DEFAULT_RETRY_AFTER = 5.0
# Longest wait a `Retry-After` header can ask for; a wrong or hostile value must not stop a
# loop for hours.
MAX_RETRY_AFTER = 300.0
TIMEOUT_SECONDS = 30.0


class ApiError(Exception):
    """An API request failed. `status` is 0 when no HTTP response was received."""

    def __init__(self, status: int, code: str | None, message: str) -> None:
        super().__init__(f"{status} {code or '-'}: {message}")
        self.status = status
        self.code = code
        self.message = message


class CursorRejected(ApiError):
    """The API refused a pagination cursor (for example a stale one)."""


def _retry_after(response: httpx.Response) -> float:
    value = response.headers.get("Retry-After")
    if value is None:
        return DEFAULT_RETRY_AFTER
    try:
        seconds = float(value)
    except ValueError:
        # An HTTP date or other text; the API documents seconds.
        return DEFAULT_RETRY_AFTER
    if not math.isfinite(seconds):
        return DEFAULT_RETRY_AFTER
    return min(max(seconds, 0.0), MAX_RETRY_AFTER)


def _error_from(response: httpx.Response) -> ApiError:
    code = None
    message = response.text
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        code = body.get("code")
        message = body.get("error") or message
    return ApiError(response.status_code, code, message)


class ApiClient:
    """GET JSON from one API host, at most one request per `min_interval` seconds.

    429 and 503 wait `Retry-After` seconds (5 when absent, at most 300); other 5xx answers and
    transport errors back off 1, 2, 4, ... seconds. After `max_retries` retries the
    last failure is raised as `ApiError`. Other 4xx answers raise at once.
    """

    def __init__(
        self,
        base_url: str,
        *,
        min_interval: float = 0.2,
        max_retries: int = 6,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.min_interval = min_interval
        self.max_retries = max_retries
        self.retries = 0
        self._sleep = sleep
        self._clock = clock
        self._last_request: float | None = None
        self._client = httpx.Client(
            base_url=base_url,
            transport=transport,
            headers={"Accept-Encoding": "gzip", "User-Agent": "polscan"},
            timeout=TIMEOUT_SECONDS,
        )

    def _throttle(self) -> None:
        now = self._clock()
        if self._last_request is not None:
            wait = self.min_interval - (now - self._last_request)
            if wait > 0:
                self._sleep(wait)
                now = self._clock()
        self._last_request = now

    def get_json(self, path: str, params: Sequence[tuple[str, str]] = ()) -> Any:
        attempt = 0
        while True:
            self._throttle()
            try:
                response = self._client.get(path, params=list(params))
            except httpx.TransportError as exc:
                error = ApiError(0, None, f"{type(exc).__name__}: {exc}")
                delay = float(2**attempt)
            else:
                status = response.status_code
                if status < 400:
                    return json.loads(response.text, parse_float=Decimal)
                error = _error_from(response)
                if status in (429, 503):
                    delay = _retry_after(response)
                elif status >= 500:
                    delay = float(2**attempt)
                else:
                    raise error
            if attempt >= self.max_retries:
                raise error
            attempt += 1
            self.retries += 1
            self._sleep(delay)
