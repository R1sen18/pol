"""Reader for the Polymarket Data API v2."""

from decimal import Decimal
from typing import Any

from polscan.polymarket.http import ApiClient, ApiError, CursorRejected
from polscan.polymarket.types import TradePage, TradeRow


def _decimal(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int | str):
        return Decimal(value)
    raise TypeError(f"expected a JSON number, got {value!r}")


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def parse_trade_row(raw: dict[str, Any]) -> TradeRow:
    return TradeRow(
        proxy_wallet=raw["proxy_wallet"].lower(),
        side=raw["side"],
        token_id=str(raw["token_id"]),
        condition_id=raw["condition_id"].lower(),
        size=_decimal(raw["size"]),
        price=_decimal(raw["price"]),
        timestamp=int(raw["timestamp"]),
        transaction_hash=raw["transaction_hash"].lower(),
        title=_text(raw.get("title")),
        slug=_text(raw.get("slug")),
        event_slug=_text(raw.get("event_slug")),
        outcome=_text(raw.get("outcome")),
        outcome_index=int(raw["outcome_index"]),
        name=_text(raw.get("name")),
        pseudonym=_text(raw.get("pseudonym")),
    )


class DataApi:
    def __init__(self, client: ApiClient, *, page_limit: int = 1000) -> None:
        self.client = client
        self.page_limit = page_limit

    def fetch_trades_page(self, cursor: str | None = None) -> TradePage:
        """One page of the bare trade feed with maker and taker rows, newest first."""
        params = [("taker_only", "false")]
        if cursor is None:
            params.append(("limit", str(self.page_limit)))
        else:
            params.append(("cursor", cursor))
        try:
            body = self.client.get_json("/trades", params)
        except ApiError as exc:
            if cursor is not None and exc.status == 400:
                raise CursorRejected(exc.status, exc.code, exc.message) from exc
            raise
        pagination = body.get("pagination") or {}
        return TradePage(
            rows=[parse_trade_row(raw) for raw in body.get("data") or []],
            next_cursor=pagination.get("next_cursor"),
            request_cursor=cursor,
        )
