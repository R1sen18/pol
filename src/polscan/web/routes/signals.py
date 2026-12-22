"""Signal pages: the filtered list, one signal, and its review."""

from dataclasses import asdict
from datetime import date
from typing import Annotated, Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Form, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field, model_validator

from polscan.web.app import templates
from polscan.web.deps import Conn
from polscan.web.paging import BIGINT_MAX, decode_cursor
from polscan.web.queries.signals import (
    DETECTOR_LABELS,
    NOTE_MAX,
    OUTCOMES,
    SEVERITIES,
    STATUSES,
    SignalFilter,
    feature_rows,
    get_signal,
    list_signals,
    set_review,
    signal_trades,
)

router = APIRouter()


class SignalQuery(BaseModel):
    """Query parameters of `GET /signals`; an empty form field means "no filter"."""

    detector: Literal["insider", "skill", "wash_self", "wash_pair"] | None = None
    severity: Literal["low", "medium", "high"] | None = None
    status: Literal["open", "new", "watching", "dismissed", "escalated"] | None = None
    outcome: Literal["open", "won", "lost", "split"] | None = None
    tag: str | None = Field(default=None, max_length=200, pattern=r"^[^\x00]*$")
    date_from: date | None = None
    date_to: date | None = None
    min_score: int = Field(default=0, ge=0, le=100)
    sort: Literal["score", "time"] = "score"
    dir: Literal["desc", "asc"] = "desc"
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
    kept = {k: v for k, v in asdict(f).items() if v is not None}
    next_url = None
    if page.next_cursor is not None:
        next_url = "/signals?" + urlencode({**kept, "cursor": page.next_cursor})

    def sort_url(column: str) -> str:
        """The list sorted by `column`: highest or newest first, or reversed when it is so."""
        reverse = f.sort == column and f.dir == "desc"
        return "/signals?" + urlencode(
            {**kept, "sort": column, "dir": "asc" if reverse else "desc"}
        )

    context = {
        "page": page,
        "f": f,
        "next_url": next_url,
        "sort_urls": {"score": sort_url("score"), "time": sort_url("time")},
        "aria_sort": "ascending" if f.dir == "asc" else "descending",
        "detector_labels": DETECTOR_LABELS,
        "severities": SEVERITIES,
        "statuses": STATUSES,
        "outcomes": OUTCOMES,
    }
    partial = request.headers.get("hx-request") == "true"
    template = "partials/signal_table.html" if partial else "signals.html"
    # One URL, two answers: without `Vary` the browser shows the cached partial as a page when
    # the reader comes back to a URL that HTMX pushed into the history.
    return templates.TemplateResponse(request, template, context, headers={"Vary": "HX-Request"})


Status = Literal["new", "watching", "dismissed", "escalated"]


def _signal_id(raw: str) -> int:
    """The id in a signal URL; 404 for anything that cannot be a signal id."""
    # The length comes first: `int` refuses text of several thousand digits with an error.
    if len(raw) > 19 or not raw.isascii() or not raw.isdigit() or not 0 < int(raw) <= BIGINT_MAX:
        raise HTTPException(status_code=404)
    return int(raw)


def _found(conn, signal_id: int):
    s = get_signal(conn, signal_id)
    if s is None:
        # Also when the detector deleted an unreviewed signal a moment ago.
        raise HTTPException(status_code=404)
    return s


def _review_context(s, saved: bool = False) -> dict:
    return {"s": s, "statuses": STATUSES, "note_max": NOTE_MAX, "saved": saved}


@router.get("/signals/{signal_id}")
def signal_detail(request: Request, conn: Conn, signal_id: str):
    s = _found(conn, _signal_id(signal_id))
    context = {
        **_review_context(s),
        "features": feature_rows(s.features),
        "trades": signal_trades(conn, s),
    }
    return templates.TemplateResponse(request, "signal_detail.html", context)


@router.post("/signals/{signal_id}/review")
def signal_review(
    request: Request,
    conn: Conn,
    signal_id: str,
    status: Annotated[Status, Form()],
    note: Annotated[str, Form()] = "",
):
    sid = _signal_id(signal_id)
    if not set_review(conn, sid, status, note):
        raise HTTPException(status_code=404)
    if request.headers.get("hx-request") == "true":
        context = _review_context(_found(conn, sid), saved=True)
        return templates.TemplateResponse(request, "partials/review_form.html", context)
    return RedirectResponse(f"/signals/{sid}", status_code=303)
