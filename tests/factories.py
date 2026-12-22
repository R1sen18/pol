"""Test data: database helpers that insert one row with sensible defaults.

Every helper accepts any column of its table as a keyword argument. Unique
columns the caller does not pass get fresh values. Timestamp columns also
accept epoch seconds (int); hash columns also accept "0x..." hex text.
"""

import itertools
import uuid
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal

from helpers import NOW
from sqlalchemy import Connection, DateTime, Engine, LargeBinary, Table, func
from sqlalchemy.dialects.postgresql import insert

from polscan.partitions import ensure_month_partition
from polscan.polymarket.types import TradeRow
from polscan.schema import (
    ingest_state,
    job_runs,
    market_daily,
    market_tags,
    markets,
    pair_daily,
    signals,
    tags,
    tokens,
    trades,
    wallet_deposits,
    wallet_token_stats,
    wallets,
)

_seq = itertools.count(1)


def _next() -> int:
    return next(_seq)


def _coerce(table: Table, cols: dict) -> dict:
    out = {}
    for name, value in cols.items():
        col_type = table.c[name].type
        if isinstance(col_type, DateTime) and isinstance(value, int):
            value = datetime.fromtimestamp(value, UTC)
        elif isinstance(col_type, LargeBinary) and isinstance(value, str):
            value = bytes.fromhex(value.removeprefix("0x"))
        out[name] = value
    return out


@contextmanager
def _connection(target: Engine | Connection):
    if isinstance(target, Engine):
        with target.begin() as c:
            yield c
    else:
        yield target


def _insert(target: Engine | Connection, table: Table, cols: dict, returning: bool = False):
    stmt = table.insert().values(**_coerce(table, cols))
    with _connection(target) as c:
        if returning:
            return c.execute(stmt.returning(table.c.id)).scalar_one()
        c.execute(stmt)
        return None


def add_wallet(conn, **cols) -> int:
    cols.setdefault("address", "0x" + f"{_next():040x}")
    return _insert(conn, wallets, cols, returning=True)


def add_market(conn, **cols) -> int:
    cols.setdefault("condition_id", "0x" + f"{_next():064x}")
    return _insert(conn, markets, cols, returning=True)


def add_token(conn, market_id: int, **cols) -> int:
    cols.setdefault("token_id", 10**76 + _next())
    cols.setdefault("outcome", "Yes")
    cols.setdefault("outcome_index", 0)
    return _insert(conn, tokens, {"market_id": market_id, **cols}, returning=True)


def add_trade(conn, wallet_id: int, token_id: int, **cols) -> None:
    """Insert one trade; creates the month partition when it is missing."""
    n = _next()
    cols = _coerce(trades, cols)
    cols.setdefault("ts", NOW)
    cols.setdefault("trade_key", n.to_bytes(16, "big"))
    cols.setdefault("tx_hash", n.to_bytes(32, "big"))
    cols.setdefault("side", 1)
    cols.setdefault("price", Decimal("0.5"))
    cols.setdefault("size", Decimal("10"))
    cols.setdefault("cash_usd", cols["size"] * cols["price"])
    with _connection(conn) as c:
        ensure_month_partition(c, "trades", cols["ts"].astimezone(UTC).date())
        _insert(c, trades, {"wallet_id": wallet_id, "token_id": token_id, **cols})


def add_wallet_token_stats(conn, wallet_id: int, token_id: int, **cols) -> None:
    cols.setdefault("first_ts", NOW)
    cols.setdefault("last_ts", NOW)
    _insert(conn, wallet_token_stats, {"wallet_id": wallet_id, "token_id": token_id, **cols})


def add_pair_daily(conn, **cols) -> None:
    """Insert one pair_daily row; creates wallets, market and partition when not given."""
    with _connection(conn) as c:
        if "wallet_lo" not in cols and "wallet_hi" not in cols:
            cols["wallet_lo"], cols["wallet_hi"] = sorted((add_wallet(c), add_wallet(c)))
        if "market_id" not in cols:
            cols["market_id"] = add_market(c)
        cols.setdefault("day", NOW.date())
        cols.setdefault("n_fills", 1)
        cols.setdefault("shares", Decimal("10"))
        cols.setdefault("cash_usd", Decimal("5"))
        ensure_month_partition(c, "pair_daily", cols["day"])
        _insert(c, pair_daily, cols)


def add_market_daily(conn, market_id: int, **cols) -> None:
    cols.setdefault("day", NOW.date())
    cols.setdefault("n_rows", 2)
    cols.setdefault("shares", Decimal("20"))
    _insert(conn, market_daily, {"market_id": market_id, **cols})


def add_deposit(conn, wallet_id: int, **cols) -> None:
    cols.setdefault("tx_hash", _next().to_bytes(32, "big"))
    cols.setdefault("ts", NOW)
    cols.setdefault("usdc", Decimal("100"))
    _insert(conn, wallet_deposits, {"wallet_id": wallet_id, **cols})


def add_tag(conn, market_id: int, **cols) -> int:
    """Upsert a tag and link it to the market; returns the tag id."""
    cols.setdefault("id", 1_000_000 + _next())
    cols.setdefault("label", f"Tag {cols['id']}")
    cols.setdefault("slug", f"tag-{cols['id']}")
    stmt = insert(tags).values(**cols)
    stmt = stmt.on_conflict_do_update(
        index_elements=[tags.c.id], set_={"label": stmt.excluded.label, "slug": stmt.excluded.slug}
    )
    link = (
        insert(market_tags).values(market_id=market_id, tag_id=cols["id"]).on_conflict_do_nothing()
    )
    with _connection(conn) as c:
        c.execute(stmt)
        c.execute(link)
    return cols["id"]


def add_signal(conn, wallet_id: int, **cols) -> int:
    cols.setdefault("detector", "insider")
    cols.setdefault("dedup_key", uuid.uuid4().hex)
    cols.setdefault("score", 50)
    cols.setdefault("severity", "medium")
    return _insert(conn, signals, {"wallet_id": wallet_id, **cols}, returning=True)


def add_job_run(conn, job: str, **cols) -> int:
    cols = _coerce(job_runs, cols)
    cols.setdefault("started_at", NOW)
    cols.setdefault("finished_at", cols["started_at"])
    cols.setdefault("ok", True)
    return _insert(conn, job_runs, {"job": job, **cols}, returning=True)


def set_ingest_state(conn, stream: str, **cols) -> None:
    """Insert or update the ingest_state row of `stream` with the given columns."""
    cols = _coerce(ingest_state, cols)
    stmt = insert(ingest_state).values(stream=stream, **cols)
    stmt = stmt.on_conflict_do_update(
        index_elements=[ingest_state.c.stream],
        set_={**{name: stmt.excluded[name] for name in cols}, "updated_at": func.now()},
    )
    with _connection(conn) as c:
        c.execute(stmt)


def make_trade_row(**overrides) -> TradeRow:
    """One row of the trade feed as the API reader returns it."""
    row = TradeRow(
        proxy_wallet="0x" + "a" * 40,
        side="BUY",
        token_id="1",
        condition_id="0x" + "c" * 64,
        size=Decimal("10"),
        price=Decimal("0.5"),
        timestamp=1_797_500_000,
        transaction_hash="0x" + "1" * 64,
        title="",
        slug="",
        event_slug="",
        outcome="Yes",
        outcome_index=0,
        name="",
        pseudonym="",
    )
    return replace(row, **overrides)
