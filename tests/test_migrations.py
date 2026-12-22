from decimal import Decimal

from alembic import command
from alembic.config import Config
from conftest import ROOT
from factories import add_market, add_token, add_trade, add_wallet
from helpers import C1, C2, DAY, NOW, all_rows


def _migrate(engine, step, revision: str) -> None:
    cfg = Config(str(ROOT / "alembic.ini"))
    with engine.begin() as c:
        cfg.attributes["connection"] = c
        step(cfg, revision)


def test_0004_builds_market_daily_from_the_trades_already_stored(engine, clean_db):
    _migrate(engine, command.downgrade, "0003")
    try:
        with engine.begin() as c:
            assert all_rows(c, "SELECT to_regclass('market_daily') IS NULL") == [(True,)]
            wallet = add_wallet(c)
            m1, m2 = add_market(c, condition_id=C1), add_market(c, condition_id=C2)
            yes, no, other = add_token(c, m1), add_token(c, m1), add_token(c, m2)
            late = NOW.replace(hour=23, minute=59, second=59)
            add_trade(c, wallet, yes, ts=late, size=Decimal("10"))
            add_trade(c, wallet, no, ts=late, size=Decimal("2.5"))
            add_trade(c, wallet, yes, ts=late + DAY / 86_400, size=Decimal("4"))  # next UTC day
            add_trade(c, wallet, other, ts=late, size=Decimal("7"))
    finally:
        _migrate(engine, command.upgrade, "head")
    with engine.connect() as c:
        assert all_rows(
            c,
            "SELECT CAST(d.day AS text), m.condition_id, d.n_rows, d.shares FROM market_daily d "
            "JOIN markets m ON m.id = d.market_id ORDER BY 1, 2",
        ) == [
            ("2026-12-17", C1, 2, Decimal("12.5")),
            ("2026-12-17", C2, 1, Decimal("7")),
            ("2026-12-18", C1, 1, Decimal("4")),
        ]
