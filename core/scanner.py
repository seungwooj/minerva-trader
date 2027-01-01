"""종목 스캐너.

거래대금 상위 100개 종목을 조회하고, 레버리지 ETF/초단기 국채 ETF/저가주를 필터링하여
전략 평가 대상 워치리스트를 생성한다.
"""
from __future__ import annotations
import logging
from api.toss_client import TossClient
from config import SCAN_TOP_N, MIN_PRICE_USD, EXCLUDED_BUY_SYMBOLS
import re

logger = logging.getLogger(__name__)

# 레버리지/인버스 ETF 필터 (변동성 과다 → 데이트레이딩에 부적합)
LEVERAGED_ETF_PATTERN = re.compile(
    r'\b(2X|3X|-2X|-3X|BULL|BEAR|ULTRA|TRIPLE)\b', re.IGNORECASE
)
LEVERAGED_ETF_SYMBOLS = frozenset({
    "TQQQ", "SQQQ", "UPRO", "SPXU", "UDOW", "SDOW",
    "LABU", "LABD", "SOXL", "SOXS", "FNGU", "FNGD",
    "TECL", "TECS", "TNA", "TZA", "FAS", "FAZ",
    "NUGT", "DUST", "JNUG", "JDST", "ERX", "ERY",
    "CURE", "SPXS", "NAIL", "DRN", "DRV", "MIDU",
    "RETL", "DPST", "WEBL", "WEBS", "BULZ", "BERZ",
    "WANT", "HIBL", "HIBS", "PILL", "DFEN", "DUSL",
    "YINN", "YANG", "EURL", "UCO", "SCO",
})


class Scanner:
    """거래대금 상위 종목 탐색기."""

    def __init__(self, client: TossClient):
        self.client = client
        self._watchlist: list[dict] = []

    def scan(self) -> list[dict]:
        try:
            rankings = self.client.get_rankings(rank_type="MARKET_TRADING_AMOUNT")
        except Exception as e:
            logger.error("Ranking scan failed: %s", e)
            return self._watchlist

        filtered = []
        for stock in rankings[:SCAN_TOP_N]:
            price_info = stock.get("price", {})
            price = float(price_info.get("lastPrice", 0))
            if price < MIN_PRICE_USD:
                continue
            sym = stock["symbol"]
            if sym in EXCLUDED_BUY_SYMBOLS:
                continue
            name = stock.get("name", sym)
            if sym in LEVERAGED_ETF_SYMBOLS or LEVERAGED_ETF_PATTERN.search(name):
                continue
            filtered.append({
                "symbol": sym,
                "name": name,
                "price": price,
                "volume": int(stock.get("tradingVolume", 0)),
                "trading_value": float(stock.get("tradingAmount", 0)),
                "change_pct": float(price_info.get("changeRate", 0)),
            })

        self._watchlist = filtered
        logger.info("Scanned %d stocks (filtered from %d)", len(filtered), len(rankings))
        return self._watchlist

    @property
    def watchlist(self) -> list[dict]:
        return self._watchlist

    def get_symbols(self) -> list[str]:
        return [s["symbol"] for s in self._watchlist]
