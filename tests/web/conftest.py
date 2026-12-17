"""Web test fixtures."""

import pytest
from fastapi.testclient import TestClient

from polscan.web.app import create_app
from polscan.web.deps import get_conn


@pytest.fixture
def client(engine, conn):
    """Test client whose requests use the rolled-back `conn`: seeded rows are visible, nothing
    persists."""
    app = create_app(engine)

    def _conn():
        yield conn

    app.dependency_overrides[get_conn] = _conn
    with TestClient(app) as c:
        yield c
