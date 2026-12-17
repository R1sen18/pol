"""Signal pages: the filtered list."""

from dataclasses import asdict
from datetime import date
from typing import Annotated, Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field, model_validator

from polscan.web.app import templates
from polscan.web.deps import Conn
from polscan.web.paging import decode_cursor
from polscan.web.queries.signals import (
    DETECTOR_LABELS,
    OUTCOMES,
    SEVERITIES,
    STATUSES,
    SignalFilter,
    list_signals,
)

router = APIRouter()


class SignalQuery(BaseModel):
    """Query parameters of `GET /signals`; an empty form field means "no filter"."""

    detector: Literal["insider", "skill", "wash_self", "wash_pair"] | None = None
    severity: Literal["low", "medium", "high"] | None = None
    status: Literal["new", "watching", "dismissed", "escalated"] | None = None
    outcome: Literal["open", "won", "lost", "split"] | None = None
    tag: str | None = Field(default=None, max_length=200, pattern=r"^[^\x00]*$")
    date_from: date | None = None
    date_to: date | None = None
    min_score: int = Field(default=0, ge=0, le=100)
    sort: Literal["score", "time"] = "score"
    cursor: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="before")
    @classmethod
    def _empty_is_missing(cls, data):
        if isinstance(data, dict):
            return {k: v for k, v in data.items() if v != ""}
        return data


@router.get("/signals")
def signal_list(request: Request, conn: Conn, q: Annotated[SignalQuery, Query()]):
    params = q.model_dump(exclude={"cursor"})
    f = SignalFilter(**params)
    page = list_signals(conn, f, decode_cursor(q.cursor))
    next_url = None
    if page.next_cursor is not None:
        kept = {k: v for k, v in asdict(f).items() if v is not None}
        next_url = "/signals?" + urlencode({**kept, "cursor": page.next_cursor})
    context = {
        "page": page,
        "f": f,
        "next_url": next_url,
        "detector_labels": DETECTOR_LABELS,
        "severities": SEVERITIES,
        "statuses": STATUSES,
        "outcomes": OUTCOMES,
    }
    if request.headers.get("hx-request") == "true":
        return templates.TemplateResponse(request, "partials/signal_table.html", context)
    return templates.TemplateResponse(request, "signals.html", context)
