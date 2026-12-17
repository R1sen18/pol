"""FastAPI dependencies."""

from collections.abc import Iterator

from fastapi import Request
from sqlalchemy import Connection


def get_conn(request: Request) -> Iterator[Connection]:
    """Connection inside a transaction that commits on success and rolls back on error."""
    with request.app.state.engine.begin() as conn:
        yield conn
