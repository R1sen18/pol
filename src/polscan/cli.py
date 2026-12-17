"""Command line interface."""

import typer

app = typer.Typer(help="Polymarket trade scanner.", no_args_is_help=True)

ingest_app = typer.Typer(help="Trade ingestion.", no_args_is_help=True)
db_app = typer.Typer(help="Database management.", no_args_is_help=True)

app.add_typer(ingest_app, name="ingest")
app.add_typer(db_app, name="db")
