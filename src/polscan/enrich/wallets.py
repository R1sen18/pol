"""Wallet statistics and deposits from `/v2/user-stats` and `/v2/activity` (spec section 7.2).

Detectors ask for statistics with `request_wallet_stats`; `enrich_wallets` serves the
oldest pending request first.
"""

import json
import logging
from collections.abc import Sequence
from datetime import datetime, timedelta

from sqlalchemy import Connection, bindparam, text
from sqlalchemy.dialects.postgresql import JSONB, insert

from polscan.polymarket.data_api import DataApi
from polscan.schema import wallet_deposits

# Detectors request statistics for a wallet that has none or older ones than this.
STATS_MAX_AGE = timedelta(hours=24)

logger = logging.getLogger(__name__)

# Pending: requested and not answered since. A pending request keeps its time, so that a
# wallet asked for again and again keeps its place in the queue.
_REQUEST = text(
    """
    UPDATE wallets SET stats_requested_at = :now
    WHERE id IN :ids
      AND NOT (stats_requested_at IS NOT NULL
               AND (stats_fetched_at IS NULL OR stats_requested_at > stats_fetched_at))
    """
).bindparams(bindparam("ids", expanding=True))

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

_MARK = text("UPDATE wallets SET stats_fetched_at = :now WHERE id = :id")


def request_wallet_stats(conn: Connection, wallet_ids: Sequence[int], now: datetime) -> None:
    """Queue the wallets for `enrich_wallets`; a wallet already pending keeps its place."""
    if wallet_ids:
        conn.execute(_REQUEST, {"now": now, "ids": list(wallet_ids)})


def enrich_wallets(conn: Connection, data_api: DataApi, now: datetime, *, limit: int = 200) -> int:
    """Fetch statistics and deposits of due wallets; returns the number processed.

    Every wallet processed gets `stats_fetched_at = now`: a wallet the API does not know,
    and one whose requests failed (logged; its partial writes are rolled back), so that
    one bad wallet cannot block the queue.
    """
    due = conn.execute(_DUE, {"limit": limit}).all()
    for wallet_id, address in due:
        try:
            with conn.begin_nested():
                _enrich_wallet(conn, data_api, wallet_id, address)
        except Exception as exc:
            logger.exception("statistics of wallet %s failed: %s", address, exc)
        conn.execute(_MARK, {"now": now, "id": wallet_id})
    return len(due)


def _enrich_wallet(conn: Connection, data_api: DataApi, wallet_id: int, address: str) -> None:
    stats = data_api.get_user_stats(address)
    if stats is None:
        return
    deposits = data_api.get_deposits(address)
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
