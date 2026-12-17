from typer.testing import CliRunner

from polscan.cli import app
from polscan.config import Settings, get_settings


def test_help_lists_groups():
    result = CliRunner().invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "ingest" in result.output and "db" in result.output


def test_db_upgrade_finds_the_migrations_from_any_directory(engine, monkeypatch, tmp_path):
    # `engine` has migrated the test database, so the upgrade has nothing left to do there.
    monkeypatch.setenv("POLSCAN_DATABASE_URL", Settings().test_database_url)
    monkeypatch.chdir(tmp_path)
    get_settings.cache_clear()
    try:
        assert get_settings().database_url.rsplit("/", 1)[1].startswith("polscan_test")
        result = CliRunner().invoke(app, ["db", "upgrade"])
    finally:
        get_settings.cache_clear()
    assert result.exit_code == 0, result.output
