"""FastAPI dependencies."""

from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, Request
from pydantic import AfterValidator
from sqlalchemy import Connection

from polscan.web.queries.stats import WINDOWS


def get_conn(request: Request) -> Iterator[Connection]:
    """Connection inside a transaction that commits on success and rolls back on error."""
    with request.app.state.engine.begin() as conn:
        yield conn


# What route functions declare (`conn: Conn`). Scope "function" ends the transaction when the
# route function returns, before the response is sent: with the default scope the commit runs
# after the response, and the GET that follows a 303 can still read the old row.
Conn = Annotated[Connection, Depends(get_conn, scope="function")]


def _offered_window(days: int) -> int:
    if days not in WINDOWS:
        raise ValueError(f"days must be one of {', '.join(map(str, WINDOWS))}")
    return days


# The `days` query parameter of the statistics pages.
WindowDays = Annotated[int, AfterValidator(_offered_window)]
