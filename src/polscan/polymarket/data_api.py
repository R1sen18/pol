"""Reader for the Polymarket Data API v2."""

import re
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from polscan.polymarket.http import ApiClient, ApiError, CursorRejected
from polscan.polymarket.types import (
    Deposit,
    ResolutionInfo,
    TokenInfo,
    TradePage,
    TradeRow,
    UserStats,
)

TOKENS_PER_REQUEST = 50
RESOLUTIONS_PER_REQUEST = 20
# /v2/resolutions answers 400 for a whole batch that holds another form (0x + 62 hex).
RESOLVABLE_CONDITION_ID = re.compile(r"^0x[0-9a-f]{64}$")


def _decimal(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int | str):
        return Decimal(value)
    raise TypeError(f"expected a JSON number, got {value!r}")


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def _optional_decimal(value: Any) -> Decimal | None:
    """A JSON number or numeric string (the live API sends both), or None."""
    if value is None or value == "":
        return None
    return Decimal(str(value))


def _optional_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    return int(value)


def parse_datetime(value: Any) -> datetime | None:
    """Parse RFC 3339 (`...Z`) and Gamma's `2026-12-17 11:09:37.221319+00` as aware UTC."""
    if value is None or value == "":
        return None
    parsed = datetime.fromisoformat(str(value))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _epoch(value: Any) -> datetime | None:
    if value is None:
        return None
    return datetime.fromtimestamp(int(value), UTC)


def batched(items: Sequence[str], size: int) -> Iterator[list[str]]:
    for start in range(0, len(items), size):
        yield list(items[start : start + size])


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

    def get_tokens(self, token_ids: Sequence[str]) -> list[TokenInfo]:
        """Token metadata, 50 ids per request. Ids the API does not know are absent."""
        result: list[TokenInfo] = []
        for batch in batched(token_ids, TOKENS_PER_REQUEST):
            body = self.client.get_json("/tokens", [("token_id", ",".join(batch))])
            for raw in body.get("data") or []:
                result.append(
                    TokenInfo(
                        token_id=str(raw["token_id"]),
                        condition_id=raw["condition_id"].lower(),
                        outcome=raw.get("outcome") or None,
                        outcome_index=int(raw["outcome_index"]),
                        resolved=bool(raw.get("resolved")),
                        final_price=_optional_decimal(raw.get("final_price")),
                        event_id=_optional_int(raw.get("event_id")),
                    )
                )
        return result

    def get_resolutions(self, condition_ids: Sequence[str]) -> list[ResolutionInfo]:
        """Resolution state, 20 ids per request; ids the route rejects are left out."""
        ids = [c for c in condition_ids if RESOLVABLE_CONDITION_ID.match(c)]
        result: list[ResolutionInfo] = []
        for batch in batched(ids, RESOLUTIONS_PER_REQUEST):
            body = self.client.get_json("/resolutions", [("condition", ",".join(batch))])
            for raw in body.get("data") or []:
                result.append(
                    ResolutionInfo(
                        condition_id=raw["condition_id"].lower(),
                        status=raw["status"],
                        resolved_at=parse_datetime(raw.get("resolved_at")),
                    )
                )
        return result

    def get_user_stats(self, address: str) -> UserStats | None:
        """Wallet statistics, or None when the API does not know the wallet."""
        data = self.client.get_json("/user-stats", [("user", address)]).get("data")
        if data is None:
            return None
        pnl = data.get("all_time_pnl") or {}
        return UserStats(
            join_date=_epoch(data.get("join_date")),
            distinct_markets=int(data.get("trades") or 0),
            realized_pnl=_optional_decimal(pnl.get("realized_pnl")),
            volume_usdc=_optional_decimal(pnl.get("volume_usdc")),
            raw=data,
        )

    def get_deposits(self, address: str, *, max_pages: int = 5) -> list[Deposit]:
        """The wallet's deposits over its full history, following at most `max_pages` pages."""
        filters = [
            ("user", address),
            ("type", "DEPOSIT"),
            ("exclude_deposits_withdrawals", "false"),
            ("start", "1"),
        ]
        result: list[Deposit] = []
        cursor: str | None = None
        for _ in range(max_pages):
            extra = [("limit", "1000")] if cursor is None else [("cursor", cursor)]
            body = self.client.get_json("/activity", [*filters, *extra])
            for raw in body.get("data") or []:
                if raw.get("type") != "DEPOSIT":
                    continue
                result.append(
                    Deposit(
                        transaction_hash=raw["transaction_hash"].lower(),
                        ts=datetime.fromtimestamp(int(raw["timestamp"]), UTC),
                        usdc=_decimal(raw["usdc_size"]),
                    )
                )
            cursor = (body.get("pagination") or {}).get("next_cursor")
            if not cursor:
                break
        return result
