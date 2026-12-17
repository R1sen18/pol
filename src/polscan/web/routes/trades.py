"""Trade explorer page."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field, field_validator, model_validator

from polscan.web.app import templates
from polscan.web.deps import Conn
from polscan.web.paging import decode_cursor
from polscan.web.queries.trades import TradeFilter, list_trades, time_window, unknown_filters

router = APIRouter()

NO_NUL = r"^[^\x00]*$"


class TradeQuery(BaseModel):
    """Query parameters of `GET /trades`; an empty form field means "no filter".

    Times without a zone (as a `datetime-local` form field sends them) are UTC; all times are
    converted to UTC, and one that falls outside the years 1 to 9999 there is refused.
    """

    wallet: str | None = Field(default=None, max_length=100, pattern=NO_NUL)
    market: str | None = Field(default=None, max_length=100, pattern=NO_NUL)
    side: Literal["BUY", "SELL"] | None = None
    min_cash: Decimal | None = Field(
        default=None, ge=0, max_digits=24, decimal_places=6, allow_inf_nan=False
    )
    ts_from: datetime | None = None
    ts_to: datetime | None = None
    cursor: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="before")
    @classmethod
    def _empty_is_missing(cls, data):
        if isinstance(data, dict):
            return {k: v for k, v in data.items() if not (isinstance(v, str) and not v.strip())}
        return data

    @field_validator("ts_from", "ts_to")
    @classmethod
    def _utc(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        try:
            return value.astimezone(UTC)
        except OverflowError as exc:
            raise ValueError("time out of range") from exc


def _form_time(value: datetime | None) -> str:
    """A UTC time as the value of a `datetime-local` field."""
    return "" if value is None else value.strftime("%Y-%m-%dT%H:%M")


@router.get("/trades")
def trade_list(request: Request, conn: Conn, q: Annotated[TradeQuery, Query()]):
    f = TradeFilter(**q.model_dump(exclude={"cursor"}))
    if f.wallet:
        f.wallet = f.wallet.strip()
    if f.market:
        f.market = f.market.strip()
    now = datetime.now(UTC)
    page = list_trades(conn, f, decode_cursor(q.cursor), now=now)
    next_url = None
    if page.next_cursor is not None:
        kept = {
            k: v.isoformat() if isinstance(v, datetime) else str(v)
            for k, v in vars(f).items()
            if v is not None
        }
        next_url = "/trades?" + urlencode({**kept, "cursor": page.next_cursor})
    clamped = not (f.wallet or f.market)
    window = time_window(f, now)
    context = {
        "page": page,
        "trades": page.rows,
        "f": f,
        "next_url": next_url,
        "clamped": clamped,
        "window": window,
        "unknown": unknown_filters(conn, f) if not page.rows else [],
        "form_from": _form_time(f.ts_from),
        "form_to": _form_time(f.ts_to),
    }
    partial = request.headers.get("hx-request") == "true"
    template = "partials/trade_results.html" if partial else "trades.html"
    # One URL, two answers: without `Vary` the browser shows the cached partial as a page when
    # the reader comes back to a URL that HTMX pushed into the history.
    return templates.TemplateResponse(request, template, context, headers={"Vary": "HX-Request"})
