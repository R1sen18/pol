"""Reader for the Polymarket Gamma API (market metadata and event tags)."""

from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from polscan.polymarket.data_api import batched, parse_datetime
from polscan.polymarket.http import ApiClient
from polscan.polymarket.types import GammaMarket, Tag

# 100 ids make a URL of 8168 bytes, which the CDN still accepts (it answers 414 above
# 8192) but which leaves no room for `after_cursor`; 90 ids leave about 800 bytes.
MARKETS_PER_REQUEST = 90
EVENTS_PER_REQUEST = 50
PAGE_LIMIT = "100"


def _optional_decimal(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    return Decimal(str(value))


def parse_market(raw: dict[str, Any]) -> GammaMarket:
    events = raw.get("events") or []
    event = events[0] if events else {}
    event_id = event.get("id")
    return GammaMarket(
        condition_id=raw["conditionId"].lower(),
        gamma_market_id=int(raw["id"]),
        title=raw.get("question") or "",
        slug=raw.get("slug") or "",
        start_date=parse_datetime(raw.get("startDate")),
        end_date=parse_datetime(raw.get("endDate")),
        closed=bool(raw.get("closed")),
        closed_time=parse_datetime(raw.get("closedTime")),
        neg_risk=bool(raw.get("negRisk")),
        volume_usd=_optional_decimal(raw.get("volumeNum")),
        liquidity_usd=_optional_decimal(raw.get("liquidityNum")),
        resolution_status=raw.get("resolutionStatus"),
        event_id=None if event_id in (None, "") else int(event_id),
        event_slug=event.get("slug"),
    )


class GammaApi:
    def __init__(self, client: ApiClient) -> None:
        self.client = client

    def get_markets(self, condition_ids: Sequence[str]) -> list[GammaMarket]:
        """Markets for the given condition ids, 90 per request. Unlisted ids are absent."""
        result: list[GammaMarket] = []
        for batch in batched(condition_ids, MARKETS_PER_REQUEST):
            filters = [("condition_ids", c) for c in batch]
            filters += [("closed", "any"), ("limit", PAGE_LIMIT)]
            cursor: str | None = None
            while True:
                params = filters if cursor is None else [*filters, ("after_cursor", cursor)]
                body = self.client.get_json("/markets/keyset", params)
                markets = body.get("markets") or []
                result.extend(parse_market(raw) for raw in markets)
                # A page that is full names a cursor even when nothing follows it.
                cursor = body.get("next_cursor")
                if not cursor or not markets:
                    break
        return result

    def get_event_tags(self, event_ids: Sequence[int]) -> dict[int, list[Tag]]:
        """Tags per event id, 50 ids per request. Events Gamma does not return are absent."""
        result: dict[int, list[Tag]] = {}
        ids = [str(e) for e in event_ids]
        for batch in batched(ids, EVENTS_PER_REQUEST):
            params = [("id", e) for e in batch]
            params += [("closed", "any"), ("limit", PAGE_LIMIT)]
            body = self.client.get_json("/events/keyset", params)
            for event in body.get("events") or []:
                result[int(event["id"])] = [
                    Tag(id=int(t["id"]), label=t.get("label") or "", slug=t.get("slug") or "")
                    for t in event.get("tags") or []
                ]
        return result
