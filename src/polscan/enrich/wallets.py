"""Wallet statistics and deposits from `/v2/user-stats` and `/v2/activity` (spec section 7.2).

Detectors ask for statistics with `request_wallet_stats`; `enrich_wallets` serves the
oldest pending request first.
"""

import json
import logging
from collections.abc import Sequence
from datetime import datetime, timedelta

from sqlalchemy import BigInteger, Connection, bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, insert

from polscan.enrich import EnrichResult, lock_wallets
from polscan.polymarket.data_api import DataApi
from polscan.polymarket.types import Deposit, UserStats
from polscan.schema import wallet_deposits

# Detectors request statistics for a wallet that has none or older ones than this.
STATS_MAX_AGE = timedelta(hours=24)

logger = logging.getLogger(__name__)

# Pending: requested and not answered since. A pending request keeps its time, so that a
# wallet asked for again and again keeps its place in the queue. The rows are locked in
# address order, the order in which `store_batch` upserts wallets. The ids are one array
# parameter: a detector pass can ask for more wallets than a statement takes parameters
# (65535), and several statements would not lock in one address order.
_REQUEST = text(
    """
    UPDATE wallets SET stats_requested_at = :now
    WHERE id IN (
        SELECT id FROM wallets
        WHERE id = ANY(:ids)
          AND NOT (stats_requested_at IS NOT NULL
                   AND (stats_fetched_at IS NULL OR stats_requested_at > stats_fetched_at))
        ORDER BY address
        FOR NO KEY UPDATE)
    """
).bindparams(bindparam("ids", type_=ARRAY(BigInteger)))

# The WHERE clause is the predicate of the partial index `ix_wallets_stats_pending`;
# without that index every call reads all of `wallets`.
_DUE = text(
    """
    SELECT id, address FROM wallets
    WHERE stats_requested_at IS NOT NULL
      AND (stats_fetched_at IS NULL OR stats_fetched_at < stats_requested_at)
    ORDER BY stats_requested_at, id
    LIMIT :limit
    """
)

_STORE = text(
    """
    UPDATE wallets SET join_date = :join_date, distinct_markets = :distinct_markets,
        realized_pnl = :realized_pnl, volume_usdc = :volume_usdc, stats = :stats
    WHERE id = :id
    """
).bindparams(bindparam("stats", type_=JSONB))

_MARK = text("UPDATE wallets SET stats_fetched_at = :now WHERE id IN :ids").bindparams(
    bindparam("ids", expanding=True)
)


def request_wallet_stats(conn: Connection, wallet_ids: Sequence[int], now: datetime) -> None:
    """Queue the wallets for `enrich_wallets`; a wallet already pending keeps its place."""
    if wallet_ids:
        conn.execute(_REQUEST, {"now": now, "ids": list(wallet_ids)})


def enrich_wallets(
    conn: Connection, data_api: DataApi, now: datetime, *, limit: int = 200
) -> EnrichResult:
    """Fetch statistics and deposits of due wallets.

    `done` is the number of wallets stored or found unknown to the API, `failed` the
    number whose requests or writes failed (logged; nothing of such a wallet is written).
    Every wallet of both kinds gets `stats_fetched_at = now`, so that one bad wallet
    cannot block the queue.
    """
    due = conn.execute(_DUE, {"limit": limit}).all()
    if not due:
        return EnrichResult(0, 0)
    failed = 0
    # Every request comes before the first write (see the package docstring).
    fetched: list[tuple[int, str, UserStats, list[Deposit]]] = []
    for wallet_id, address in due:
        try:
            stats = data_api.get_user_stats(address)
            if stats is not None:
                fetched.append((wallet_id, address, stats, data_api.get_deposits(address)))
        except Exception as exc:
            logger.exception("statistics of wallet %s failed: %s", address, exc)
            failed += 1

    lock_wallets(conn, [wallet_id for wallet_id, _ in due])
    for wallet_id, address, stats, deposits in fetched:
        try:
            with conn.begin_nested():
                _store_wallet(conn, wallet_id, stats, deposits)
        except Exception as exc:
            logger.exception("storing statistics of wallet %s failed: %s", address, exc)
            failed += 1
    conn.execute(_MARK, {"now": now, "ids": [wallet_id for wallet_id, _ in due]})
    return EnrichResult(len(due) - failed, failed)


def _store_wallet(
    conn: Connection, wallet_id: int, stats: UserStats, deposits: list[Deposit]
) -> None:
    conn.execute(
        _STORE,
        {
            "id": wallet_id,
            "join_date": stats.join_date,
            "distinct_markets": stats.distinct_markets,
            "realized_pnl": stats.realized_pnl,
            "volume_usdc": stats.volume_usdc,
            # The reader parses numbers as Decimal, which JSONB rejects: store them as text.
            "stats": json.loads(json.dumps(stats.raw, default=str)),
        },
    )
    if deposits:
        stmt = insert(wallet_deposits).values(
            [
                {
                    "wallet_id": wallet_id,
                    "tx_hash": bytes.fromhex(d.transaction_hash.removeprefix("0x")),
                    "ts": d.ts,
                    "usdc": d.usdc,
                }
                for d in deposits
            ]
        )
        conn.execute(
            stmt.on_conflict_do_update(
                index_elements=[wallet_deposits.c.wallet_id, wallet_deposits.c.tx_hash],
                set_={"ts": stmt.excluded.ts, "usdc": stmt.excluded.usdc},
            )
        )
