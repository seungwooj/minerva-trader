from __future__ import annotations
import logging
from api.toss_client import TossClient
from config import SCAN_TOP_N, MIN_PRICE_USD

logger = logging.getLogger(__name__)


class Scanner:
    """거래대금 상위 종목 탐색기."""

    def __init__(self, client: TossClient):
        self.client = client
        self._watchlist: list[dict] = []

    def scan(self) -> list[dict]:
        try:
            rankings = self.client.get_rankings(sort_by="tradingValue", count=SCAN_TOP_N)
        except Exception as e:
            logger.error("Ranking scan failed: %s", e)
            return self._watchlist

        filtered = []
        for stock in rankings:
            price = float(stock.get("price", 0))
            if price < MIN_PRICE_USD:
                continue
            filtered.append({
                "symbol": stock["symbol"],
                "name": stock.get("name", ""),
                "price": price,
                "volume": int(stock.get("volume", 0)),
                "trading_value": float(stock.get("tradingValue", 0)),
                "change_pct": float(stock.get("changePct", 0)),
            })

        self._watchlist = filtered
        logger.info("Scanned %d stocks (filtered from %d)", len(filtered), len(rankings))
        return self._watchlist

    @property
    def watchlist(self) -> list[dict]:
        return self._watchlist

    def get_symbols(self) -> list[str]:
        return [s["symbol"] for s in self._watchlist]
