"""Contract tests against the real Data API v2 trade feed (run with pytest -m live)."""

from collections import defaultdict
from decimal import Decimal

import pytest

from polscan.config import Settings
from polscan.polymarket.data_api import DataApi
from polscan.polymarket.http import ApiClient
from polscan.polymarket.types import TradeRow

pytestmark = pytest.mark.live

PAGES = 3


@pytest.fixture(scope="module")
def rows() -> list[TradeRow]:
    settings = Settings(_env_file=None)
    client = ApiClient(settings.data_api_base, min_interval=0.5)
    api = DataApi(client, page_limit=1000)
    result: list[TradeRow] = []
    cursor = None
    for _ in range(PAGES):
        page = api.fetch_trades_page(cursor)
        result.extend(page.rows)
        cursor = page.next_cursor
        if cursor is None:
            break
    assert len(result) >= 1000
    return result


def test_feed_is_sorted_descending(rows):
    timestamps = [r.timestamp for r in rows]
    assert timestamps == sorted(timestamps, reverse=True)


def test_every_transaction_with_more_than_two_rows_has_one_size_sum_taker(rows):
    by_tx: dict[str, list[TradeRow]] = defaultdict(list)
    for r in rows:
        by_tx[r.transaction_hash].append(r)
    # The first and last transaction of the sample can be cut by the sample edges.
    edges = {rows[0].transaction_hash, rows[-1].transaction_hash}
    multi = [txr for tx, txr in by_tx.items() if len(txr) > 2 and tx not in edges]
    assert multi, "no transaction with more than two rows in the sample"
    good = 0
    for txr in multi:
        total = sum((r.size for r in txr), Decimal(0))
        tolerance = Decimal("0.01") * (len(txr) - 1)
        takers = [r for r in txr if abs(r.size - (total - r.size)) <= tolerance]
        if len(takers) == 1:
            good += 1
    share = good / len(multi)
    print(f"transactions with >2 rows: {len(multi)}, single size-sum taker: {good} ({share:.4f})")
    assert share >= 0.99


def test_condition_ids_are_66_chars_in_at_least_99_percent_of_rows(rows):
    ok = sum(1 for r in rows if len(r.condition_id) == 66)
    share = ok / len(rows)
    print(f"rows: {len(rows)}, 66-char condition ids: {ok} ({share:.4f})")
    assert share >= 0.99
