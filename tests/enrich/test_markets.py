from decimal import Decimal

from enrich_fakes import FakeGamma, LockProbe, gm
from factories import add_market, add_tag
from helpers import C1, C2, C3, DAY, HOUR, MIN, NOW, all_rows, one

from polscan.enrich.markets import enrich_markets
from polscan.polymarket.http import ApiError
from polscan.polymarket.types import Tag


def test_fills_metadata_and_tags(conn):
    m = add_market(conn, condition_id=C1)
    gamma = FakeGamma([gm(C1, event_id=7, end_date=NOW + DAY)], {7: [Tag(1, "Sports", "sports")]})
    assert enrich_markets(conn, gamma, NOW) == (1, 0)
    row = one(conn, "SELECT event_id, end_date, meta_fetched_at FROM markets WHERE id = :m", m=m)
    assert row == (7, NOW + DAY, NOW)
    assert all_rows(conn, "SELECT t.slug FROM market_tags mt JOIN tags t ON t.id = mt.tag_id") == [
        ("sports",)
    ]


def test_stores_every_gamma_field(conn):
    m = add_market(conn, condition_id=C1, title="From feed")
    market = gm(
        C1,
        gamma_market_id=42,
        title="Will it rain?",
        slug="will-it-rain",
        start_date=NOW - DAY,
        end_date=NOW + DAY,
        closed=True,
        closed_time=NOW - MIN,
        neg_risk=True,
        volume_usd=Decimal("123.45"),
        liquidity_usd=Decimal("6.7"),
        resolution_status="resolved",
        event_id=9,
        event_slug="rain",
    )
    enrich_markets(conn, FakeGamma([market], {}), NOW)
    row = one(
        conn,
        "SELECT gamma_market_id, title, slug, start_date, end_date, closed, closed_time, neg_risk,"
        " volume_usd, liquidity_usd, resolution_status, event_id, event_slug FROM markets"
        " WHERE id = :m",
        m=m,
    )
    assert row == (
        42,
        "Will it rain?",
        "will-it-rain",
        NOW - DAY,
        NOW + DAY,
        True,
        NOW - MIN,
        True,
        Decimal("123.45"),
        Decimal("6.7"),
        "resolved",
        9,
        "rain",
    )


def test_market_tags_are_replaced_and_tags_upserted(conn):
    m = add_market(conn, condition_id=C1)
    add_tag(conn, m, id=1, label="Old", slug="old")
    add_tag(conn, m, id=2, label="Gone", slug="gone")
    gamma = FakeGamma([gm(C1, event_id=7)], {7: [Tag(1, "Sports", "sports"), Tag(3, "NBA", "nba")]})
    enrich_markets(conn, gamma, NOW)
    assert all_rows(conn, "SELECT tag_id FROM market_tags ORDER BY 1") == [(1,), (3,)]
    assert one(conn, "SELECT label, slug FROM tags WHERE id = 1") == ("Sports", "sports")


def test_tag_shared_by_two_events_in_one_batch(conn):
    add_market(conn, condition_id=C1)
    add_market(conn, condition_id=C2)
    tag = Tag(1, "Sports", "sports")
    gamma = FakeGamma([gm(C1, event_id=7), gm(C2, event_id=8)], {7: [tag], 8: [tag]})
    assert enrich_markets(conn, gamma, NOW) == (2, 0)
    assert one(conn, "SELECT count(*) FROM market_tags") == (2,)
    assert gamma.tag_calls == [[7, 8]]


def test_market_unknown_to_gamma_is_marked_and_not_retried_for_a_day(conn):
    add_market(conn, condition_id=C1, title="From feed", last_trade_ts=NOW)
    gamma = FakeGamma([], {})
    assert enrich_markets(conn, gamma, NOW) == (0, 0)
    assert enrich_markets(conn, gamma, NOW + HOUR) == (0, 0) and len(gamma.market_calls) == 1
    enrich_markets(conn, gamma, NOW + 25 * HOUR)
    assert len(gamma.market_calls) == 2
    assert one(conn, "SELECT title FROM markets") == ("From feed",)


def test_unknown_market_not_traded_for_30_days_is_not_asked_again(conn):
    # Combo markets are never listed by Gamma and there are thousands of new ones a day.
    add_market(conn, condition_id=C1, meta_fetched_at=NOW - 25 * HOUR, last_trade_ts=NOW - 31 * DAY)
    add_market(conn, condition_id=C2, meta_fetched_at=NOW - 25 * HOUR, last_trade_ts=NOW - 29 * DAY)
    add_market(
        conn,
        condition_id=C3,
        meta_fetched_at=NOW - 25 * HOUR,
        last_trade_ts=NOW,
        resolved_at=NOW - HOUR,
    )
    gamma = FakeGamma([], {})
    enrich_markets(conn, gamma, NOW)
    assert gamma.market_calls == [[C2, C3]]


def test_unresolved_market_metadata_is_refreshed_daily(conn):
    add_market(
        conn, condition_id=C1, gamma_market_id=5, meta_fetched_at=NOW - 25 * HOUR, last_trade_ts=NOW
    )
    add_market(
        conn,
        condition_id=C2,
        gamma_market_id=6,
        meta_fetched_at=NOW - 25 * HOUR,
        last_trade_ts=NOW,
        resolved_at=NOW - HOUR,
    )
    gamma = FakeGamma([gm(C1, closed_time=NOW - MIN)], {})
    enrich_markets(conn, gamma, NOW)
    assert gamma.market_calls == [[C1]]


def test_refresh_skips_markets_not_traded_for_30_days_and_fresh_ones(conn):
    add_market(
        conn,
        condition_id=C1,
        gamma_market_id=5,
        meta_fetched_at=NOW - 25 * HOUR,
        last_trade_ts=NOW - 31 * DAY,
    )
    add_market(
        conn, condition_id=C2, gamma_market_id=6, meta_fetched_at=NOW - 23 * HOUR, last_trade_ts=NOW
    )
    gamma = FakeGamma([], {})
    assert enrich_markets(conn, gamma, NOW) == (0, 0)
    assert gamma.market_calls == []


def test_limit_and_order(conn):
    add_market(conn, condition_id=C1, gamma_market_id=5, meta_fetched_at=NOW - 25 * HOUR)
    add_market(conn, condition_id=C2)
    add_market(conn, condition_id=C3)
    gamma = FakeGamma([], {})
    enrich_markets(conn, gamma, NOW, limit=2)
    assert gamma.market_calls == [[C2, C3]]


class _FailingGamma(FakeGamma):
    """Fails every request that contains `bad`."""

    def __init__(self, bad: str, *args) -> None:
        super().__init__(*args)
        self.bad = bad

    def get_markets(self, condition_ids):
        result = super().get_markets(condition_ids)
        if self.bad in condition_ids:
            raise ApiError(500, None, "boom")
        return result


def test_failing_batch_is_counted_and_marked_and_the_other_batches_are_stored(conn, caplog):
    bad = "0x" + "0" * 64
    add_market(conn, condition_id=bad)  # lowest id: the first batch of 90 fails
    good = ["0x" + f"{n:064x}" for n in range(1, 91)]
    for c in good:
        add_market(conn, condition_id=c)
    gamma = _FailingGamma(bad, [gm(c) for c in good], {})
    assert enrich_markets(conn, gamma, NOW) == (1, 1)
    assert len(gamma.market_calls) == 2
    assert one(conn, "SELECT count(*) FROM markets WHERE gamma_market_id IS NOT NULL") == (1,)
    assert one(conn, "SELECT count(*) FROM markets WHERE meta_fetched_at = :now", now=NOW) == (91,)
    assert "boom" in caplog.text
    # The next cycle does not ask for the failed batch again.
    assert enrich_markets(conn, gamma, NOW + MIN) == (0, 0)
    assert len(gamma.market_calls) == 2


def test_batch_whose_write_fails_is_rolled_back_counted_and_marked(conn, caplog):
    m1 = add_market(conn, condition_id=C1, title="From feed")
    add_market(conn, condition_id=C2)
    # A tag id outside INTEGER: the insert into `tags` fails after nothing else was written,
    # and the same batch would fail again on every later attempt.
    gamma = FakeGamma([gm(C1, event_id=7), gm(C2)], {7: [Tag(2**40, "Huge", "huge")]})
    assert enrich_markets(conn, gamma, NOW) == (0, 1)
    assert one(conn, "SELECT title, gamma_market_id FROM markets WHERE id = :m", m=m1) == (
        "From feed",
        None,
    )
    assert one(conn, "SELECT count(*) FROM markets WHERE meta_fetched_at = :now", now=NOW) == (2,)
    assert "market metadata" in caplog.text


def test_no_row_lock_is_held_while_a_request_is_in_flight(engine, clean_db):
    conditions = ["0x" + f"{n:064x}" for n in range(1, 92)]  # two batches
    for c in conditions:
        add_market(engine, condition_id=c)
    gamma = FakeGamma([gm(c, event_id=7) for c in conditions], {7: [Tag(1, "Sports", "sports")]})
    gamma.on_request = probe = LockProbe(engine)
    with engine.begin() as conn:
        result = enrich_markets(conn, gamma, NOW)
    assert probe.calls == 4  # two market requests, two tag requests
    assert probe.blocked == []
    assert result == (91, 0)
