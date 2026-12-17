"""The fixtures drop and truncate: they must never touch a database that is not a test database."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from helpers import require_test_database, truncate_all

from polscan.db import get_engine

ROOT = Path(__file__).resolve().parents[1]
# Nothing listens on port 1: without the guard these tests fail to connect and destroy nothing.
NOT_A_TEST_DATABASE = "postgresql+psycopg://polscan:polscan@127.0.0.1:1/polscan"


def test_guard_accepts_only_names_starting_with_polscan_test():
    require_test_database("postgresql+psycopg://u:p@localhost:5432/polscan_test")
    require_test_database("postgresql+psycopg://u:p@localhost:5432/polscan_test_p1t2")
    for name in ("polscan", "postgres", "my_polscan_test", ""):
        with pytest.raises(RuntimeError, match="polscan_test"):
            require_test_database(f"postgresql+psycopg://u:p@localhost:5432/{name}")


def test_truncate_all_refuses_a_non_test_database():
    with pytest.raises(RuntimeError, match="polscan_test"):
        truncate_all(get_engine(NOT_A_TEST_DATABASE))


def test_engine_fixture_refuses_a_non_test_database():
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "tests/test_schema.py::test_migration_creates_all_tables",
        ],
        cwd=ROOT,
        env={**os.environ, "POLSCAN_TEST_DATABASE_URL": NOT_A_TEST_DATABASE},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode != 0
    assert "refusing to use database 'polscan' for tests" in result.stdout
