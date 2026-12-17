"""Record test fixtures from the real Data API v2 trade feed.

Fetches two consecutive pages of /v2/trades?taker_only=false&limit=50 and writes
the response bodies to tests/fixtures/data_api/trades_page_{1,2}.json. The content
is unchanged; characters outside ASCII are written as \\uXXXX escapes because the
repository holds ASCII files only.

Run: uv run python scripts/record_fixtures.py
"""

import json
import re
import time
from decimal import Decimal
from pathlib import Path

import httpx

BASE = "https://data-api.polymarket.com/v2"
OUT = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "data_api"
LIMIT = 50


def ascii_json(body: bytes) -> bytes:
    """Escape non-ASCII characters of a JSON body as json.dumps(ensure_ascii=True) does.

    In valid JSON such characters occur only inside strings, so everything else,
    number literals included, keeps its exact text and the parsed content is the same.
    """
    text = body.decode("utf-8")
    escaped = re.sub(
        r"[^\x00-\x7f]+", lambda m: json.dumps(m.group(), ensure_ascii=True)[1:-1], text
    )
    if json.loads(escaped, parse_float=Decimal) != json.loads(text, parse_float=Decimal):
        raise ValueError("escaping changed the JSON content")
    return escaped.encode("ascii")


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
        body = ascii_json(response.content)
        (OUT / name).write_bytes(body)
        print(f"wrote {OUT / name} ({len(body)} bytes)")


if __name__ == "__main__":
    main()
