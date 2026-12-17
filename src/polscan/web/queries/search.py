"""Search for wallets and markets by address, condition id, name, title or slug."""

import re
from dataclasses import dataclass, field

from sqlalchemy import Connection, text

# Longer input is cut before it reaches the database.
MAX_QUERY_LENGTH = 100
MIN_TEXT_LENGTH = 3
SHORT_MESSAGE = "Enter at least 3 characters."

FULL_ADDRESS = re.compile(r"^0x[0-9a-fA-F]{40}$")
CONDITION_ID = re.compile(r"^0x[0-9a-fA-F]{62,64}$")
ADDRESS_PREFIX = re.compile(r"^0x[0-9a-fA-F]{4,39}$")


@dataclass
class WalletHit:
    address: str
    name: str | None
    pseudonym: str | None


@dataclass
class MarketHit:
    condition_id: str
    title: str | None
    slug: str | None


@dataclass
class SearchResults:
    wallets: list[WalletHit] = field(default_factory=list)
    markets: list[MarketHit] = field(default_factory=list)
    redirect: str | None = None
    message: str | None = None


def escape_like(value: str) -> str:
    """`value` with backslash, `%` and `_` escaped for `LIKE ... ESCAPE '\\'`."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _wallet_redirect(conn: Connection, address: str) -> str | None:
    found = conn.execute(
        text("SELECT address FROM wallets WHERE address = :a"), {"a": address.lower()}
    ).scalar_one_or_none()
    return None if found is None else f"/wallets/{found}"


def _market_redirect(conn: Connection, condition_id: str) -> str | None:
    found = conn.execute(
        text("SELECT condition_id FROM markets WHERE condition_id = :c"),
        {"c": condition_id.lower()},
    ).scalar_one_or_none()
    return None if found is None else f"/markets/{found}"


def _wallets_by_prefix(conn: Connection, prefix: str, limit: int) -> list[WalletHit]:
    # Served by the text_pattern_ops index on wallets.address; the prefix is hex only.
    rows = conn.execute(
        text(
            "SELECT address, name, pseudonym FROM wallets"
            " WHERE address LIKE :p ESCAPE '\\' ORDER BY address LIMIT :n"
        ),
        {"p": escape_like(prefix.lower()) + "%", "n": limit},
    )
    return [WalletHit(*r) for r in rows]


def _wallets_by_text(conn: Connection, pattern: str, limit: int) -> list[WalletHit]:
    # Served by the trigram indexes on wallets.name and wallets.pseudonym.
    rows = conn.execute(
        text(
            "SELECT address, name, pseudonym FROM wallets"
            " WHERE name ILIKE :p ESCAPE '\\' OR pseudonym ILIKE :p ESCAPE '\\'"
            " ORDER BY coalesce(name, pseudonym), address LIMIT :n"
        ),
        {"p": pattern, "n": limit},
    )
    return [WalletHit(*r) for r in rows]


def _markets_by_text(conn: Connection, pattern: str, limit: int) -> list[MarketHit]:
    # Served by the trigram indexes on markets.title and markets.slug.
    rows = conn.execute(
        text(
            "SELECT condition_id, title, slug FROM markets"
            " WHERE title ILIKE :p ESCAPE '\\' OR slug ILIKE :p ESCAPE '\\'"
            " ORDER BY coalesce(title, slug), condition_id LIMIT :n"
        ),
        {"p": pattern, "n": limit},
    )
    return [MarketHit(*r) for r in rows]


def search(conn: Connection, q: str, limit: int = 20) -> SearchResults:
    """Results for the search text `q`; see plan 3, Task 7 for the rules."""
    q = q.strip()[:MAX_QUERY_LENGTH]
    if FULL_ADDRESS.match(q):
        return SearchResults(redirect=_wallet_redirect(conn, q))
    if CONDITION_ID.match(q):
        return SearchResults(redirect=_market_redirect(conn, q))
    if ADDRESS_PREFIX.match(q):
        return SearchResults(wallets=_wallets_by_prefix(conn, q, limit))
    if len(q) < MIN_TEXT_LENGTH:
        return SearchResults(message=SHORT_MESSAGE)
    pattern = "%" + escape_like(q) + "%"
    return SearchResults(
        wallets=_wallets_by_text(conn, pattern, limit),
        markets=_markets_by_text(conn, pattern, limit),
    )
