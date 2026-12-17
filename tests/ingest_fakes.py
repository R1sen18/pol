"""In-memory trade feed for walker and runner tests."""

from collections.abc import Collection

from polscan.polymarket.http import ApiError, CursorRejected
from polscan.polymarket.types import TradePage, TradeRow


class FakeSource:
    """Serves `pages` like the cursor feed: page `i` is requested with cursor `None`
    (i == 0) or `f"c{i}"`, and points to `f"c{i + 1}"` or `None` on the last page.

    `fail_on_call` is the zero-based index of the request that raises
    `ApiError(500, None, "fake")`; a cursor in `reject_cursors` raises `CursorRejected`.
    """

    def __init__(
        self,
        pages: list[list[TradeRow]],
        *,
        fail_on_call: int | None = None,
        reject_cursors: Collection[str] = frozenset(),
    ) -> None:
        self.pages = pages
        self.fail_on_call = fail_on_call
        self.reject_cursors = set(reject_cursors)
        self.calls: list[str | None] = []

    def fetch_trades_page(self, cursor: str | None = None) -> TradePage:
        index = len(self.calls)
        self.calls.append(cursor)
        if index == self.fail_on_call:
            raise ApiError(500, None, "fake")
        if cursor in self.reject_cursors:
            raise CursorRejected(400, "invalid_request", "invalid cursor")
        page = 0 if cursor is None else int(cursor.removeprefix("c"))
        next_cursor = f"c{page + 1}" if page + 1 < len(self.pages) else None
        return TradePage(
            rows=list(self.pages[page]), next_cursor=next_cursor, request_cursor=cursor
        )
