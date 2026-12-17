"""Dashboard: ingest health, job status, detection funnel, signals per day, top wallets."""

from datetime import UTC, date, datetime, timedelta

from fastapi import APIRouter, Request

from polscan.web.app import templates
from polscan.web.deps import Conn
from polscan.web.queries.dashboard import (
    funnel,
    ingest_health,
    job_status,
    signals_per_day,
    top_wallets,
)
from polscan.web.queries.signals import DETECTOR_LABELS

router = APIRouter()

SIGNAL_DAYS = 30


def _ingest_chart(rows_per_hour: list[tuple[datetime, int]]) -> dict:
    return {
        "type": "bar",
        "labels": [h.strftime("%m-%d %H:00") for h, _ in rows_per_hour],
        "datasets": [{"label": "Rows inserted", "data": [n for _, n in rows_per_hour]}],
        "x_title": "Hour (UTC)",
        "y_title": "Rows inserted",
    }


def _signals_chart(per_day: dict[str, list[tuple[date, int]]], days: list[date]) -> dict:
    return {
        "type": "bar",
        "labels": [d.isoformat() for d in days],
        "datasets": [
            {"label": DETECTOR_LABELS.get(detector, detector), "data": [n for _, n in series]}
            for detector, series in per_day.items()
        ],
        "x_title": "Day created (UTC)",
        "y_title": "Signals",
    }


@router.get("/")
def dashboard(request: Request, conn: Conn):
    now = datetime.now(UTC)
    health = ingest_health(conn, now)
    per_day = signals_per_day(conn, days=SIGNAL_DAYS, now=now)
    # The same days as every series of `signals_per_day`, also when there is none.
    days = [now.date() - timedelta(days=n) for n in range(SIGNAL_DAYS - 1, -1, -1)]
    context = {
        "now": now,
        "health": health,
        "ingest_chart": _ingest_chart(health.rows_per_hour),
        "jobs": job_status(conn),
        "funnel": funnel(conn, now),
        "signals_chart": _signals_chart(per_day, days),
        "signal_days": SIGNAL_DAYS,
        "top": top_wallets(conn),
    }
    return templates.TemplateResponse(request, "dashboard.html", context)
