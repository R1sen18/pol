"""Contract tests for the enrichment readers against the real APIs (pytest -m live)."""

import pytest

from polscan.config import Settings
from polscan.polymarket.data_api import DataApi
from polscan.polymarket.gamma_api import GammaApi
from polscan.polymarket.http import ApiClient
from polscan.polymarket.types import TokenInfo

pytestmark = pytest.mark.live


@pytest.fixture(scope="module")
def settings() -> Settings:
    return Settings(_env_file=None)


@pytest.fixture(scope="module")
def data_api(settings) -> DataApi:
    return DataApi(ApiClient(settings.data_api_base, min_interval=0.5), page_limit=200)


@pytest.fixture(scope="module")
def gamma(settings) -> GammaApi:
    return GammaApi(ApiClient(settings.gamma_api_base, min_interval=0.5))


@pytest.fixture(scope="module")
def tokens(data_api) -> list[TokenInfo]:
    rows = data_api.fetch_trades_page().rows
    token_ids = list(dict.fromkeys(r.token_id for r in rows if len(r.condition_id) == 66))
    out = data_api.get_tokens(token_ids[:100])
    assert out, "no token of the live feed was returned by /v2/tokens"
    return out


def test_tokens_returns_66_char_condition_ids(tokens):
    assert all(len(t.condition_id) == 66 and t.condition_id.startswith("0x") for t in tokens)


def test_events_keyset_accepts_several_ids(tokens, gamma):
    event_ids = list(dict.fromkeys(t.event_id for t in tokens if t.event_id is not None))[:2]
    assert len(event_ids) == 2, "the live feed sample held fewer than two events"
    tags = gamma.get_event_tags(event_ids)
    assert set(tags) == set(event_ids)


def test_unknown_wallet_has_no_user_stats(data_api):
    assert data_api.get_user_stats("0x" + "0" * 39 + "1") is None
