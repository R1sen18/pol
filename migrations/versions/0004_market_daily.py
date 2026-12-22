"""Trade rows per market and day, for the statistics pages of the web interface.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-22

`market_daily` holds the number of trade rows and the sum of their sizes per market and UTC
day. The ingest keeps it up to date (`polscan.ingest.store`); this migration builds it from
the trades already stored, which reads the whole `trades` table once (measured: 4 seconds
for 6.7 million rows). Run it while no ingest process is running: `trades` is locked against
writes until the migration has committed, so that no row is missed.
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "market_daily",
        sa.Column("day", sa.Date, nullable=False),
        sa.Column("market_id", sa.BigInteger, nullable=False),
        sa.Column("n_rows", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("shares", sa.Numeric, nullable=False, server_default=sa.text("0")),
        sa.PrimaryKeyConstraint("day", "market_id"),
    )
    op.execute("LOCK TABLE trades IN SHARE MODE")
    op.execute(
        """
        INSERT INTO market_daily (day, market_id, n_rows, shares)
        SELECT CAST(t.ts AT TIME ZONE 'UTC' AS date), k.market_id, count(*), sum(t.size)
        FROM trades t JOIN tokens k ON k.id = t.token_id
        GROUP BY 1, 2
        """
    )


def downgrade() -> None:
    op.drop_table("market_daily")
