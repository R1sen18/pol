"""Enrich passes and the enrich loop (spec section 7.2).

One pass runs the three enrich steps, each recorded as its own job. A step commits what
its enrich function wrote, the "tried" marks of failed batches included, and only then
records the job as failed when the function counted failures. A step that raises (the
database is down, an unexpected error) is rolled back, recorded and logged; the next
step runs all the same.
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

# Wallets per `enrich_wallets` call and calls per pass. A call sends two requests per wallet
# before it writes, so small calls keep `stats_fetched_at` close to their commit.
WALLET_CHUNK = 20
WALLET_CHUNKS = 10


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _single_step(
    engine: Engine,
    job: str,
    key: str,
    clock: Callable[[], datetime],
    call: Callable[[Connection, datetime], EnrichResult],
    totals: dict[str, int],
) -> None:
    """One enrich call in one transaction, recorded as `job` with stats `key` and `failed`."""
    with job_run(engine, job, now=clock()) as stats:
        with engine.begin() as conn:
            result = call(conn, clock())
        stats.update({key: result.done, "failed": result.failed})
        totals[key] += result.done
        totals["failed"] += result.failed
        if result.failed > 0:
            raise RuntimeError(f"{result.failed} batches failed")


def _wallet_step(
    engine: Engine, data_api: DataApi, clock: Callable[[], datetime], totals: dict[str, int]
) -> None:
    """Up to `WALLET_CHUNKS` calls of `WALLET_CHUNK` wallets, each committed on its own."""
    with job_run(engine, "enrich_wallets", now=clock()) as stats:
        done = failed = 0
        stats.update({"wallets": 0, "failed": 0})
        for _ in range(WALLET_CHUNKS):
            with engine.begin() as conn:
                result = enrich_wallets(conn, data_api, clock(), limit=WALLET_CHUNK)
            done += result.done
            failed += result.failed
            stats.update({"wallets": done, "failed": failed})
            totals["wallets"] += result.done
            totals["failed"] += result.failed
            if result.done + result.failed == 0:
                break
        if failed > 0:
            raise RuntimeError(f"{failed} wallets failed")


def run_enrich_once(
    engine: Engine,
    gamma: GammaApi,
    data_api: DataApi,
    clock: Callable[[], datetime],
) -> dict[str, int]:
    """Run the market, resolution and wallet steps; a failing step does not stop the next."""
    totals = {"found": 0, "resolved": 0, "wallets": 0, "failed": 0}

    def markets(conn: Connection, now: datetime) -> EnrichResult:
        return enrich_markets(conn, gamma, now)

    def resolutions(conn: Connection, now: datetime) -> EnrichResult:
        return enrich_resolutions(conn, data_api, now)

    for job, step in (
        (
            "enrich_markets",
            lambda: _single_step(engine, "enrich_markets", "found", clock, markets, totals),
        ),
        (
            "enrich_resolutions",
            lambda: _single_step(
                engine, "enrich_resolutions", "resolved", clock, resolutions, totals
            ),
        ),
        ("enrich_wallets", lambda: _wallet_step(engine, data_api, clock, totals)),
    ):
        try:
            step()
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
