"""Market list: the markets with the highest volume in a period, optionally of one tag."""

from datetime import UTC, datetime
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field, model_validator

from polscan.web.app import templates
from polscan.web.deps import Conn, WindowDays
from polscan.web.queries.stats import (
    DEFAULT_WINDOW,
    MARKET_LIMIT,
    WINDOWS,
    tag_label,
    top_markets,
)

router = APIRouter()


class MarketListQuery(BaseModel):
    """Query parameters of `GET /markets`; an empty form field means "no filter"."""

    days: WindowDays = DEFAULT_WINDOW
    tag: str | None = Field(default=None, max_length=200, pattern=r"^[^\x00]*$")

    @model_validator(mode="before")
    @classmethod
    def _empty_is_missing(cls, data):
        if isinstance(data, dict):
            return {k: v for k, v in data.items() if not (isinstance(v, str) and not v.strip())}
        return data


@router.get("/markets")
def market_list(request: Request, conn: Conn, q: Annotated[MarketListQuery, Query()]):
    tag = q.tag.strip() if q.tag else None
    context = {
        "days": q.days,
        "windows": WINDOWS,
        "tag": tag,
        "tag_label": tag_label(conn, tag) if tag else None,
        "markets": top_markets(conn, q.days, now=datetime.now(UTC), tag=tag),
        "limit": MARKET_LIMIT,
        "period_url": lambda d: (
            "/markets?" + urlencode({"tag": tag, "days": d} if tag else {"days": d})
        ),
    }
    return templates.TemplateResponse(request, "markets.html", context)
