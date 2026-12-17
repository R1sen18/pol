"""Command line interface."""

from pathlib import Path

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


@app.command("web")
def web() -> None:
    """Serve the web interface on POLSCAN_WEB_HOST:POLSCAN_WEB_PORT (default 127.0.0.1:8000)."""
    import uvicorn

    from polscan.config import get_settings
    from polscan.web.app import create_app

    settings = get_settings()
    uvicorn.run(create_app(), host=settings.web_host, port=settings.web_port)
