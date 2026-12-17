"""Record test fixtures from the real Data API v2 trade feed.

Fetches two consecutive pages of /v2/trades?taker_only=false&limit=50 and writes
the response bodies unchanged to tests/fixtures/data_api/trades_page_{1,2}.json.

Run: uv run python scripts/record_fixtures.py
"""

import time
from pathlib import Path

import httpx

BASE = "https://data-api.polymarket.com/v2"
OUT = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "data_api"
LIMIT = 50


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    headers = {"User-Agent": "polscan", "Accept-Encoding": "gzip"}
    with httpx.Client(base_url=BASE, headers=headers, timeout=30.0) as client:
        first = client.get("/trades", params={"taker_only": "false", "limit": str(LIMIT)})
        first.raise_for_status()
        cursor = first.json()["pagination"]["next_cursor"]
        if not cursor:
            raise SystemExit("first page has no next_cursor; cannot record a second page")
        time.sleep(1.0)
        second = client.get("/trades", params={"taker_only": "false", "cursor": cursor})
        second.raise_for_status()
    for name, response in (("trades_page_1.json", first), ("trades_page_2.json", second)):
        (OUT / name).write_bytes(response.content)
        print(f"wrote {OUT / name} ({len(response.content)} bytes)")


if __name__ == "__main__":
    main()
