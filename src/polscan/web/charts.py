"""Helpers for the chart specifications that `static/charts.js` renders.

A specification is the JSON next to a `<canvas data-chart="ID">`:
`{"type", "labels", "datasets", "x_title", "y_title"}` plus the optional keys `horizontal`
(bars run left to right), `stacked` and `links`. `links` holds one URL per label; a dataset
may carry its own `links`, which win. A click on a bar or point opens its URL. A dataset's
`slot` (1 to 5) picks its colour; without it the position of the dataset does.
"""

from datetime import date, datetime, time
from decimal import Decimal
from urllib.parse import urlencode

# One fixed colour per detector, so a detector keeps its colour on every chart.
DETECTOR_SLOTS = {"insider": 1, "skill": 2, "wash_self": 3, "wash_pair": 4}


def number_text(value: Decimal) -> str:
    """A Decimal as plain digits (never `1E+2`), the form chart data uses."""
    return format(value, "f")


def trades_of_day_url(day: date, **filters: str) -> str:
    """The trade explorer for one UTC day, with further filters."""
    return "/trades?" + urlencode(
        {
            **filters,
            "ts_from": datetime.combine(day, time(0)).isoformat(),
            "ts_to": datetime.combine(day, time(23, 59, 59)).isoformat(),
        }
    )


def trades_of_hour_url(hour: datetime, **filters: str) -> str:
    """The trade explorer for the hour that starts at `hour` (UTC), with further filters."""
    start = hour.replace(minute=0, second=0, microsecond=0, tzinfo=None)
    return "/trades?" + urlencode(
        {
            **filters,
            "ts_from": start.isoformat(),
            "ts_to": start.replace(minute=59, second=59).isoformat(),
        }
    )
