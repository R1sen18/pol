"""In-memory stand-ins for `GammaApi` and `DataApi`, and builders for their result types."""

from collections.abc import Callable, Sequence
from dataclasses import replace
from decimal import Decimal

from sqlalchemy import Engine, text
from sqlalchemy.exc import OperationalError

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


class LockProbe:
    """Stands for a request in flight: set as `on_request` of a fake.

    Every call tries, from a second connection, to lock all rows of the tables the
    ingest loop upserts, without waiting; `blocked` collects the tables where a row was
    locked by somebody else at that moment.
    """

    TABLES = ("wallets", "markets", "tokens")

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.calls = 0
        self.blocked: list[str] = []

    def __call__(self) -> None:
        self.calls += 1
        with self.engine.connect() as other:
            for table in self.TABLES:
                try:
                    with other.begin():
                        other.execute(text(f"SELECT 1 FROM {table} FOR UPDATE NOWAIT"))
                except OperationalError:
                    self.blocked.append(table)


class FakeGamma:
    def __init__(self, markets: list[GammaMarket], tags: dict[int, list[Tag]]) -> None:
        self.markets = markets
        self.tags = tags
        self.market_calls: list[list[str]] = []
        self.tag_calls: list[list[int]] = []
        self.on_request: Callable[[], None] | None = None

    def _request(self) -> None:
        if self.on_request is not None:
            self.on_request()

    def get_markets(self, condition_ids: Sequence[str]) -> list[GammaMarket]:
        self._request()
        self.market_calls.append(list(condition_ids))
        wanted = set(condition_ids)
        return [m for m in self.markets if m.condition_id in wanted]

    def get_event_tags(self, event_ids: Sequence[int]) -> dict[int, list[Tag]]:
        self._request()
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
        self.on_request: Callable[[], None] | None = None

    def _request(self) -> None:
        if self.on_request is not None:
            self.on_request()

    def get_tokens(self, token_ids: Sequence[str]) -> list[TokenInfo]:
        self._request()
        self.token_calls.append(list(token_ids))
        wanted = set(token_ids)
        return [t for t in self.tokens if t.token_id in wanted]

    def get_resolutions(self, condition_ids: Sequence[str]) -> list[ResolutionInfo]:
        self._request()
        self.resolution_calls.append(list(condition_ids))
        wanted = set(condition_ids)
        return [r for r in self.resolutions if r.condition_id in wanted]

    def get_user_stats(self, address: str) -> UserStats | None:
        self._request()
        self.stats_calls.append(address)
        value = self.stats.get(address)
        if isinstance(value, Exception):
            raise value
        return value

    def get_deposits(self, address: str, *, max_pages: int = 5) -> list[Deposit]:
        self._request()
        self.deposit_calls.append(address)
        value = self.deposits.get(address, [])
        if isinstance(value, Exception):
            raise value
        return list(value)
