"""Partial index for the queue of pending wallet statistics requests.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-17

`polscan.enrich.wallets.enrich_wallets` reads the oldest pending requests several times
per cycle. Without an index that is a scan of all of `wallets` each time; the index
holds only the pending rows, in queue order.
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

PENDING = (
    "stats_requested_at IS NOT NULL "
    "AND (stats_fetched_at IS NULL OR stats_fetched_at < stats_requested_at)"
)


def upgrade() -> None:
    op.create_index(
        "ix_wallets_stats_pending",
        "wallets",
        ["stats_requested_at", "id"],
        postgresql_where=sa.text(PENDING),
    )


def downgrade() -> None:
    op.drop_index("ix_wallets_stats_pending", table_name="wallets")
