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

# 레버리지 ETF 필터 (변동성 과다 → 데이트레이딩에 부적합). -1배 인버스는 허용한다.
# 판단 기준은 종목 정보의 leverageFactor. 아래 코드 목록은 종목 정보를 못 받았을 때도 작동한다.
ETF_SECURITY_TYPES = frozenset({"ETF", "FOREIGN_ETF", "ETN"})
STOCK_INFO_BATCH = 200  # /api/v1/stocks 한 번에 조회할 수 있는 최대 종목 수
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


def is_leveraged(symbol: str, info: dict | None) -> bool:
    """배수의 크기가 1을 넘으면(2, 3, -2, -3 등) True."""
    if symbol in LEVERAGED_ETF_SYMBOLS:
        return True
    if not info:
        return False
    factor = info.get("leverageFactor")
    if factor is not None:
        return abs(float(factor)) > 1.0
    # 배수가 비어 있는 ETF/ETN 만 영문 이름으로 판단한다. 일반 주식(예: Ultra Clean)은 제외하지 않는다
    return (info.get("securityType") in ETF_SECURITY_TYPES
            and bool(LEVERAGED_ETF_PATTERN.search(info.get("englishName") or "")))


class Scanner:
    """거래대금 상위 종목 탐색기."""

    def __init__(self, client: TossClient):
        self.client = client
        self._watchlist: list[dict] = []
        self._stock_info: dict[str, dict] = {}  # 종목 정보는 바뀌지 않으므로 한 번만 조회

    def _load_stock_info(self, symbols: list[str]):
        missing = [s for s in symbols if s not in self._stock_info]
        try:
            for i in range(0, len(missing), STOCK_INFO_BATCH):
                for info in self.client.get_stocks(missing[i:i + STOCK_INFO_BATCH]):
                    symbol = info["symbol"]
                    self._stock_info[symbol] = info
                    if symbol not in LEVERAGED_ETF_SYMBOLS and is_leveraged(symbol, info):
                        logger.info("Excluding leveraged ETF: %s (factor %s)",
                                    symbol, info.get("leverageFactor"))
        except Exception as e:
            # 조회가 안 되면 코드 목록만으로 거르고 다음 스캔에서 다시 시도한다
            logger.warning("Stock info lookup failed, leverage filter uses symbol list only: %s", e)

    def scan(self) -> list[dict]:
        try:
            rankings = self.client.get_rankings(rank_type="MARKET_TRADING_AMOUNT")
        except Exception as e:
            logger.error("Ranking scan failed: %s", e)
            return self._watchlist

        candidates = rankings[:SCAN_TOP_N]
        self._load_stock_info([stock["symbol"] for stock in candidates])

        filtered = []
        for stock in candidates:
            price_info = stock.get("price", {})
            price = float(price_info.get("lastPrice", 0))
            if price < MIN_PRICE_USD:
                continue
            sym = stock["symbol"]
            if sym in EXCLUDED_BUY_SYMBOLS:
                continue
            name = stock.get("name", sym)
            if is_leveraged(sym, self._stock_info.get(sym)):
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
