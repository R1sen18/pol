from typer.testing import CliRunner

from polscan.cli import app


def test_help_lists_groups():
    result = CliRunner().invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "ingest" in result.output and "db" in result.output
