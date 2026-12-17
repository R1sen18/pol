"""Initial schema.

Revision ID: 0001
Revises:
Create Date: 2026-12-17

Written by hand from `polscan.schema`; `tests/test_schema.py` checks that the
two agree. `trades` and `pair_daily` are partitioned by month; the partitions
are created at run time by `polscan.partitions`, not here.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def _ts(name: str, nullable: bool = True, **kw) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable, **kw)


def _amount(name: str) -> sa.Column:
    return sa.Column(name, sa.Numeric, nullable=False, server_default=sa.text("0"))


def _trgm_index(name: str, table: str, column: str) -> None:
    op.create_index(
        name,
        table,
        [column],
        postgresql_using="gin",
        postgresql_ops={column: "gin_trgm_ops"},
    )


def upgrade() -> None:
    # pg_trgm is a trusted extension (PostgreSQL 13+): the database owner may create it.
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")

    op.create_table(
        "wallets",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("address", sa.Text, nullable=False),
        sa.Column("name", sa.Text),
        sa.Column("pseudonym", sa.Text),
        _ts("first_trade_ts"),
        _ts("last_trade_ts"),
        _ts("join_date"),
        sa.Column("distinct_markets", sa.Integer),
        sa.Column("realized_pnl", sa.Numeric),
        sa.Column("volume_usdc", sa.Numeric),
        sa.Column("stats", JSONB),
        _ts("stats_fetched_at"),
        _ts("stats_requested_at"),
        sa.UniqueConstraint("address", name="uq_wallets_address"),
    )
    op.create_index(
        "ix_wallets_address_pattern",
        "wallets",
        ["address"],
        postgresql_ops={"address": "text_pattern_ops"},
    )
    _trgm_index("ix_wallets_name_trgm", "wallets", "name")
    _trgm_index("ix_wallets_pseudonym_trgm", "wallets", "pseudonym")

    op.create_table(
        "markets",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("condition_id", sa.Text, nullable=False),
        sa.Column("title", sa.Text),
        sa.Column("slug", sa.Text),
        sa.Column("event_slug", sa.Text),
        sa.Column("gamma_market_id", sa.BigInteger),
        sa.Column("event_id", sa.BigInteger),
        _ts("start_date"),
        _ts("end_date"),
        sa.Column("closed", sa.Boolean, nullable=False, server_default=sa.text("false")),
        _ts("closed_time"),
        sa.Column("neg_risk", sa.Boolean),
        sa.Column("volume_usd", sa.Numeric),
        sa.Column("liquidity_usd", sa.Numeric),
        sa.Column("resolution_status", sa.Text),
        _ts("resolved_at"),
        _ts("last_trade_ts"),
        _ts("meta_fetched_at"),
        _ts("resolution_checked_at"),
        sa.UniqueConstraint("condition_id", name="uq_markets_condition_id"),
    )
    _trgm_index("ix_markets_title_trgm", "markets", "title")
    _trgm_index("ix_markets_slug_trgm", "markets", "slug")

    op.create_table(
        "tokens",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("token_id", sa.Numeric(78, 0), nullable=False),
        sa.Column("market_id", sa.BigInteger, sa.ForeignKey("markets.id"), nullable=False),
        sa.Column("outcome", sa.Text),
        sa.Column("outcome_index", sa.Integer),
        sa.Column("resolved", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("final_price", sa.Numeric),
        _ts("resolved_recorded_at"),
        sa.UniqueConstraint("token_id", name="uq_tokens_token_id"),
    )
    op.create_index("ix_tokens_market_id", "tokens", ["market_id"])

    op.create_table(
        "tags",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=False),
        sa.Column("label", sa.Text),
        sa.Column("slug", sa.Text),
    )

    op.create_table(
        "market_tags",
        sa.Column("market_id", sa.BigInteger, sa.ForeignKey("markets.id"), nullable=False),
        sa.Column("tag_id", sa.Integer, sa.ForeignKey("tags.id"), nullable=False),
        sa.PrimaryKeyConstraint("market_id", "tag_id"),
    )

    op.create_table(
        "trades",
        _ts("ts", nullable=False),
        sa.Column("trade_key", sa.LargeBinary, nullable=False),
        sa.Column("tx_hash", sa.LargeBinary, nullable=False),
        sa.Column("wallet_id", sa.BigInteger, nullable=False),
        sa.Column("token_id", sa.BigInteger, nullable=False),
        sa.Column("side", sa.SmallInteger, nullable=False),
        sa.Column("price", sa.Numeric, nullable=False),
        sa.Column("size", sa.Numeric, nullable=False),
        sa.Column("cash_usd", sa.Numeric, nullable=False),
        sa.PrimaryKeyConstraint("ts", "trade_key"),
        postgresql_partition_by="RANGE (ts)",
    )
    op.create_index("ix_trades_wallet_id_ts", "trades", ["wallet_id", "ts"])
    op.create_index("ix_trades_token_id_ts", "trades", ["token_id", "ts"])

    op.create_table(
        "wallet_token_stats",
        sa.Column("wallet_id", sa.BigInteger, nullable=False),
        sa.Column("token_id", sa.BigInteger, nullable=False),
        _amount("buy_shares"),
        _amount("buy_cash"),
        _amount("sell_shares"),
        _amount("sell_cash"),
        sa.Column("n_fills", sa.Integer, nullable=False, server_default=sa.text("0")),
        _ts("first_ts"),
        _ts("last_ts"),
        _ts("updated_at", nullable=False, server_default=sa.text("now()")),
        sa.PrimaryKeyConstraint("wallet_id", "token_id"),
    )
    op.create_index("ix_wallet_token_stats_token_id", "wallet_token_stats", ["token_id"])
    op.create_index("ix_wallet_token_stats_updated_at", "wallet_token_stats", ["updated_at"])

    op.create_table(
        "pair_daily",
        sa.Column("day", sa.Date, nullable=False),
        sa.Column("wallet_lo", sa.BigInteger, nullable=False),
        sa.Column("wallet_hi", sa.BigInteger, nullable=False),
        sa.Column("market_id", sa.BigInteger, nullable=False),
        sa.Column("n_fills", sa.Integer, nullable=False, server_default=sa.text("0")),
        _amount("shares"),
        _amount("cash_usd"),
        sa.PrimaryKeyConstraint("day", "wallet_lo", "wallet_hi", "market_id"),
        sa.CheckConstraint("wallet_lo <= wallet_hi", name="ck_pair_daily_wallet_order"),
        postgresql_partition_by="RANGE (day)",
    )
    op.create_index("ix_pair_daily_day_wallet_hi", "pair_daily", ["day", "wallet_hi"])

    op.create_table(
        "wallet_deposits",
        sa.Column("wallet_id", sa.BigInteger, nullable=False),
        sa.Column("tx_hash", sa.LargeBinary, nullable=False),
        _ts("ts", nullable=False),
        sa.Column("usdc", sa.Numeric, nullable=False),
        sa.PrimaryKeyConstraint("wallet_id", "tx_hash"),
    )

    op.create_table(
        "signals",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("detector", sa.Text, nullable=False),
        sa.Column("dedup_key", sa.Text, nullable=False),
        sa.Column("wallet_id", sa.BigInteger, sa.ForeignKey("wallets.id"), nullable=False),
        sa.Column("related_wallet_id", sa.BigInteger),
        sa.Column("market_id", sa.BigInteger),
        sa.Column("token_id", sa.BigInteger),
        sa.Column("window_day", sa.Date),
        sa.Column("score", sa.SmallInteger, nullable=False),
        sa.Column("severity", sa.Text, nullable=False),
        sa.Column("outcome", sa.Text),
        sa.Column("features", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("reasons", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("status", sa.Text, nullable=False, server_default=sa.text("'new'")),
        sa.Column("note", sa.Text),
        _ts("created_at", nullable=False, server_default=sa.text("now()")),
        _ts("updated_at", nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("detector", "dedup_key", name="uq_signals_detector_dedup_key"),
        sa.CheckConstraint(
            "status IN ('new', 'watching', 'dismissed', 'escalated')", name="ck_signals_status"
        ),
        sa.CheckConstraint("severity IN ('low', 'medium', 'high')", name="ck_signals_severity"),
    )
    op.create_index("ix_signals_detector_score", "signals", ["detector", sa.text("score DESC")])
    op.create_index("ix_signals_wallet_id", "signals", ["wallet_id"])
    op.create_index("ix_signals_market_id", "signals", ["market_id"])
    op.create_index("ix_signals_created_at", "signals", ["created_at"])

    op.create_table(
        "ingest_state",
        sa.Column("stream", sa.Text, primary_key=True),
        _ts("covered_until"),
        _ts("walk_stop_ts"),
        sa.Column("resume_cursor", sa.Text),
        _ts("updated_at", nullable=False, server_default=sa.text("now()")),
    )

    op.create_table(
        "job_runs",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("job", sa.Text, nullable=False),
        _ts("started_at", nullable=False),
        _ts("finished_at"),
        sa.Column("ok", sa.Boolean, nullable=False),
        sa.Column("stats", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("error", sa.Text),
    )
    op.create_index("ix_job_runs_job_started_at", "job_runs", ["job", sa.text("started_at DESC")])


def downgrade() -> None:
    for table in (
        "job_runs",
        "ingest_state",
        "signals",
        "wallet_deposits",
        "pair_daily",
        "wallet_token_stats",
        "trades",
        "market_tags",
        "tags",
        "tokens",
        "markets",
        "wallets",
    ):
        op.drop_table(table)
