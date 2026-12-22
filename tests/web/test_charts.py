from datetime import UTC, date, datetime
from decimal import Decimal

from polscan.web.charts import DETECTOR_SLOTS, number_text, trades_of_day_url, trades_of_hour_url
from polscan.web.queries.signals import DETECTOR_LABELS


def test_number_text_never_uses_an_exponent():
    assert number_text(Decimal("1E+2")) == "100"
    assert number_text(Decimal("0.0000001")) == "0.0000001"
    assert number_text(Decimal("150")) == "150"


def test_every_detector_has_its_own_colour_slot():
    assert set(DETECTOR_SLOTS) == set(DETECTOR_LABELS)
    assert sorted(DETECTOR_SLOTS.values()) == [1, 2, 3, 4]


def test_trade_links_cover_one_day_or_one_hour():
    assert trades_of_day_url(date(2026, 12, 17)) == (
        "/trades?ts_from=2026-12-17T00%3A00%3A00&ts_to=2026-12-17T23%3A59%3A59"
    )
    hour = datetime(2026, 12, 17, 9, 33, 20, tzinfo=UTC)
    assert trades_of_hour_url(hour) == (
        "/trades?ts_from=2026-12-17T09%3A00%3A00&ts_to=2026-12-17T09%3A59%3A59"
    )
    assert trades_of_hour_url(hour, market="0xab").startswith("/trades?market=0xab&ts_from=")


def test_the_trade_explorer_accepts_the_links(client):
    assert client.get(trades_of_day_url(date(2026, 12, 17))).status_code == 200
    hour = datetime(2026, 12, 17, 9, tzinfo=UTC)
    assert client.get(trades_of_hour_url(hour, wallet="0x" + "11" * 20)).status_code == 200
