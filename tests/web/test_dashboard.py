import json
import re
from datetime import UTC, datetime, timedelta

from factories import add_job_run, add_signal, add_wallet
from helpers import DAY, HOUR, MIN, NOW, W1, W2, W3

from polscan.web.queries.dashboard import (
    JOBS,
    funnel,
    ingest_health,
    job_status,
    open_signals_by_detector,
    signals_per_day,
    top_wallets,
)

DISCLAIMER = "Signals are statistical indicators for manual review, not evidence of wrongdoing."


def chart_spec(body: str, chart_id: str) -> dict:
    match = re.search(
        rf'<script type="application/json" id="{chart_id}">(.*?)</script>', body, re.S
    )
    assert match, f"no chart JSON {chart_id}"
    return json.loads(match.group(1))


def test_empty_database_dashboard(client):
    r = client.get("/")
    assert r.status_code == 200
    body = r.text
    assert "No ingest run recorded yet" in body and "never" in body
    assert DISCLAIMER in body
    assert "No open signals." in body


def test_ingest_health_numbers(conn):
    add_job_run(
        conn,
        "ingest_live",
        started_at=NOW - 2 * MIN,
        ok=True,
        stats={"inserted": 500, "lag_seconds": 6, "mixed_tx": 1, "unpaired_tx": 4},
    )
    add_job_run(
        conn,
        "ingest_live",
        started_at=NOW - 90 * MIN,
        ok=True,
        stats={"inserted": 300, "lag_seconds": 9, "mixed_tx": 0, "unpaired_tx": 2},
    )
    h = ingest_health(conn, NOW)
    assert (h.lag_seconds, h.mixed_tx_24h, h.unpaired_tx_24h, h.stale) == (6, 1, 6, False)
    assert sum(n for _, n in h.rows_per_hour) == 800
    assert h.last_ok_at == NOW - 2 * MIN


def test_ingest_health_window_and_failed_runs(conn):
    # Older than 24 hours: not counted. A newer failed run does not set lag or last_ok_at.
    add_job_run(conn, "ingest_live", started_at=NOW - 25 * HOUR, stats={"inserted": 7})
    add_job_run(conn, "ingest_live", started_at=NOW - 3 * MIN, stats={"lag_seconds": 4})
    add_job_run(conn, "ingest_live", started_at=NOW - MIN, ok=False, error="boom", stats={})
    # The backfill writes one row per command; it is not part of the live ingest chart.
    add_job_run(conn, "ingest_backfill", started_at=NOW - HOUR, stats={"inserted": 10_000})
    h = ingest_health(conn, NOW)
    assert (h.last_ok_at, h.lag_seconds, h.stale) == (NOW - 3 * MIN, 4, False)
    assert sum(n for _, n in h.rows_per_hour) == 0
    hours = [t for t, _ in h.rows_per_hour]
    assert hours == sorted(hours) and len(hours) == 25
    assert hours[-1] == NOW.replace(minute=0, second=0, microsecond=0)


def test_ingest_health_empty(conn):
    h = ingest_health(conn, NOW)
    assert (h.last_ok_at, h.lag_seconds, h.mixed_tx_24h, h.unpaired_tx_24h) == (None, None, 0, 0)
    assert h.stale is True


def test_stale_ingest_is_flagged(client, conn):
    add_job_run(
        conn,
        "ingest_live",
        started_at=NOW - 20 * MIN,
        ok=True,
        stats={"inserted": 1, "lag_seconds": 5},
    )
    assert ingest_health(conn, NOW).stale is True


def test_stale_warning_on_page(client, conn):
    # The page uses the wall clock; a run at NOW (in the past of any later clock) is old.
    add_job_run(conn, "ingest_live", started_at=NOW - DAY, stats={"lag_seconds": 5})
    body = client.get("/").text
    assert "No successful live ingest run in the last 5 minutes" in body


def test_funnel_counts(conn):
    # 2 open high, 1 open low, 1 dismissed, 1 escalated
    w = add_wallet(conn)
    add_signal(conn, w, severity="high", status="new")
    add_signal(conn, w, severity="high", status="watching")
    add_signal(conn, w, severity="low", status="new")
    add_signal(conn, w, severity="medium", status="dismissed")
    add_signal(conn, w, severity="high", status="escalated")
    f = dict(funnel(conn, NOW))
    assert (
        f["Open signals: high"],
        f["Open signals: low"],
        f["Open signals: medium"],
        f["Signals reviewed"],
    ) == (2, 1, 0, 2)


def test_funnel_order_and_24h_sums(conn):
    add_job_run(conn, "ingest_live", started_at=NOW - HOUR, stats={"inserted": 40})
    add_job_run(conn, "ingest_backfill", started_at=NOW - 2 * HOUR, stats={"inserted": 60})
    add_job_run(conn, "ingest_live", started_at=NOW - 2 * DAY, stats={"inserted": 1000})
    add_job_run(conn, "detect_insider", started_at=NOW - HOUR, stats={"evaluated": 12})
    add_job_run(conn, "detect_insider", started_at=NOW - 30 * MIN, stats={"evaluated": 3})
    add_job_run(conn, "detect_skill", started_at=NOW - HOUR, stats={"evaluated": 99})
    add_wallet(conn, last_trade_ts=NOW - HOUR)
    add_wallet(conn, last_trade_ts=NOW - 23 * HOUR)
    add_wallet(conn, last_trade_ts=NOW - 2 * DAY)
    add_wallet(conn)
    f = funnel(conn, NOW)
    assert [name for name, _ in f] == [
        "Trades ingested (24 h)",
        "Wallets active (24 h)",
        "Positions evaluated (24 h)",
        "Open signals: low",
        "Open signals: medium",
        "Open signals: high",
        "Signals reviewed",
    ]
    d = dict(f)
    assert (
        d["Trades ingested (24 h)"],
        d["Wallets active (24 h)"],
        d["Positions evaluated (24 h)"],
    ) == (100, 2, 15)


def test_job_status_lists_every_job(conn):
    add_job_run(conn, "detect_wash", started_at=NOW - 2 * HOUR, ok=True)
    add_job_run(conn, "detect_wash", started_at=NOW - HOUR, ok=False, error="timeout")
    jobs = {j.job: j for j in job_status(conn)}
    assert list(jobs) == list(JOBS)
    assert (jobs["detect_wash"].last_started_at, jobs["detect_wash"].ok) == (NOW - HOUR, False)
    assert jobs["detect_wash"].error == "timeout"
    assert jobs["ingest_live"].last_started_at is None and jobs["ingest_live"].ok is None


def test_failed_job_shows_error_text(client, conn):
    add_job_run(
        conn,
        "enrich_markets",
        started_at=NOW - HOUR,
        ok=False,
        error="<script>alert(1)</script> gamma answered 503",
    )
    body = client.get("/").text
    assert "&lt;script&gt;alert(1)&lt;/script&gt; gamma answered 503" in body
    assert "<script>alert(1)</script>" not in body
    assert "failed" in body


def test_signals_per_day(conn):
    w = add_wallet(conn)
    add_signal(conn, w, detector="insider", created_at=NOW)
    add_signal(conn, w, detector="insider", created_at=NOW - HOUR)
    add_signal(conn, w, detector="wash_pair", created_at=NOW - 2 * DAY)
    add_signal(conn, w, detector="skill", created_at=NOW - 40 * DAY)
    per = signals_per_day(conn, days=30, now=NOW)
    assert set(per) == {"insider", "wash_pair"}
    today = NOW.date()
    for series in per.values():
        assert [d for d, _ in series] == [today - timedelta(days=n) for n in range(29, -1, -1)]
    insider = dict(per["insider"])
    assert insider[today] == 2 and sum(insider.values()) == 2
    assert dict(per["wash_pair"])[today - timedelta(days=2)] == 1


def test_top_wallets_ignore_reviewed_signals(conn):
    a = add_wallet(conn, address=W1, name="alice")
    b = add_wallet(conn, address=W2)
    c = add_wallet(conn, address=W3)
    add_signal(conn, a, score=80, status="new")
    add_signal(conn, a, score=40, status="watching")
    add_signal(conn, b, score=80, status="new")
    add_signal(conn, c, score=99, status="dismissed")
    add_signal(conn, c, score=95, status="escalated")
    top = top_wallets(conn)
    assert [(t.address, t.name, t.max_score, t.open_signals) for t in top] == [
        (W1, "alice", 80, 2),
        (W2, None, 80, 1),
    ]


def test_top_wallets_count_both_wallets_of_a_pair(conn):
    a = add_wallet(conn, address=W1)
    b = add_wallet(conn, address=W2)
    add_signal(conn, a, detector="wash_pair", related_wallet_id=b, score=70)
    add_signal(conn, a, detector="wash_self", related_wallet_id=a, score=60)
    top = {t.address: (t.max_score, t.open_signals) for t in top_wallets(conn)}
    assert top == {W1: (70, 2), W2: (70, 1)}


def test_dashboard_has_both_charts(client, conn):
    body = client.get("/").text
    assert 'data-chart="ingest-rows-per-hour"' in body and 'data-chart="signals-per-day"' in body


def test_dashboard_sections_with_data(client, conn):
    w = add_wallet(conn, address=W1, name="<b>bob</b>")
    add_signal(conn, w, detector="insider", score=88, severity="high")
    body = client.get("/").text
    assert f'href="/wallets/{W1}"' in body
    assert "&lt;b&gt;bob&lt;/b&gt;" in body and "<b>bob</b>" not in body
    spec = chart_spec(body, "signals-per-day")
    assert [d["label"] for d in spec["datasets"]] == ["Early large position"]
    assert sum(spec["datasets"][0]["data"]) == 1
    assert len(spec["labels"]) == 30
    ingest = chart_spec(body, "ingest-rows-per-hour")
    assert len(ingest["labels"]) == 25


def test_open_signals_by_detector_and_severity(conn):
    w = add_wallet(conn)
    add_signal(conn, w, detector="insider", severity="high")
    add_signal(conn, w, detector="insider", severity="high", status="watching")
    add_signal(conn, w, detector="insider", severity="low")
    add_signal(conn, w, detector="wash_pair", severity="medium")
    add_signal(conn, w, detector="skill", severity="high", status="dismissed")
    assert open_signals_by_detector(conn) == {
        "insider": {"high": 2, "low": 1},
        "wash_pair": {"medium": 1},
    }


def test_dashboard_charts_link_to_filtered_pages(client, conn):
    now = datetime.now(UTC)
    today = now.date().isoformat()
    w = add_wallet(conn, address=W1, name="bob")
    add_signal(conn, w, detector="insider", score=88, severity="high", created_at=now)
    add_signal(conn, w, detector="wash_self", score=40, severity="low", created_at=now)
    add_job_run(conn, "ingest_live", started_at=now, stats={"inserted": 7})
    body = client.get("/").text

    per_day = chart_spec(body, "signals-per-day")
    assert per_day["stacked"] is True
    insider, wash = per_day["datasets"]
    assert (insider["label"], insider["slot"]) == ("Early large position", 1)
    assert (wash["label"], wash["slot"]) == ("Self trade", 3)
    assert insider["links"][-1] == (
        f"/signals?detector=insider&date_from={today}&date_to={today}&sort=time"
    )

    ingest = chart_spec(body, "ingest-rows-per-hour")
    hour = now.strftime("%Y-%m-%dT%H")
    assert ingest["links"][-1] == f"/trades?ts_from={hour}%3A00%3A00&ts_to={hour}%3A59%3A59"

    top = chart_spec(body, "top-wallets")
    assert top["horizontal"] is True and top["value_max"] == 100
    assert top["labels"] == ["bob"] and top["datasets"][0]["data"] == [88]
    assert top["links"] == [f"/wallets/{W1}"]

    by_type = chart_spec(body, "open-signals-by-type")
    assert by_type["labels"] == ["Early large position", "Self trade"]
    assert [(d["label"], d["color_var"], d["data"]) for d in by_type["datasets"]] == [
        ("low", "--low", [0, 1]),
        ("medium", "--medium", [0, 0]),
        ("high", "--high", [1, 0]),
    ]
    assert by_type["datasets"][2]["links"][0] == (
        "/signals?detector=insider&severity=high&status=open"
    )

    # The funnel numbers that have a filtered page link to it.
    assert 'href="/signals?status=open&amp;severity=high"' in body
    assert 'href="/trades"' in body


def test_dashboard_without_open_signals_has_no_wallet_chart(client):
    body = client.get("/").text
    assert 'data-chart="top-wallets"' not in body
    assert 'data-chart="open-signals-by-type"' not in body
