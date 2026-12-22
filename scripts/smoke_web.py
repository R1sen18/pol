"""Smoke check of a running web interface: every page answers below 500.

Usage: uv run python scripts/smoke_web.py BASE_URL   (for example http://127.0.0.1:8000)

Requests `/`, `/signals`, `/trades`, `/search?q=test` and `/healthz`, then the first signal,
wallet and market linked from `/signals` when there is one. Prints every URL with its status.
Exits 1 when a status is 500 or above or a request fails (connection refused, timeout).
"""

import re
import sys

import httpx

PAGES = ("/", "/signals", "/trades", "/markets", "/stats", "/search?q=test", "/healthz")
LINKS = (
    re.compile(r'href="(/signals/\d+)"'),
    re.compile(r'href="(/wallets/[^"]+)"'),
    re.compile(r'href="(/markets/[^"]+)"'),
)


def check(client: httpx.Client, path: str) -> httpx.Response | None:
    """GET `path`; print the result. `None` when the request failed or the status is >= 500."""
    try:
        r = client.get(path)
    except httpx.HTTPError as exc:
        print(f"FAIL {path}: {type(exc).__name__}: {exc}")
        return None
    if r.status_code >= 500:
        print(f"FAIL {r.status_code} {path}")
        return None
    print(f"{r.status_code} {path}")
    return r


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__.strip().splitlines()[2], file=sys.stderr)
        return 2
    failed = False
    with httpx.Client(base_url=argv[1].rstrip("/"), timeout=30) as client:
        signal_list = None
        for path in PAGES:
            r = check(client, path)
            failed |= r is None
            if path == "/signals":
                signal_list = r
        if signal_list is not None:
            for pattern in LINKS:
                match = pattern.search(signal_list.text)
                if match:
                    failed |= check(client, match.group(1)) is None
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
