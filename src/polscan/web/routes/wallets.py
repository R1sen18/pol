"""Wallet page: profile, signals, positions, daily cash, deposits and counterparties."""

from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse

from polscan.web.app import templates
from polscan.web.charts import trades_of_day_url
from polscan.web.deps import Conn
from polscan.web.paging import Page
from polscan.web.queries.wallets import (
    DAILY_CASH_MAX_TRADES,
    get_wallet,
    request_stats,
    wallet_counterparties,
    wallet_daily_cash,
    wallet_deposits,
    wallet_positions,
    wallet_signals,
)

router = APIRouter()

DAILY_CASH_DAYS = 90
COUNTERPARTY_DAYS = 30


def utc_now() -> datetime:
    """The current time; tests replace it."""
    return datetime.now(UTC)


def _found(conn, address: str):
    wallet = get_wallet(conn, address)
    if wallet is None:
        raise HTTPException(status_code=404)
    return wallet


def _daily_cash_chart(series, address: str) -> dict:
    """Chart spec for `charts.js`; amounts as strings so that no `Decimal` becomes a float.

    A bar links to the wallet's trades of its day.
    """
    return {
        "type": "bar",
        "labels": [day.isoformat() for day, _, _ in series],
        "datasets": [
            {"label": "Buy cash", "data": [str(buy) for _, buy, _ in series]},
            {"label": "Sell cash", "data": [str(sell) for _, _, sell in series]},
        ],
        "links": [trades_of_day_url(day, wallet=address) for day, _, _ in series],
        "x_title": "Day (UTC)",
        "y_title": "USD",
    }


@router.get("/wallets/{address}")
def wallet_page(request: Request, conn: Conn, address: str):
    wallet = _found(conn, address)
    now = utc_now()
    series = wallet_daily_cash(conn, wallet.id, days=DAILY_CASH_DAYS, now=now)
    context = {
        "w": wallet,
        "signals_page": Page(rows=wallet_signals(conn, wallet.id), next_cursor=None),
        "next_url": None,
        "positions": wallet_positions(conn, wallet.id),
        "daily_cash": series,
        "chart": _daily_cash_chart(series, wallet.address),
        "daily_cash_days": DAILY_CASH_DAYS,
        "daily_cash_max_trades": DAILY_CASH_MAX_TRADES,
        "deposits": wallet_deposits(conn, wallet.id),
        "counterparties": wallet_counterparties(conn, wallet.id, days=COUNTERPARTY_DAYS, now=now),
        "counterparty_days": COUNTERPARTY_DAYS,
    }
    return templates.TemplateResponse(request, "wallet.html", context)


@router.post("/wallets/{address}/request-stats")
def wallet_request_stats(conn: Conn, address: str):
    wallet = _found(conn, address)
    request_stats(conn, wallet.id, utc_now())
    return RedirectResponse(f"/wallets/{wallet.address}", status_code=303)
