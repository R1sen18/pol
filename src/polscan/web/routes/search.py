"""Search page."""

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response

from polscan.web.app import templates
from polscan.web.deps import Conn
from polscan.web.queries.search import search

router = APIRouter()


@router.get("/search")
def search_page(request: Request, conn: Conn, q: str = "") -> Response:
    results = search(conn, q)
    if results.redirect is not None:
        return RedirectResponse(results.redirect, status_code=303)
    return templates.TemplateResponse(request, "search.html", {"q": q.strip(), "results": results})
