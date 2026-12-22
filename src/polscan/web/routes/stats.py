"""Statistics page: volume by tag, per day and per market, and signals by tag."""

from datetime import UTC, datetime
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Query, Request

from polscan.web.app import templates
from polscan.web.charts import DETECTOR_SLOTS, number_text, trades_of_day_url
from polscan.web.deps import Conn, WindowDays
from polscan.web.queries.signals import DETECTOR_LABELS
from polscan.web.queries.stats import (
    DEFAULT_WINDOW,
    HIDDEN_TAGS_NOTE,
    WINDOWS,
    TagSignals,
    TagVolume,
    first_day,
    signals_by_tag,
    tag_volume_per_day,
    top_markets,
    totals,
    volume_by_tag,
    volume_per_day,
)

router = APIRouter()

CHART_TAGS = 15
LINE_TAGS = 5
TOP_MARKETS = 20
VOLUME_TITLE = "Volume (shares matched)"


def markets_url(days: int, tag: str | None = None) -> str:
    params = {"tag": tag, "days": days} if tag else {"days": days}
    return "/markets?" + urlencode(params)


def _by_tag_chart(rows: list[TagVolume], days: int) -> dict:
    return {
        "type": "bar",
        "horizontal": True,
        "labels": [r.label for r in rows],
        "datasets": [{"label": "Volume", "data": [number_text(r.volume) for r in rows]}],
        "links": [markets_url(days, r.slug) for r in rows],
        "x_title": VOLUME_TITLE,
        "y_title": "",
    }


def _per_day_chart(per_day: list) -> dict:
    return {
        "type": "bar",
        "labels": [day.isoformat() for day, _, _ in per_day],
        "datasets": [{"label": "Volume", "data": [number_text(v) for _, v, _ in per_day]}],
        "links": [trades_of_day_url(day) for day, _, _ in per_day],
        "x_title": "Day (UTC)",
        "y_title": VOLUME_TITLE,
    }


def _tag_lines_chart(rows: list[TagVolume], series: dict, days: int) -> dict:
    labels = [day.isoformat() for day, _ in next(iter(series.values()), [])]
    return {
        "type": "line",
        "labels": labels,
        "datasets": [
            {
                "label": r.label,
                "data": [number_text(v) for _, v in series[r.tag_id]],
                "links": [markets_url(days, r.slug)] * len(labels),
            }
            for r in rows
        ],
        "x_title": "Day (UTC)",
        "y_title": VOLUME_TITLE,
    }


def _signals_chart(rows: list[TagSignals], date_from: str) -> dict:
    def link(row: TagSignals, detector: str) -> str:
        return "/signals?" + urlencode(
            {"tag": row.slug, "detector": detector, "date_from": date_from}
        )

    present = [d for d in DETECTOR_LABELS if any(d in r.by_detector for r in rows)]
    return {
        "type": "bar",
        "horizontal": True,
        "stacked": True,
        "labels": [r.label for r in rows],
        "datasets": [
            {
                "label": DETECTOR_LABELS[d],
                "slot": DETECTOR_SLOTS[d],
                "data": [r.by_detector.get(d, 0) for r in rows],
                "links": [link(r, d) for r in rows],
            }
            for d in present
        ],
        "x_title": "Signals created",
        "y_title": "",
    }


@router.get("/stats")
def stats_page(
    request: Request,
    conn: Conn,
    days: Annotated[WindowDays, Query()] = DEFAULT_WINDOW,
):
    now = datetime.now(UTC)
    by_tag = volume_by_tag(conn, days, now=now)
    line_tags = by_tag[:LINE_TAGS]
    series = tag_volume_per_day(conn, [r.tag_id for r in line_tags], days, now=now)
    by_signal = signals_by_tag(conn, days, now=now)
    date_from = first_day(days, now).isoformat()
    context = {
        "days": days,
        "windows": WINDOWS,
        "date_from": date_from,
        "totals": totals(conn, days, now=now),
        "by_tag": by_tag,
        "by_tag_chart": _by_tag_chart(by_tag[:CHART_TAGS], days),
        "chart_tags": min(CHART_TAGS, len(by_tag)),
        "per_day_chart": _per_day_chart(volume_per_day(conn, days, now=now)),
        "tag_lines_chart": _tag_lines_chart(line_tags, series, days),
        "by_signal": by_signal,
        "signals_chart": _signals_chart(by_signal, date_from),
        "markets": top_markets(conn, days, now=now, limit=TOP_MARKETS),
        "hidden_tags": HIDDEN_TAGS_NOTE,
        "markets_url": markets_url,
        "stats_url": lambda d: f"/stats?days={d}",
    }
    return templates.TemplateResponse(request, "stats.html", context)
