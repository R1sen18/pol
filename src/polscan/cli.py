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
