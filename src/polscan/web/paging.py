"""Keyset paging: opaque cursors and result pages."""

import base64
import binascii
import json
from collections.abc import Sequence
from dataclasses import dataclass

from fastapi import HTTPException

PAGE_SIZE = 50


@dataclass
class Page[T]:
    rows: list[T]
    next_cursor: str | None


def encode_cursor(values: Sequence[int | str]) -> str:
    """URL-safe base64 of the JSON list `values`."""
    raw = json.dumps(list(values), separators=(",", ":")).encode("ascii")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def decode_cursor(token: str | None) -> list | None:
    """The values of a cursor from `encode_cursor`; `None` for `None`; 400 for anything else."""
    if token is None:
        return None
    try:
        raw = base64.urlsafe_b64decode(token.encode("ascii"))
        values = json.loads(raw.decode("ascii"))
    except (ValueError, UnicodeError, binascii.Error) as exc:
        raise HTTPException(status_code=400, detail="invalid cursor") from exc
    if (
        not isinstance(values, list)
        or not values
        or not all(isinstance(v, int | str) and not isinstance(v, bool) for v in values)
    ):
        raise HTTPException(status_code=400, detail="invalid cursor")
    return values
