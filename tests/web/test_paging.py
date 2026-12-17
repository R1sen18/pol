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


def test_page():
    page = Page(rows=[1, 2], next_cursor=None)
    assert page.rows == [1, 2] and page.next_cursor is None
