"""Database fixtures. Tests run against the PostgreSQL database at POLSCAN_TEST_DATABASE_URL."""

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from helpers import require_test_database, truncate_all
from sqlalchemy import text

from polscan.config import Settings
from polscan.db import get_engine

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def engine():
    """Fresh schema `public` in the test database, migrated to head."""
    url = Settings().test_database_url
    require_test_database(url)  # the next statements drop everything in the database
    eng = get_engine(url)
    with eng.begin() as c:
        # Dropping the schema also drops extension pg_trgm; the migration creates it again.
        c.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        c.execute(text("CREATE SCHEMA public"))
    cfg = Config(str(ROOT / "alembic.ini"))
    with eng.begin() as c:
        cfg.attributes["connection"] = c
        command.upgrade(cfg, "head")
    yield eng
    eng.dispose()


@pytest.fixture
def conn(engine):
    """Connection inside a transaction that is rolled back after the test."""
    with engine.connect() as c:
        tx = c.begin()
        try:
            yield c
        finally:
            tx.rollback()


@pytest.fixture
def clean_db(engine):
    """For tests that commit: empties every table (and drops partitions) after the test."""
    yield
    truncate_all(engine)
