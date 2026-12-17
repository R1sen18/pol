"""Enrichment: market metadata, resolutions and wallet statistics (spec section 7.2).

The three enrich functions share one shape. They read what is due, send every request,
and only then write, so that no row lock waits for the network: the ingest loop upserts
the same `wallets`, `markets` and `tokens` rows, and a lock taken here is held until the
caller commits. They take their row locks in the order of `polscan.ingest.store`
(wallets, then markets, then tokens; inside a table in key order), so the two cannot
deadlock. A batch or wallet that fails is logged and counted, never raised: the caller
commits what was written, the "tried" marks included, and then decides what a failure
count above zero means.
"""

from collections.abc import Sequence
from typing import NamedTuple

from sqlalchemy import Connection, bindparam, text


class EnrichResult(NamedTuple):
    """Outcome of one call of an enrich function.

    `done` is what the function counts (see its docstring); `failed` is the number of
    batches (markets, resolutions) or wallets whose requests or writes failed.
    """

    done: int
    failed: int


_LOCK_MARKETS = text(
    "SELECT id FROM markets WHERE id IN :ids ORDER BY condition_id FOR NO KEY UPDATE"
).bindparams(bindparam("ids", expanding=True))

_LOCK_WALLETS = text(
    "SELECT id FROM wallets WHERE id IN :ids ORDER BY address FOR NO KEY UPDATE"
).bindparams(bindparam("ids", expanding=True))


def lock_markets(conn: Connection, market_ids: Sequence[int]) -> None:
    """Lock the rows in the order in which `store_batch` upserts markets."""
    if market_ids:
        conn.execute(_LOCK_MARKETS, {"ids": list(market_ids)})


def lock_wallets(conn: Connection, wallet_ids: Sequence[int]) -> None:
    """Lock the rows in the order in which `store_batch` upserts wallets."""
    if wallet_ids:
        conn.execute(_LOCK_WALLETS, {"ids": list(wallet_ids)})
