"""Enrich passes and the enrich loop (spec section 7.2).

One pass runs the three enrich steps, each recorded as its own job. A step calls its
enrich function several times and commits what every call wrote, the "tried" marks of
failed batches included; only then it records the job as failed when the calls counted
failures. A step that raises (the database is down, an unexpected error) is rolled back,
recorded and logged; the next step runs all the same.
"""

import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy import Connection, Engine

from polscan.detect.config import DetectSettings
from polscan.enrich import EnrichResult
from polscan.enrich.markets import enrich_markets
from polscan.enrich.resolutions import enrich_resolutions
from polscan.enrich.wallets import enrich_wallets
from polscan.jobs import job_run
from polscan.polymarket.data_api import DataApi
from polscan.polymarket.gamma_api import GammaApi

log = logging.getLogger(__name__)

# Rows per call of an enrich function and calls per pass. A call sends all its requests
# before it writes and commits, so a step works through a backlog in several small calls:
# they keep the time stamps a call writes (`stats_fetched_at`, `resolved_recorded_at`) close
# to its commit. Measured on 2026-12-17 at the default request interval: 17 seconds for 500
# markets, 30 seconds for 1000 tokens, 1 to 2.4 seconds per wallet. Five calls of the market
# and resolution steps add at most about 4 minutes to a pass and clear the markets, tokens
# and waiting wallets of a backfill at about the same pace (README, "Enrich").
MARKETS_PER_CALL = 500
MARKET_CALLS = 5
TOKENS_PER_CALL = 1000
RESOLUTION_CALLS = 5
WALLET_CHUNK = 20
WALLET_CHUNKS = 10


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _productive(result: EnrichResult) -> bool:
    """Repeat a batch step while its calls find something and no batch fails.

    A call that finds nothing had nothing due, or only rows the API does not list or has not
    resolved; the next pass goes on from there. A failed batch means trouble with the API:
    going on would mark more of the backlog as tried, to be asked again only a day later.
    """
    return result.done > 0 and result.failed == 0


def _was_due(result: EnrichResult) -> bool:
    """Repeat the wallet step until a call has nothing due; one failed wallet does not end it."""
    return result.done + result.failed > 0


def _step(
    engine: Engine,
    job: str,
    key: str,
    unit: str,
    clock: Callable[[], datetime],
    call: Callable[[Connection, datetime], EnrichResult],
    max_calls: int,
    again: Callable[[EnrichResult], bool],
    totals: dict[str, int],
) -> None:
    """Up to `max_calls` enrich calls, each in its own transaction with its own time.

    Recorded as one `job` with the summed stats `key` and `failed`. Every call is committed
    whatever it counted as failed; the job fails afterwards when the sum is above zero.
    """
    with job_run(engine, job, now=clock()) as stats:
        done = failed = 0
        stats.update({key: 0, "failed": 0})
        for _ in range(max_calls):
            with engine.begin() as conn:
                result = call(conn, clock())
            done += result.done
            failed += result.failed
            stats.update({key: done, "failed": failed})
            totals[key] += result.done
            totals["failed"] += result.failed
            if not again(result):
                break
        if failed > 0:
            raise RuntimeError(f"{failed} {unit} failed")


def run_enrich_once(
    engine: Engine,
    gamma: GammaApi,
    data_api: DataApi,
    clock: Callable[[], datetime],
) -> dict[str, int]:
    """Run the market, resolution and wallet steps; a failing step does not stop the next."""
    totals = {"found": 0, "resolved": 0, "wallets": 0, "failed": 0}

    def markets(conn: Connection, now: datetime) -> EnrichResult:
        return enrich_markets(conn, gamma, now, limit=MARKETS_PER_CALL)

    def resolutions(conn: Connection, now: datetime) -> EnrichResult:
        return enrich_resolutions(conn, data_api, now, limit=TOKENS_PER_CALL)

    def wallets(conn: Connection, now: datetime) -> EnrichResult:
        return enrich_wallets(conn, data_api, now, limit=WALLET_CHUNK)

    for job, key, unit, call, max_calls, again in (
        ("enrich_markets", "found", "batches", markets, MARKET_CALLS, _productive),
        ("enrich_resolutions", "resolved", "batches", resolutions, RESOLUTION_CALLS, _productive),
        ("enrich_wallets", "wallets", "wallets", wallets, WALLET_CHUNKS, _was_due),
    ):
        try:
            _step(engine, job, key, unit, clock, call, max_calls, again, totals)
        except Exception:
            log.exception("%s failed", job)
    return totals


def run_enrich_loop(
    engine: Engine,
    gamma: GammaApi,
    data_api: DataApi,
    cfg: DetectSettings,
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], datetime] = _utc_now,
    max_cycles: int | None = None,
) -> None:
    """Run enrich passes `enrich_poll_seconds` apart; a failed pass is logged and skipped."""
    cycles = 0
    while True:
        started = clock()
        try:
            totals = run_enrich_once(engine, gamma, data_api, clock)
            log.info(
                "enrich pass: %d markets found, %d tokens resolved, %d wallets, %d failed",
                totals["found"],
                totals["resolved"],
                totals["wallets"],
                totals["failed"],
            )
        except Exception:
            log.exception("enrich pass failed")
        cycles += 1
        if max_cycles is not None and cycles >= max_cycles:
            return
        elapsed = (clock() - started).total_seconds()
        sleep(max(0.0, cfg.enrich_poll_seconds - elapsed))
