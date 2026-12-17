from decimal import Decimal

from enrich_fakes import FakeDataApi, LockProbe, ti
from factories import add_market, add_token
from helpers import C1, C2, C3, DAY, HOUR, MIN, NOW, SEC, all_rows, one

from polscan.enrich.resolutions import enrich_resolutions
from polscan.polymarket.http import ApiError
from polscan.polymarket.types import ResolutionInfo


def test_marks_token_resolved_once(conn):
    m = add_market(conn, condition_id=C1, end_date=NOW - HOUR, last_trade_ts=NOW - HOUR)
    t = add_token(conn, m, token_id=11)
    api = FakeDataApi(
        tokens=[ti("11", C1, resolved=True, final_price=Decimal("1"))],
        resolutions=[ResolutionInfo(C1, "resolved", NOW - 60 * SEC)],
    )
    assert enrich_resolutions(conn, api, NOW) == (1, 0)
    assert one(
        conn, "SELECT resolved, final_price, resolved_recorded_at FROM tokens WHERE id = :t", t=t
    ) == (True, Decimal("1"), NOW)
    assert one(conn, "SELECT resolved_at FROM markets") == (NOW - 60 * SEC,)
    assert one(conn, "SELECT resolution_status, resolution_checked_at FROM markets") == (
        "resolved",
        NOW,
    )
    assert api.resolution_calls == [[C1]]
    assert enrich_resolutions(conn, api, NOW + HOUR) == (0, 0)


def test_recheck_intervals(conn):
    near = add_market(
        conn,
        condition_id=C1,
        end_date=NOW + HOUR,
        last_trade_ts=NOW,
        resolution_checked_at=NOW - 11 * MIN,
    )
    far = add_market(
        conn,
        condition_id=C2,
        end_date=NOW + 9 * DAY,
        last_trade_ts=NOW,
        resolution_checked_at=NOW - 11 * MIN,
    )
    stale = add_market(conn, condition_id=C3, end_date=NOW - 90 * DAY, last_trade_ts=NOW - 40 * DAY)
    for market, token in ((near, 1), (far, 2), (stale, 3)):
        add_token(conn, market, token_id=token)
    api = FakeDataApi(tokens=[])
    enrich_resolutions(conn, api, NOW)
    assert api.token_calls == [["1"]]


def test_far_market_is_checked_after_six_hours_and_null_end_date_after_ten_minutes(conn):
    far = add_market(
        conn,
        condition_id=C1,
        end_date=NOW + 9 * DAY,
        last_trade_ts=NOW,
        resolution_checked_at=NOW - 6 * HOUR,
    )
    open_end = add_market(
        conn, condition_id=C2, last_trade_ts=NOW, resolution_checked_at=NOW - 10 * MIN
    )
    add_token(conn, far, token_id=1)
    add_token(conn, open_end, token_id=2)
    api = FakeDataApi(tokens=[])
    enrich_resolutions(conn, api, NOW)
    assert sorted(api.token_calls[0]) == ["1", "2"]
    assert all_rows(conn, "SELECT DISTINCT resolution_checked_at FROM markets") == [(NOW,)]


def test_oldest_check_first_and_limit(conn):
    a = add_market(conn, condition_id=C1, last_trade_ts=NOW, resolution_checked_at=NOW - HOUR)
    b = add_market(conn, condition_id=C2, last_trade_ts=NOW)
    c = add_market(conn, condition_id=C3, last_trade_ts=NOW, resolution_checked_at=NOW - 2 * HOUR)
    for market, token in ((a, 1), (b, 2), (c, 3)):
        add_token(conn, market, token_id=token)
    api = FakeDataApi(tokens=[])
    enrich_resolutions(conn, api, NOW, limit=2)
    assert api.token_calls == [["2", "3"]]


def test_limit_does_not_split_a_market(conn):
    a = add_market(conn, condition_id=C1, last_trade_ts=NOW)
    b = add_market(conn, condition_id=C2, last_trade_ts=NOW)
    add_token(conn, a, token_id=1)
    add_token(conn, b, token_id=2, outcome_index=0)
    add_token(conn, b, token_id=3, outcome_index=1)
    api = FakeDataApi(tokens=[])
    enrich_resolutions(conn, api, NOW, limit=2)
    assert api.token_calls == [["1"]]
    assert one(conn, "SELECT resolution_checked_at FROM markets WHERE id = :b", b=b) == (None,)


def test_combo_market_is_never_polled(conn):
    combo = add_market(conn, condition_id="0x" + "ab" * 31, last_trade_ts=NOW)
    add_token(conn, combo, token_id=1)
    api = FakeDataApi(tokens=[])
    assert enrich_resolutions(conn, api, NOW) == (0, 0)
    assert api.token_calls == []


def test_resolved_at_falls_back_to_closed_time_then_now(conn):
    m1 = add_market(conn, condition_id=C1, last_trade_ts=NOW, closed_time=NOW - 5 * MIN)
    m2 = add_market(conn, condition_id=C2, last_trade_ts=NOW)
    add_token(conn, m1, token_id=1)
    add_token(conn, m2, token_id=2)
    api = FakeDataApi(
        tokens=[
            ti("1", C1, resolved=True, final_price=Decimal("0")),
            ti("2", C2, resolved=True, final_price=Decimal("1")),
        ],
        resolutions=[ResolutionInfo(C1, "resolved", None)],
    )
    assert enrich_resolutions(conn, api, NOW) == (2, 0)
    assert all_rows(conn, "SELECT condition_id, resolved_at FROM markets ORDER BY id") == [
        (C1, NOW - 5 * MIN),
        (C2, NOW),
    ]


def test_token_reported_resolved_without_final_price_stays_unresolved_and_due(conn):
    m = add_market(conn, condition_id=C1, end_date=NOW - HOUR, last_trade_ts=NOW)
    t = add_token(conn, m, token_id=11)
    api = FakeDataApi(
        tokens=[ti("11", C1, resolved=True, final_price=None)],
        resolutions=[ResolutionInfo(C1, "resolved", NOW - MIN)],
    )
    assert enrich_resolutions(conn, api, NOW) == (0, 0)
    assert one(
        conn, "SELECT resolved, final_price, resolved_recorded_at FROM tokens WHERE id = :t", t=t
    ) == (False, None, None)
    assert one(conn, "SELECT resolved_at FROM markets") == (None,)
    api.tokens = [ti("11", C1, resolved=True, final_price=Decimal("1"))]
    assert enrich_resolutions(conn, api, NOW + 11 * MIN) == (1, 0)
    assert len(api.token_calls) == 2
    assert one(conn, "SELECT resolved, final_price FROM tokens WHERE id = :t", t=t) == (
        True,
        Decimal("1"),
    )
    assert one(conn, "SELECT resolved_at FROM markets") == (NOW - MIN,)


def test_fallback_time_does_not_replace_a_stored_resolved_at(conn):
    m = add_market(
        conn,
        condition_id=C1,
        last_trade_ts=NOW,
        resolved_at=NOW - DAY,
        resolution_status="resolved",
        closed_time=NOW - HOUR,
    )
    add_token(conn, m, token_id=1, resolved=True, final_price=Decimal("1"))
    add_token(conn, m, token_id=2, outcome_index=1)
    api = FakeDataApi(tokens=[ti("2", C1, resolved=True, final_price=Decimal("0"))], resolutions=[])
    assert enrich_resolutions(conn, api, NOW) == (1, 0)
    assert api.token_calls == [["2"]]
    assert one(conn, "SELECT resolved_at, resolution_status FROM markets") == (
        NOW - DAY,
        "resolved",
    )


def test_token_missing_from_answer_is_left_alone_and_market_marked_checked(conn):
    m = add_market(conn, condition_id=C1, last_trade_ts=NOW)
    t = add_token(conn, m, token_id=1)
    api = FakeDataApi(tokens=[])
    assert enrich_resolutions(conn, api, NOW) == (0, 0)
    assert one(conn, "SELECT resolved FROM tokens WHERE id = :t", t=t) == (False,)
    assert one(conn, "SELECT resolution_checked_at FROM markets") == (NOW,)
    assert api.resolution_calls == []


class _FailingDataApi(FakeDataApi):
    """Fails every token request that contains `bad`."""

    def __init__(self, bad: str, **kw) -> None:
        super().__init__(**kw)
        self.bad = bad

    def get_tokens(self, token_ids):
        result = super().get_tokens(token_ids)
        if self.bad in token_ids:
            raise ApiError(500, None, "boom")
        return result


def test_failing_batch_is_counted_and_marked_and_the_other_batches_are_stored(conn, caplog):
    # 51 single-token markets: two batches; the first (oldest ids) fails.
    conditions = ["0x" + f"{n:064x}" for n in range(1, 52)]
    for n, c in enumerate(conditions, start=1):
        add_token(conn, add_market(conn, condition_id=c, last_trade_ts=NOW), token_id=n)
    api = _FailingDataApi(
        "1",
        tokens=[
            ti(str(n), c, resolved=True, final_price=Decimal("1"))
            for n, c in enumerate(conditions, start=1)
        ],
    )
    assert enrich_resolutions(conn, api, NOW) == (1, 1)
    assert [len(call) for call in api.token_calls] == [50, 1]
    assert one(conn, "SELECT count(*) FROM tokens WHERE resolved") == (1,)
    assert one(
        conn, "SELECT count(*) FROM markets WHERE resolution_checked_at = :now", now=NOW
    ) == (51,)
    assert "boom" in caplog.text
    # The failed batch waits for its interval instead of being asked again at once.
    assert enrich_resolutions(conn, api, NOW + MIN) == (0, 0)
    assert len(api.token_calls) == 2


def test_failing_resolutions_request_leaves_the_batch_unresolved(conn, caplog):
    m = add_market(conn, condition_id=C1, last_trade_ts=NOW)
    add_token(conn, m, token_id=1)
    api = FakeDataApi(tokens=[ti("1", C1, resolved=True, final_price=Decimal("1"))])
    api.on_request = _fail_on_call(2)  # the tokens request works, the resolutions request fails
    assert enrich_resolutions(conn, api, NOW) == (0, 1)
    assert one(conn, "SELECT resolved, resolved_recorded_at FROM tokens") == (False, None)
    assert one(conn, "SELECT resolved_at, resolution_checked_at FROM markets") == (None, NOW)
    api.on_request = None
    assert enrich_resolutions(conn, api, NOW + 10 * MIN) == (1, 0)
    assert one(conn, "SELECT resolved_recorded_at FROM tokens") == (NOW + 10 * MIN,)


def _fail_on_call(n: int):
    calls = []

    def on_request() -> None:
        calls.append(1)
        if len(calls) == n:
            raise ApiError(500, None, "boom")

    return on_request


def test_resolved_recorded_at_is_set_once(conn):
    # The token is resolved in the database although the due query selected it (another
    # process got there first): its row, and the time it was recorded at, stay.
    m = add_market(conn, condition_id=C1, last_trade_ts=NOW)
    t = add_token(conn, m, token_id=1)
    api = FakeDataApi(tokens=[ti("1", C1, resolved=True, final_price=Decimal("0"))])

    def resolve_meanwhile() -> None:
        conn.exec_driver_sql(
            "UPDATE tokens SET resolved = true, final_price = 1, resolved_recorded_at = %s"
            " WHERE NOT resolved",
            (NOW - HOUR,),
        )

    api.on_request = resolve_meanwhile
    assert enrich_resolutions(conn, api, NOW) == (0, 0)
    assert one(conn, "SELECT final_price, resolved_recorded_at FROM tokens WHERE id = :t", t=t) == (
        Decimal("1"),
        NOW - HOUR,
    )
    assert one(conn, "SELECT resolved_at FROM markets") == (None,)


def test_no_row_lock_is_held_while_a_request_is_in_flight(engine, clean_db):
    conditions = ["0x" + f"{n:064x}" for n in range(1, 52)]  # 51 tokens: two batches
    for n, c in enumerate(conditions, start=1):
        add_token(engine, add_market(engine, condition_id=c, last_trade_ts=NOW), token_id=n)
    api = FakeDataApi(
        tokens=[
            ti(str(n), c, resolved=True, final_price=Decimal("1"))
            for n, c in enumerate(conditions, start=1)
        ],
        resolutions=[ResolutionInfo(c, "resolved", NOW - MIN) for c in conditions],
    )
    api.on_request = probe = LockProbe(engine)
    with engine.begin() as conn:
        result = enrich_resolutions(conn, api, NOW)
    assert probe.calls == 4  # two token requests, two resolution requests
    assert probe.blocked == []
    assert result == (51, 0)
