"""Dashboard: detection funnel, ingest health, signals per day and by type, top wallets, jobs.

Every chart links to the page that lists what a bar stands for.
"""

from datetime import UTC, date, datetime, timedelta
from urllib.parse import urlencode

from fastapi import APIRouter, Request

from polscan.web.app import templates
from polscan.web.charts import DETECTOR_SLOTS, trades_of_hour_url
from polscan.web.deps import Conn
from polscan.web.formatting import short_addr
from polscan.web.queries.dashboard import (
    SEVERITIES,
    TopWallet,
    funnel,
    ingest_health,
    job_status,
    open_signals_by_detector,
    signals_per_day,
    top_wallets,
)
from polscan.web.queries.signals import DETECTOR_LABELS

router = APIRouter()

SIGNAL_DAYS = 30
# Funnel entries that have a filtered page: name -> (link, severity that colours the number).
FUNNEL_LINKS = {
    "Trades ingested (24 h)": ("/trades", None),
    **{
        f"Open signals: {s}": ("/signals?" + urlencode({"status": "open", "severity": s}), s)
        for s in SEVERITIES
    },
}


def _ingest_chart(rows_per_hour: list[tuple[datetime, int]]) -> dict:
    return {
        "type": "bar",
        # With the year, so that the table next to the chart sorts across a new year.
        "labels": [h.strftime("%Y-%m-%d %H:00") for h, _ in rows_per_hour],
        "datasets": [{"label": "Rows inserted", "data": [n for _, n in rows_per_hour]}],
        "links": [trades_of_hour_url(h) for h, _ in rows_per_hour],
        "x_title": "Hour (UTC)",
        "y_title": "Rows inserted",
    }


def _signals_chart(per_day: dict[str, list[tuple[date, int]]], days: list[date]) -> dict:
    def link(detector: str, day: date) -> str:
        d = day.isoformat()
        return "/signals?" + urlencode(
            {"detector": detector, "date_from": d, "date_to": d, "sort": "time"}
        )

    datasets = []
    for position, (detector, series) in enumerate(per_day.items()):
        dataset = {
            "label": DETECTOR_LABELS.get(detector, detector),
            "slot": DETECTOR_SLOTS.get(detector, position + 1),
            "data": [n for _, n in series],
        }
        if detector in DETECTOR_LABELS:  # the signal list filters by the known detectors only
            dataset["links"] = [link(detector, day) for day in days]
        datasets.append(dataset)
    return {
        "type": "bar",
        "stacked": True,
        "labels": [d.isoformat() for d in days],
        "datasets": datasets,
        "x_title": "Day created (UTC)",
        "y_title": "Signals",
    }


def _open_chart(counts: dict[str, dict[str, int]]) -> dict:
    """Open signals per detector (bars), stacked by severity."""
    detectors = [d for d in DETECTOR_LABELS if d in counts]

    def link(detector: str, severity: str) -> str:
        return "/signals?" + urlencode(
            {"detector": detector, "severity": severity, "status": "open"}
        )

    return {
        "type": "bar",
        "stacked": True,
        "labels": [DETECTOR_LABELS[d] for d in detectors],
        "datasets": [
            {
                "label": severity,
                "color_var": f"--{severity}",
                "data": [counts[d].get(severity, 0) for d in detectors],
                "links": [link(d, severity) for d in detectors],
            }
            for severity in SEVERITIES
        ],
        "x_title": "Type",
        "y_title": "Open signals",
    }


def _top_chart(top: list[TopWallet]) -> dict:
    return {
        "type": "bar",
        "horizontal": True,
        "value_max": 100,
        "labels": [t.name or short_addr(t.address) for t in top],
        "datasets": [{"label": "Highest open score", "data": [t.max_score for t in top]}],
        "links": [f"/wallets/{t.address}" for t in top],
        "x_title": "Highest open score",
        "y_title": "",
    }


@router.get("/")
def dashboard(request: Request, conn: Conn):
    now = datetime.now(UTC)
    health = ingest_health(conn, now)
    per_day = signals_per_day(conn, days=SIGNAL_DAYS, now=now)
    # The same days as every series of `signals_per_day`, also when there is none.
    days = [now.date() - timedelta(days=n) for n in range(SIGNAL_DAYS - 1, -1, -1)]
    top = top_wallets(conn)
    context = {
        "now": now,
        "health": health,
        "ingest_chart": _ingest_chart(health.rows_per_hour),
        "jobs": job_status(conn),
        "funnel": [
            (name, n, *FUNNEL_LINKS.get(name, (None, None))) for name, n in funnel(conn, now)
        ],
        "signals_chart": _signals_chart(per_day, days),
        "signal_days": SIGNAL_DAYS,
        "open_chart": _open_chart(open_signals_by_detector(conn)),
        "top": top,
        "top_chart": _top_chart(top),
    }
    return templates.TemplateResponse(request, "dashboard.html", context)
