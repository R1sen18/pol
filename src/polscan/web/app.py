"""FastAPI application: server-rendered pages over PostgreSQL."""

from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import Engine
from starlette.exceptions import HTTPException as StarletteHTTPException

from polscan.web.formatting import FILTERS

HERE = Path(__file__).resolve().parent
CSP = "default-src 'self'; img-src 'self' data:"

templates = Jinja2Templates(directory=HERE / "templates")
templates.env.filters.update(FILTERS)


def _foreign_origin(request: Request) -> bool:
    """True if the request has an `Origin` header that names another host than `Host`."""
    origin = request.headers.get("origin")
    if origin is None:
        return False
    return urlsplit(origin).netloc.lower() != request.headers.get("host", "").lower()


def create_app(engine: Engine | None = None) -> FastAPI:
    """The web application; `engine` defaults to the configured database."""
    if engine is None:
        from polscan.db import get_engine

        engine = get_engine()

    app = FastAPI(title="polscan", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.engine = engine
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

    @app.middleware("http")
    async def security(request: Request, call_next):
        if request.method == "POST" and _foreign_origin(request):
            response = PlainTextResponse("Cross-site request refused.", status_code=403)
        else:
            response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        return response

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> HTMLResponse:
        response = templates.TemplateResponse(
            request,
            "error.html",
            {"status_code": exc.status_code, "detail": exc.detail},
            status_code=exc.status_code,
        )
        if exc.headers:
            response.headers.update(exc.headers)
        return response

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True}

    return app
