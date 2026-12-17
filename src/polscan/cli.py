"""Command line interface."""

from pathlib import Path
from typing import Annotated

import typer

app = typer.Typer(help="Polymarket trade scanner.", no_args_is_help=True)

ingest_app = typer.Typer(help="Trade ingestion.", no_args_is_help=True)
db_app = typer.Typer(help="Database management.", no_args_is_help=True)

app.add_typer(ingest_app, name="ingest")
app.add_typer(db_app, name="db")

ALEMBIC_INI = Path(__file__).resolve().parents[2] / "alembic.ini"


@db_app.command("upgrade")
def db_upgrade() -> None:
    """Apply all database migrations to POLSCAN_DATABASE_URL."""
    from alembic import command
    from alembic.config import Config

    command.upgrade(Config(str(ALEMBIC_INI)), "head")


def _setup_logging() -> None:
    import logging

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    # httpx logs every request at INFO; keep the output to one line per cycle or progress step.
    logging.getLogger("httpx").setLevel(logging.WARNING)


def _raise_keyboard_interrupt(signum, frame) -> None:
    raise KeyboardInterrupt


def _stop_on_sigterm() -> None:
    """Make SIGTERM (`docker compose stop`) end the command the way Ctrl-C does.

    The open page transaction rolls back and the running job is recorded as interrupted.
    """
    import signal

    signal.signal(signal.SIGTERM, _raise_keyboard_interrupt)


def _data_api(settings):
    """HTTP client and trade feed reader for the Data API, built from the settings."""
    from polscan.polymarket.data_api import DataApi
    from polscan.polymarket.http import ApiClient

    client = ApiClient(
        settings.data_api_base,
        min_interval=settings.http_min_interval_seconds,
        max_retries=settings.http_max_retries,
    )
    return client, DataApi(client, page_limit=settings.ingest_page_limit)


@ingest_app.command("run")
def ingest_run() -> None:
    """Live ingest loop: walk the trade feed head every POLSCAN_INGEST_POLL_SECONDS."""
    import logging

    from polscan.config import get_settings
    from polscan.db import get_engine
    from polscan.ingest import runner

    _setup_logging()
    _stop_on_sigterm()
    settings = get_settings()
    client, api = _data_api(settings)
    try:
        runner.run_live_loop(get_engine(), api, settings, retry_counter=lambda: client.retries)
    except KeyboardInterrupt:
        # An orderly stop: the next start continues from the stored watermark.
        logging.getLogger(__name__).info("live ingest stopped")


@ingest_app.command("backfill")
def ingest_backfill(
    days: Annotated[
        int | None,
        typer.Option(min=1, max=62, help="Days of history to load (default 7)."),
    ] = None,
    resume: Annotated[
        bool, typer.Option("--resume", help="Continue the stored, unfinished walk.")
    ] = False,
) -> None:
    """Load trade history: one resumable walk from the feed head into the past."""
    import time

    from polscan.config import get_settings
    from polscan.db import get_engine
    from polscan.ingest import runner
    from polscan.ingest.walker import read_state

    if resume and days is not None:
        raise typer.BadParameter("--resume continues the stored walk and takes no --days")
    _setup_logging()
    _stop_on_sigterm()
    settings = get_settings()
    engine = get_engine()
    with engine.connect() as conn:
        state = read_state(conn, runner.BACKFILL)
    unfinished = state is not None and state.resume_cursor is not None
    if resume and not unfinished:
        typer.echo("Error: no unfinished backfill walk is stored", err=True)
        raise typer.Exit(1)
    if unfinished and not resume:
        typer.echo(
            "An unfinished backfill walk exists (continue it with "
            "`polscan ingest backfill --resume`); starting a new walk."
        )
    _client, api = _data_api(settings)
    try:
        result = runner.run_backfill(
            engine, api, days if days is not None else 7, int(time.time()), resume=resume
        )
    except KeyboardInterrupt:
        typer.echo(
            "backfill interrupted; continue it with `polscan ingest backfill --resume`", err=True
        )
        raise typer.Exit(1) from None
    s = result.stats
    typer.echo(f"backfill done: {result.pages} pages, {s.rows} rows, {s.inserted} inserted")


@app.command("web")
def web() -> None:
    """Serve the web interface on POLSCAN_WEB_HOST:POLSCAN_WEB_PORT (default 127.0.0.1:8000)."""
    import uvicorn

    from polscan.config import get_settings
    from polscan.web.app import create_app

    settings = get_settings()
    uvicorn.run(create_app(), host=settings.web_host, port=settings.web_port)
