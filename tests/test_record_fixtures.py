import importlib.util
import json
from decimal import Decimal
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "record_fixtures.py"


@pytest.fixture(scope="module")
def record_fixtures():
    spec = importlib.util.spec_from_file_location("record_fixtures", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_ascii_json_escapes_text_and_keeps_number_literals(record_fixtures):
    body = '{"title":"7\u00b0C \u4ece\u96f6 \U0001f600","price":0.8200000001,"size":5.0}'.encode()
    out = record_fixtures.ascii_json(body)
    assert out == (
        b'{"title":"7\\u00b0C \\u4ece\\u96f6 \\ud83d\\ude00","price":0.8200000001,"size":5.0}'
    )
    assert json.loads(out, parse_float=Decimal) == json.loads(body, parse_float=Decimal)


def test_ascii_json_leaves_ascii_bodies_unchanged(record_fixtures):
    body = b'{"data": [{"token_id": "123", "note": "a\\u00b0b"}]}'
    assert record_fixtures.ascii_json(body) == body


def test_blank_profile_fields_blanks_only_profile_values(record_fixtures):
    body = (
        b'{"data": [{"bio": "a \\"b\\"", "profile_image": "https://x/y.png", "price": 0.10,'
        b' "profileImage": "z", "profile_image_optimized": "", "name": "n", "pi": null}]}'
    )
    out = record_fixtures.blank_profile_fields(body)
    assert out == (
        b'{"data": [{"bio": "", "profile_image": "", "price": 0.10,'
        b' "profileImage": "", "profile_image_optimized": "", "name": "n", "pi": null}]}'
    )
