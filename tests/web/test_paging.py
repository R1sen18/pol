import base64

import pytest
from fastapi import HTTPException

from polscan.web.paging import Page, decode_cursor, encode_cursor


def test_cursor_round_trip():
    values = [95, "2026-12-17T10:00:00+00:00", 7]
    assert decode_cursor(encode_cursor(values)) == values


def test_cursor_is_url_safe():
    token = encode_cursor(["???>>>", 2**40])
    assert all(ch.isalnum() or ch in "-_=" for ch in token)


def test_none_and_garbage():
    assert decode_cursor(None) is None
    with pytest.raises(HTTPException) as e:
        decode_cursor("%%%not-base64")
    assert e.value.status_code == 400


@pytest.mark.parametrize("token", ["", "e30=", "bnVsbA==", "WzEsIDIu", "MTIz", "W3t9XQ=="])
def test_valid_base64_that_is_not_a_cursor_is_rejected(token):
    # "", {}, null, truncated JSON, 123, [{}]
    with pytest.raises(HTTPException) as e:
        decode_cursor(token)
    assert e.value.status_code == 400


def _token(json_text: str) -> str:
    return base64.urlsafe_b64encode(json_text.encode("ascii")).decode("ascii")


@pytest.mark.parametrize(
    "json_text",
    [
        "[" * 100_000,  # RecursionError in the JSON decoder
        "[" + "9" * 5000 + "]",  # more digits than int() accepts
        "[9223372036854775808]",  # does not fit a PostgreSQL bigint
        "[-9223372036854775809]",
        "[1.5]",
        "[NaN]",
        "[1e400]",
        "[true]",
        "[null]",
        "[[1]]",
        '["a\\u0000b"]',  # PostgreSQL text cannot hold NUL
        '["\\ud800"]',  # lone surrogate: cannot be encoded as UTF-8
    ],
)
def test_hostile_cursor_is_rejected_with_400(json_text):
    with pytest.raises(HTTPException) as e:
        decode_cursor(_token(json_text))
    assert e.value.status_code == 400


def test_cursor_keeps_any_text_and_the_bigint_range():
    values = ["Will Z\u00fcrich win? 100%_\\", 2**63 - 1, -(2**63)]
    assert decode_cursor(encode_cursor(values)) == values


def test_page():
    page = Page(rows=[1, 2], next_cursor=None)
    assert page.rows == [1, 2] and page.next_cursor is None
