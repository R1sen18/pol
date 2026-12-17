"""Keyset paging: opaque cursors and result pages."""

import base64
import binascii
import json
from collections.abc import Sequence
from dataclasses import dataclass

from fastapi import HTTPException

PAGE_SIZE = 50
BIGINT_MIN, BIGINT_MAX = -(2**63), 2**63 - 1


@dataclass
class Page[T]:
    rows: list[T]
    next_cursor: str | None


def encode_cursor(values: Sequence[int | str]) -> str:
    """URL-safe base64 of the JSON list `values`."""
    raw = json.dumps(list(values), separators=(",", ":")).encode("ascii")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _storable(value: object) -> bool:
    """True for an int or str that PostgreSQL accepts as a bigint or text parameter."""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return BIGINT_MIN <= value <= BIGINT_MAX
    if isinstance(value, str):
        # No NUL and no lone surrogate (JSON can spell both as an escape).
        return not any(ch == "\x00" or "\ud800" <= ch <= "\udfff" for ch in value)
    return False


def decode_cursor(token: str | None) -> list | None:
    """The values of a cursor from `encode_cursor`; `None` for `None`; 400 for anything else.

    The result is a non-empty list of ints (bigint range) and strings (no NUL, valid Unicode).
    Callers still check its length and the type of each value before using it in a query.
    """
    if token is None:
        return None
    try:
        raw = base64.urlsafe_b64decode(token.encode("ascii"))
        values = json.loads(raw.decode("ascii"))
    except (ValueError, UnicodeError, binascii.Error, RecursionError) as exc:
        raise HTTPException(status_code=400, detail="invalid cursor") from exc
    if not isinstance(values, list) or not values or not all(_storable(v) for v in values):
        raise HTTPException(status_code=400, detail="invalid cursor")
    return values
