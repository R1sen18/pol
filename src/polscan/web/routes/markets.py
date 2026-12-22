"""Market page: metadata, tags, resolution, hourly prices, largest positions, signals."""

from datetime import UTC, datetime
from decimal import Decimal
from urllib.parse import quote, urlencode

from fastapi import APIRouter, HTTPException, Request

from polscan.web.app import templates
from polscan.web.charts import trades_of_hour_url
from polscan.web.deps import Conn
from polscan.web.queries.markets import (
    HOURLY_PRICE_MAX_TRADES,
    get_market,
    market_hourly_prices,
    market_signals,
    market_top_positions,
)

router = APIRouter()

CHART_DAYS = 30
CHART_STEP = Decimal("0.0001")


def _chart(
    prices: dict[str, list[tuple[datetime, Decimal]]], condition_id: str
) -> tuple[dict, list]:
    """The Chart.js spec of `charts.js` and the same numbers as table rows (hour, prices).

    A point links to the market's trades of its hour.
    """
    hours = sorted({h for series in prices.values() for h, _ in series})
    by_outcome = {name: dict(series) for name, series in prices.items()}
    labels = [h.strftime("%Y-%m-%d %H:00") for h in hours]

    def cell(name: str, h: datetime) -> str | None:
        price = by_outcome[name].get(h)
        return None if price is None else str(price.quantize(CHART_STEP))

    spec = {
        "type": "line",
        "labels": labels,
        "datasets": [
            {"label": name, "data": [cell(name, h) for h in hours], "spanGaps": True}
            for name in by_outcome
        ],
        "links": [trades_of_hour_url(h, market=condition_id) for h in hours],
        "x_title": "Hour (UTC)",
        "y_title": "Average trade price",
    }
    rows = [
        (label, [cell(name, h) for name in by_outcome])
        for label, h in zip(labels, hours, strict=True)
    ]
    return spec, rows


@router.get("/markets/{condition_id}")
def market_page(request: Request, conn: Conn, condition_id: str):
    market = get_market(conn, condition_id)
    if market is None:
        raise HTTPException(status_code=404)
    # The chart ends at the market's last trade, so a market that stopped trading long ago
    # still shows its last month; the window stays bounded either way.
    chart_end = market.last_trade_ts or datetime.now(UTC)
    prices = market_hourly_prices(conn, market.id, days=CHART_DAYS, now=chart_end)
    spec, chart_rows = _chart(prices, market.condition_id)
    context = {
        "m": market,
        "chart": spec,
        "chart_rows": chart_rows,
        "chart_outcomes": list(prices),
        "chart_days": CHART_DAYS,
        "chart_max_trades": HOURLY_PRICE_MAX_TRADES,
        "chart_end": chart_end,
        "positions": market_top_positions(conn, market.id),
        "signals": market_signals(conn, market.id),
        "trades_url": "/trades?" + urlencode({"market": market.condition_id}),
        "polymarket_url": (
            f"https://polymarket.com/event/{quote(market.event_slug, safe='')}"
            if market.event_slug
            else None
        ),
    }
    return templates.TemplateResponse(request, "market.html", context)
