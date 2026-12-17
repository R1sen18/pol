"""Indexes for the signal lists of the web interface.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-17

The signal list sorts by `(score DESC, id DESC)` or `(created_at DESC, id DESC)` with
keyset paging; without a matching index every page sorts the whole table. The wallet
page reads the signals in which a wallet is the related wallet. `ix_signals_created_at`
is replaced by the two-column index that also serves it.
"""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_signals_related_wallet_id", "signals", ["related_wallet_id"])
    op.create_index("ix_signals_score_id", "signals", [sa.text("score DESC"), sa.text("id DESC")])
    op.drop_index("ix_signals_created_at", table_name="signals")
    op.create_index(
        "ix_signals_created_at_id", "signals", [sa.text("created_at DESC"), sa.text("id DESC")]
    )


def downgrade() -> None:
    op.drop_index("ix_signals_created_at_id", table_name="signals")
    op.create_index("ix_signals_created_at", "signals", ["created_at"])
    op.drop_index("ix_signals_score_id", table_name="signals")
    op.drop_index("ix_signals_related_wallet_id", table_name="signals")
