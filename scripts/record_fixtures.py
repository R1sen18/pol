"""Record test fixtures from the real Polymarket APIs.

Commands:

- `trades`: two consecutive pages of /v2/trades?taker_only=false&limit=50, written to
  tests/fixtures/data_api/trades_page_{1,2}.json.
- `reads` (default after `trades` in `all`): responses for the enrichment readers,
  taken for the first three distinct 66-character condition ids of trades_page_1.json,
  one condition that is already resolved (newest closed market on Gamma) and the
  wallet of the first row of that page:
  data_api/{tokens,resolutions,user_stats,user_stats_unknown,deposits}.json and
  gamma/{markets,events}.json. The tokens fixture is requested by `condition=`, which
  returns the same rows as `token_id=` for every outcome of those markets.
- `scrub`: rewrite the existing fixture files through `clean_body` without any request.
- `all`: `trades`, then `reads`.

Every body is written through `clean_body`: the values of the profile fields `bio`,
`profile_image`, `profileImage` and `profile_image_optimized` become empty strings
(the code never reads them), and characters outside ASCII are written as \\uXXXX
escapes because the repository holds ASCII files only. Nothing else is altered.

Run: uv run python scripts/record_fixtures.py [trades|reads|scrub|all]
"""

import json
import re
import sys
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx

BASE = "https://data-api.polymarket.com/v2"
GAMMA = "https://gamma-api.polymarket.com"
FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures"
OUT = FIXTURES / "data_api"
GAMMA_OUT = FIXTURES / "gamma"
LIMIT = 50
PAUSE = 0.5
UNKNOWN_WALLET = "0x" + "0" * 39 + "1"
PROFILE_FIELDS = ("bio", "profile_image", "profileImage", "profile_image_optimized")
_PROFILE_VALUE = re.compile(r'("(?:' + "|".join(PROFILE_FIELDS) + r')"\s*:\s*)"(?:[^"\\]|\\.)*"')
_CONDITION_ID = re.compile(r"^0x[0-9a-f]{64}$")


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


def _without_profile(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            k: ("" if k in PROFILE_FIELDS and isinstance(v, str) else _without_profile(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_without_profile(v) for v in value]
    return value


def blank_profile_fields(body: bytes) -> bytes:
    """Replace the string values of the profile fields with "" and keep all other text."""
    text = body.decode("utf-8")
    blanked = _PROFILE_VALUE.sub(r'\1""', text)
    before = json.loads(text, parse_float=Decimal)
    if json.loads(blanked, parse_float=Decimal) != _without_profile(before):
        raise ValueError("blanking changed more than the profile fields")
    return blanked.encode("utf-8")


def clean_body(body: bytes) -> bytes:
    return ascii_json(blank_profile_fields(body))


def write(path: Path, body: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    cleaned = clean_body(body)
    path.write_bytes(cleaned)
    print(f"wrote {path} ({len(cleaned)} bytes)")


def _client(base: str) -> httpx.Client:
    headers = {"User-Agent": "polscan", "Accept-Encoding": "gzip"}
    return httpx.Client(base_url=base, headers=headers, timeout=30.0)


def _get(client: httpx.Client, path: str, params: list[tuple[str, str]]) -> httpx.Response:
    time.sleep(PAUSE)
    response = client.get(path, params=params)
    response.raise_for_status()
    return response


def record_trades() -> None:
    with _client(BASE) as client:
        first = _get(client, "/trades", [("taker_only", "false"), ("limit", str(LIMIT))])
        cursor = first.json()["pagination"]["next_cursor"]
        if not cursor:
            raise SystemExit("first page has no next_cursor; cannot record a second page")
        second = _get(client, "/trades", [("taker_only", "false"), ("cursor", cursor)])
    write(OUT / "trades_page_1.json", first.content)
    write(OUT / "trades_page_2.json", second.content)


def record_reads() -> None:
    page = json.loads((OUT / "trades_page_1.json").read_bytes())
    conditions: list[str] = []
    for row in page["data"]:
        cid = row["condition_id"].lower()
        if _CONDITION_ID.match(cid) and cid not in conditions:
            conditions.append(cid)
    conditions = conditions[:3]
    wallet = page["data"][0]["proxy_wallet"].lower()

    with _client(GAMMA) as gamma, _client(BASE) as data:
        closed = _get(
            gamma,
            "/markets/keyset",
            [("closed", "true"), ("order", "closedTime"), ("ascending", "false"), ("limit", "3")],
        ).json()["markets"]
        resolved = next(m["conditionId"].lower() for m in closed if m.get("conditionId"))
        ids = [*conditions, resolved]
        csv = ",".join(ids)

        write(OUT / "tokens.json", _get(data, "/tokens", [("condition", csv)]).content)
        write(OUT / "resolutions.json", _get(data, "/resolutions", [("condition", csv)]).content)
        write(OUT / "user_stats.json", _get(data, "/user-stats", [("user", wallet)]).content)
        write(
            OUT / "user_stats_unknown.json",
            _get(data, "/user-stats", [("user", UNKNOWN_WALLET)]).content,
        )
        deposits = _get(
            data,
            "/activity",
            [
                ("user", wallet),
                ("type", "DEPOSIT"),
                ("exclude_deposits_withdrawals", "false"),
                ("start", "1"),
                ("limit", "1000"),
            ],
        )
        write(OUT / "deposits.json", deposits.content)

        markets = _get(
            gamma,
            "/markets/keyset",
            [*(("condition_ids", c) for c in ids), ("closed", "any"), ("limit", "100")],
        )
        write(GAMMA_OUT / "markets.json", markets.content)
        event_ids: list[str] = []
        for market in markets.json()["markets"]:
            events = market.get("events") or []
            if events and str(events[0]["id"]) not in event_ids:
                event_ids.append(str(events[0]["id"]))
        events = _get(
            gamma,
            "/events/keyset",
            [*(("id", e) for e in event_ids), ("closed", "any"), ("limit", "100")],
        )
        write(GAMMA_OUT / "events.json", events.content)


def scrub_existing() -> None:
    for path in sorted(FIXTURES.rglob("*.json")):
        write(path, path.read_bytes())


def main(argv: list[str]) -> None:
    command = argv[0] if argv else "all"
    if command == "trades":
        record_trades()
    elif command == "reads":
        record_reads()
    elif command == "scrub":
        scrub_existing()
    elif command == "all":
        record_trades()
        record_reads()
    else:
        raise SystemExit(f"unknown command {command!r}; use trades, reads, scrub or all")


if __name__ == "__main__":
    main(sys.argv[1:])
