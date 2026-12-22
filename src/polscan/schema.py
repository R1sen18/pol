"""Database schema (spec section 6). The migrations in `migrations/` must match it."""

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    Numeric,
    PrimaryKeyConstraint,
    SmallInteger,
    Table,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB

metadata = MetaData()


def _ts(name: str, nullable: bool = True, **kw) -> Column:
    return Column(name, DateTime(timezone=True), nullable=nullable, **kw)


def _amount(name: str) -> Column:
    return Column(name, Numeric, nullable=False, server_default=text("0"))


wallets = Table(
    "wallets",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column("address", Text, nullable=False),
    Column("name", Text),
    Column("pseudonym", Text),
    _ts("first_trade_ts"),
    _ts("last_trade_ts"),
    _ts("join_date"),
    Column("distinct_markets", Integer),
    Column("realized_pnl", Numeric),
    Column("volume_usdc", Numeric),
    Column("stats", JSONB),
    _ts("stats_fetched_at"),
    _ts("stats_requested_at"),
    UniqueConstraint("address", name="uq_wallets_address"),
    Index("ix_wallets_address_pattern", "address", postgresql_ops={"address": "text_pattern_ops"}),
    Index(
        "ix_wallets_name_trgm",
        "name",
        postgresql_using="gin",
        postgresql_ops={"name": "gin_trgm_ops"},
    ),
    Index(
        "ix_wallets_pseudonym_trgm",
        "pseudonym",
        postgresql_using="gin",
        postgresql_ops={"pseudonym": "gin_trgm_ops"},
    ),
    # The queue of `polscan.enrich.wallets`: only wallets with a pending request.
    Index(
        "ix_wallets_stats_pending",
        "stats_requested_at",
        "id",
        postgresql_where=text(
            "stats_requested_at IS NOT NULL "
            "AND (stats_fetched_at IS NULL OR stats_fetched_at < stats_requested_at)"
        ),
    ),
)

markets = Table(
    "markets",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column("condition_id", Text, nullable=False),
    Column("title", Text),
    Column("slug", Text),
    Column("event_slug", Text),
    Column("gamma_market_id", BigInteger),
    Column("event_id", BigInteger),
    _ts("start_date"),
    _ts("end_date"),
    Column("closed", Boolean, nullable=False, server_default=text("false")),
    _ts("closed_time"),
    Column("neg_risk", Boolean),
    Column("volume_usd", Numeric),
    Column("liquidity_usd", Numeric),
    Column("resolution_status", Text),
    _ts("resolved_at"),
    _ts("last_trade_ts"),
    _ts("meta_fetched_at"),
    _ts("resolution_checked_at"),
    UniqueConstraint("condition_id", name="uq_markets_condition_id"),
    Index(
        "ix_markets_title_trgm",
        "title",
        postgresql_using="gin",
        postgresql_ops={"title": "gin_trgm_ops"},
    ),
    Index(
        "ix_markets_slug_trgm",
        "slug",
        postgresql_using="gin",
        postgresql_ops={"slug": "gin_trgm_ops"},
    ),
)

tokens = Table(
    "tokens",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column("token_id", Numeric(78, 0), nullable=False),
    Column("market_id", BigInteger, ForeignKey("markets.id"), nullable=False),
    Column("outcome", Text),
    Column("outcome_index", Integer),
    Column("resolved", Boolean, nullable=False, server_default=text("false")),
    Column("final_price", Numeric),
    _ts("resolved_recorded_at"),
    UniqueConstraint("token_id", name="uq_tokens_token_id"),
    Index("ix_tokens_market_id", "market_id"),
)

tags = Table(
    "tags",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=False),
    Column("label", Text),
    Column("slug", Text),
)

market_tags = Table(
    "market_tags",
    metadata,
    Column("market_id", BigInteger, ForeignKey("markets.id"), nullable=False),
    Column("tag_id", Integer, ForeignKey("tags.id"), nullable=False),
    PrimaryKeyConstraint("market_id", "tag_id"),
)

trades = Table(
    "trades",
    metadata,
    _ts("ts", nullable=False),
    Column("trade_key", LargeBinary, nullable=False),
    Column("tx_hash", LargeBinary, nullable=False),
    Column("wallet_id", BigInteger, nullable=False),
    Column("token_id", BigInteger, nullable=False),
    Column("side", SmallInteger, nullable=False),
    Column("price", Numeric, nullable=False),
    Column("size", Numeric, nullable=False),
    Column("cash_usd", Numeric, nullable=False),
    PrimaryKeyConstraint("ts", "trade_key"),
    Index("ix_trades_wallet_id_ts", "wallet_id", "ts"),
    Index("ix_trades_token_id_ts", "token_id", "ts"),
    postgresql_partition_by="RANGE (ts)",
)

wallet_token_stats = Table(
    "wallet_token_stats",
    metadata,
    Column("wallet_id", BigInteger, nullable=False),
    Column("token_id", BigInteger, nullable=False),
    _amount("buy_shares"),
    _amount("buy_cash"),
    _amount("sell_shares"),
    _amount("sell_cash"),
    Column("n_fills", Integer, nullable=False, server_default=text("0")),
    _ts("first_ts"),
    _ts("last_ts"),
    _ts("updated_at", nullable=False, server_default=text("now()")),
    PrimaryKeyConstraint("wallet_id", "token_id"),
    Index("ix_wallet_token_stats_token_id", "token_id"),
    Index("ix_wallet_token_stats_updated_at", "updated_at"),
)

pair_daily = Table(
    "pair_daily",
    metadata,
    Column("day", Date, nullable=False),
    Column("wallet_lo", BigInteger, nullable=False),
    Column("wallet_hi", BigInteger, nullable=False),
    Column("market_id", BigInteger, nullable=False),
    Column("n_fills", Integer, nullable=False, server_default=text("0")),
    _amount("shares"),
    _amount("cash_usd"),
    PrimaryKeyConstraint("day", "wallet_lo", "wallet_hi", "market_id"),
    CheckConstraint("wallet_lo <= wallet_hi", name="ck_pair_daily_wallet_order"),
    Index("ix_pair_daily_day_wallet_hi", "day", "wallet_hi"),
    postgresql_partition_by="RANGE (day)",
)

# Trade rows per market and UTC day. Every fill is stored once for the taker and once for
# each maker, so the shares matched (the figure Polymarket reports as volume) are half of
# `shares`.
market_daily = Table(
    "market_daily",
    metadata,
    Column("day", Date, nullable=False),
    Column("market_id", BigInteger, nullable=False),
    Column("n_rows", Integer, nullable=False, server_default=text("0")),
    _amount("shares"),
    PrimaryKeyConstraint("day", "market_id"),
)

wallet_deposits = Table(
    "wallet_deposits",
    metadata,
    Column("wallet_id", BigInteger, nullable=False),
    Column("tx_hash", LargeBinary, nullable=False),
    _ts("ts", nullable=False),
    Column("usdc", Numeric, nullable=False),
    PrimaryKeyConstraint("wallet_id", "tx_hash"),
)

signals = Table(
    "signals",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column("detector", Text, nullable=False),
    Column("dedup_key", Text, nullable=False),
    Column("wallet_id", BigInteger, ForeignKey("wallets.id"), nullable=False),
    Column("related_wallet_id", BigInteger),
    Column("market_id", BigInteger),
    Column("token_id", BigInteger),
    Column("window_day", Date),
    Column("score", SmallInteger, nullable=False),
    Column("severity", Text, nullable=False),
    Column("outcome", Text),
    Column("features", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column("reasons", JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    Column("status", Text, nullable=False, server_default=text("'new'")),
    Column("note", Text),
    _ts("created_at", nullable=False, server_default=text("now()")),
    _ts("updated_at", nullable=False, server_default=text("now()")),
    UniqueConstraint("detector", "dedup_key", name="uq_signals_detector_dedup_key"),
    CheckConstraint(
        "status IN ('new', 'watching', 'dismissed', 'escalated')", name="ck_signals_status"
    ),
    CheckConstraint("severity IN ('low', 'medium', 'high')", name="ck_signals_severity"),
    Index("ix_signals_detector_score", "detector", text("score DESC")),
    Index("ix_signals_wallet_id", "wallet_id"),
    Index("ix_signals_market_id", "market_id"),
    Index("ix_signals_related_wallet_id", "related_wallet_id"),
    Index("ix_signals_score_id", text("score DESC"), text("id DESC")),
    Index("ix_signals_created_at_id", text("created_at DESC"), text("id DESC")),
)

ingest_state = Table(
    "ingest_state",
    metadata,
    Column("stream", Text, primary_key=True),
    _ts("covered_until"),
    _ts("walk_stop_ts"),
    Column("resume_cursor", Text),
    _ts("updated_at", nullable=False, server_default=text("now()")),
)

job_runs = Table(
    "job_runs",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column("job", Text, nullable=False),
    _ts("started_at", nullable=False),
    _ts("finished_at"),
    Column("ok", Boolean, nullable=False),
    Column("stats", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column("error", Text),
    Index("ix_job_runs_job_started_at", "job", text("started_at DESC")),
)
