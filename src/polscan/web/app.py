"""FastAPI application: server-rendered pages over PostgreSQL."""

import importlib
import pkgutil
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import Engine
from starlette.exceptions import HTTPException as StarletteHTTPException

from polscan.config import get_settings
from polscan.web import routes
from polscan.web.formatting import FILTERS

HERE = Path(__file__).resolve().parent
# `default-src` covers neither framing, form targets nor `<base>`; those are named one by one.
CSP = (
    "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'"
)
# The interface has no login, so another site must get no handle on it: no framing
# (clickjacking of the review form), no opener reference, no embedding of its pages as a
# resource (which would tell that site whether a wallet or signal page exists). The referrer
# policy keeps wallet addresses out of the Referer header of the links to other sites. It must
# not be `no-referrer`: browsers then send `Origin: null` with the interface's own form posts,
# which the cross-site check below refuses.
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
LOCAL_HOSTS = {"localhost", "127.0.0.1"}

templates = Jinja2Templates(directory=HERE / "templates")
templates.env.filters.update(FILTERS)


def _hostname(netloc: str) -> str | None:
    """The lowercased host of `host[:port]`; `None` if there is none or it cannot be parsed."""
    try:
        return urlsplit(f"//{netloc}").hostname
    except ValueError:
        return None


def _foreign_origin(request: Request) -> bool:
    """True if the request has an `Origin` header that names another host or port than `Host`.

    Browsers send `Origin` with every cross-site request that is not a GET or HEAD; a request
    without the header comes from a command line client and is let through.
    """
    origin = request.headers.get("origin")
    if origin is None:
        return False
    try:
        netloc = urlsplit(origin).netloc
    except ValueError:
        return True
    return netloc.lower() != request.headers.get("host", "").lower()


def _error_page(request: Request, status_code: int, detail: str | None) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "error.html",
        {"status_code": status_code, "detail": detail},
        status_code=status_code,
    )


def create_app(engine: Engine | None = None) -> FastAPI:
    """The web application; `engine` defaults to the configured database."""
    if engine is None:
        from polscan.db import get_engine

        engine = get_engine()

    app = FastAPI(title="polscan", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.engine = engine
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    # The interface has no login. A hostile page can point its own host name at 127.0.0.1 (DNS
    # rebinding) and would then be same-origin with it; such requests carry that name in `Host`.
    served_hosts = LOCAL_HOSTS | {get_settings().web_host.lower()}

    @app.middleware("http")
    async def security(request: Request, call_next):
        if _hostname(request.headers.get("host", "")) not in served_hosts:
            response = PlainTextResponse("Unknown Host header.", status_code=400)
        elif request.method not in SAFE_METHODS and _foreign_origin(request):
            response = PlainTextResponse("Cross-site request refused.", status_code=403)
        else:
            response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        return response

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> HTMLResponse:
        response = _error_page(request, exc.status_code, exc.detail)
        if exc.headers:
            response.headers.update(exc.headers)
        return response

    @app.exception_handler(Exception)
    async def server_error(request: Request, exc: Exception) -> HTMLResponse:
        # Starlette answers unhandled errors outside of `security`, so the headers are set here.
        # The exception is raised again after this response and reaches the server log.
        response = _error_page(request, 500, "Internal server error.")
        response.headers.update(SECURITY_HEADERS)
        return response

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True}

    # Every module in `polscan.web.routes` defines `router`; adding a page adds a file there.
    for info in sorted(pkgutil.iter_modules(routes.__path__), key=lambda m: m.name):
        app.include_router(importlib.import_module(f"{routes.__name__}.{info.name}").router)

    return app
