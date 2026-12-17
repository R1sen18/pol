from datetime import date

from sqlalchemy import text

from polscan.config import Settings
from polscan.db import get_engine


def test_sessions_use_utc_whatever_the_default_time_zone(monkeypatch):
    # libpq sends PGTZ as the session default, like a server configured with a local time zone.
    monkeypatch.setenv("PGTZ", "America/New_York")
    eng = get_engine(Settings().test_database_url)
    try:
        with eng.connect() as c:
            assert c.execute(text("SHOW TIME ZONE")).scalar_one() == "UTC"
            ts, day = c.execute(
                text(
                    "SELECT x, CAST(x AS date) "
                    "FROM (SELECT TIMESTAMPTZ '2027-01-01 00:30:00+00' AS x) AS t"
                )
            ).one()
            assert (ts.date(), day) == (date(2027, 1, 1), date(2027, 1, 1))
            c.rollback()
            assert c.execute(text("SHOW TIME ZONE")).scalar_one() == "UTC"
    finally:
        eng.dispose()
