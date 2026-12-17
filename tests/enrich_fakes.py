"""In-memory stand-ins for `GammaApi` and `DataApi`, and builders for their result types."""

from collections.abc import Sequence
from dataclasses import replace
from decimal import Decimal

from polscan.polymarket.types import (
    Deposit,
    GammaMarket,
    ResolutionInfo,
    Tag,
    TokenInfo,
    UserStats,
)


def gm(condition_id: str, **overrides) -> GammaMarket:
    """A Gamma market with defaults for every field but the condition id."""
    market = GammaMarket(
        condition_id=condition_id,
        gamma_market_id=int(condition_id[-6:], 16),
        title=f"Market {condition_id[-6:]}",
        slug=f"market-{condition_id[-6:]}",
        start_date=None,
        end_date=None,
        closed=False,
        closed_time=None,
        neg_risk=False,
        volume_usd=Decimal("1000"),
        liquidity_usd=Decimal("100"),
        resolution_status=None,
        event_id=None,
        event_slug=None,
    )
    return replace(market, **overrides)


def ti(token_id: str, condition_id: str, **overrides) -> TokenInfo:
    """A token of `/v2/tokens`, unresolved unless overridden."""
    token = TokenInfo(
        token_id=token_id,
        condition_id=condition_id,
        outcome="Yes",
        outcome_index=0,
        resolved=False,
        final_price=None,
        event_id=None,
    )
    return replace(token, **overrides)


class FakeGamma:
    def __init__(self, markets: list[GammaMarket], tags: dict[int, list[Tag]]) -> None:
        self.markets = markets
        self.tags = tags
        self.market_calls: list[list[str]] = []
        self.tag_calls: list[list[int]] = []

    def get_markets(self, condition_ids: Sequence[str]) -> list[GammaMarket]:
        self.market_calls.append(list(condition_ids))
        wanted = set(condition_ids)
        return [m for m in self.markets if m.condition_id in wanted]

    def get_event_tags(self, event_ids: Sequence[int]) -> dict[int, list[Tag]]:
        self.tag_calls.append(list(event_ids))
        return {e: self.tags[e] for e in event_ids if e in self.tags}


class FakeDataApi:
    """`stats` and `deposits` are keyed by address; an exception as value is raised."""

    def __init__(
        self,
        tokens: list[TokenInfo] | None = None,
        resolutions: list[ResolutionInfo] | None = None,
        stats: dict[str, UserStats | Exception | None] | None = None,
        deposits: dict[str, list[Deposit] | Exception] | None = None,
    ) -> None:
        self.tokens = tokens or []
        self.resolutions = resolutions or []
        self.stats = stats or {}
        self.deposits = deposits or {}
        self.token_calls: list[list[str]] = []
        self.resolution_calls: list[list[str]] = []
        self.stats_calls: list[str] = []
        self.deposit_calls: list[str] = []

    def get_tokens(self, token_ids: Sequence[str]) -> list[TokenInfo]:
        self.token_calls.append(list(token_ids))
        wanted = set(token_ids)
        return [t for t in self.tokens if t.token_id in wanted]

    def get_resolutions(self, condition_ids: Sequence[str]) -> list[ResolutionInfo]:
        self.resolution_calls.append(list(condition_ids))
        wanted = set(condition_ids)
        return [r for r in self.resolutions if r.condition_id in wanted]

    def get_user_stats(self, address: str) -> UserStats | None:
        self.stats_calls.append(address)
        value = self.stats.get(address)
        if isinstance(value, Exception):
            raise value
        return value

    def get_deposits(self, address: str, *, max_pages: int = 5) -> list[Deposit]:
        self.deposit_calls.append(address)
        value = self.deposits.get(address, [])
        if isinstance(value, Exception):
            raise value
        return list(value)
