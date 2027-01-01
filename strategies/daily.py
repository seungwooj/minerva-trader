"""일봉 전략 5개. 장 마감 뒤 완성된 일봉으로 한 번 판단하고 다음 개장에 주문한다.

모든 함수는 시세를 인자로 받는 순수 함수다. API, DB, 시계를 쓰지 않아 백테스트와 봇이 같은 코드를 쓴다.
"""
from __future__ import annotations

from typing import NamedTuple

import config


class Bar(NamedTuple):
    date: str  # 뉴욕 날짜
    open: float
    high: float
    low: float
    close: float
    volume: float


MA_LONG = 200
LABELS = {
    "daily_breakout": "신고가 돌파",
    "daily_pullback": "눌림목",
    "daily_bear_pullback": "하락장 눌림목",
    "daily_defensive": "방어 자산 돌파",
    "daily_inverse": "인버스 반등",
}


def is_daily(strategy: str | None) -> bool:
    return strategy in config.DAILY_STRATEGY_SLOTS


def _mean(values) -> float:
    return sum(values) / len(values)


def ma(bars: list[Bar], n: int) -> float:
    return _mean([b.close for b in bars[-n:]])


def rsi2(bars: list[Bar]) -> float:
    """Wilder 방식 2일 RSI. 비중이 하루마다 절반이 되므로 최근 60일이면 충분하다."""
    up = down = 0.0
    recent = bars[-61:]
    for prev, cur in zip(recent, recent[1:]):
        change = cur.close - prev.close
        up = (up + max(change, 0.0)) / 2
        down = (down + max(-change, 0.0)) / 2
    return 100 * up / (up + down) if up + down else 50.0


def dollar_volume(bars: list[Bar]) -> float:
    return _mean([b.close * b.volume for b in bars[-5:]])


def _uptrend(bars: list[Bar]) -> bool:
    return bars[-1].close > ma(bars, MA_LONG)


def _new_high(bars: list[Bar]) -> bool:
    return bars[-1].close > max(b.high for b in bars[-config.DAILY_BREAKOUT_DAYS - 1:-1])


def _dip(bars: list[Bar]) -> bool:
    return rsi2(bars) < config.DAILY_RSI_BUY


def is_bear(market: list[Bar]) -> bool:
    """하락장: 지수(SPY) 종가가 200일 평균 아래."""
    return market[-1].close < ma(market, MA_LONG)


def exit_reason(strategy: str, bars: list[Bar], entry_price: float, entry_date: str) -> str | None:
    """보유 종목을 팔아야 하면 사유, 아니면 None. 보유일은 매수한 날을 포함한 완성된 봉의 수."""
    close = bars[-1].close
    held = sum(1 for b in bars if b.date >= entry_date)
    if held == 0:  # 매수한 날의 봉이 아직 없다
        return None
    if strategy in ("daily_breakout", "daily_defensive"):
        low = min(b.low for b in bars[-config.DAILY_EXIT_LOW_DAYS - 1:-1])
        return f"{config.DAILY_EXIT_LOW_DAYS}일 최저가 이탈 ({close:.2f} < {low:.2f})" if close < low else None
    if strategy == "daily_inverse":
        change = close / entry_price - 1
        if change <= config.DAILY_INVERSE_STOP_PCT:
            return f"stop_loss ({change * 100:.2f}%)"
    elif close > ma(bars, 5):
        return f"5일 평균 회복 ({close:.2f} > {ma(bars, 5):.2f})"
    return f"{config.DAILY_MAX_HOLD_DAYS}거래일 경과" if held >= config.DAILY_MAX_HOLD_DAYS else None


def candidates(bars: dict[str, list[Bar]], stocks: list[str], etfs: list[str]) -> dict[str, list[tuple[str, str]]]:
    """전략별 매수 후보 (종목, 사유). 최근 5일 거래대금이 큰 순서."""
    bear = is_bear(bars[config.DAILY_MARKET_SYMBOL])
    ready = {s: b for s, b in bars.items() if len(b) >= MA_LONG}
    found: dict[str, list[tuple[str, str]]] = {name: [] for name in config.DAILY_STRATEGY_SLOTS}

    for symbol in stocks if not bear else []:
        b = ready.get(symbol)
        if not b or not _uptrend(b):
            continue
        if _new_high(b):
            found["daily_breakout"].append((symbol, f"{config.DAILY_BREAKOUT_DAYS}일 신고가 돌파, 200일 평균 위"))
        if _dip(b):
            found["daily_pullback"].append((symbol, f"2일 RSI {rsi2(b):.1f}, 200일 평균 위"))
    for symbol in [*stocks, *etfs] if bear else []:
        b = ready.get(symbol)
        if b and _uptrend(b) and _dip(b):
            found["daily_bear_pullback"].append((symbol, f"하락장에서 200일 평균 위, 2일 RSI {rsi2(b):.1f}"))
    for symbol in config.DAILY_DEFENSIVE_SYMBOLS:
        b = ready.get(symbol)
        if b and _uptrend(b) and _new_high(b):
            found["daily_defensive"].append((symbol, f"{config.DAILY_BREAKOUT_DAYS}일 신고가 돌파, 200일 평균 위"))
    for symbol, index in config.DAILY_INVERSE_SYMBOLS.items():
        x = ready.get(index)
        if x and bars.get(symbol) and not _uptrend(x) and x[-1].close > x[-2].close > x[-3].close > x[-4].close:
            found["daily_inverse"].append((symbol, f"{index} 200일 평균 아래에서 3일 연속 상승"))

    for items in found.values():
        items.sort(key=lambda item: -dollar_volume(bars[item[0]]))
    return found


def decide(bars: dict[str, list[Bar]], stocks: list[str], etfs: list[str], positions: list[dict],
           allow_buys: bool = True) -> tuple[list[dict], list[dict]]:
    """(매도, 매수) 목록. positions 는 symbol, strategy, entry_price, entry_date 를 가진 전체 보유 종목."""
    sells = []
    for p in positions:
        if is_daily(p["strategy"]) and bars.get(p["symbol"]):
            reason = exit_reason(p["strategy"], bars[p["symbol"]], p["entry_price"], p["entry_date"])
            if reason:
                sells.append({"symbol": p["symbol"], "strategy": p["strategy"], "reason": reason})
    if not allow_buys:
        return sells, []

    selling = {s["symbol"] for s in sells}
    kept = [p for p in positions if p["symbol"] not in selling]
    used = {name: sum(p["strategy"] == name for p in kept) for name in config.DAILY_STRATEGY_SLOTS}
    taken = {p["symbol"] for p in positions}
    free = config.MAX_POSITIONS - len(kept)
    found = candidates(bars, stocks, etfs)
    # 전략마다 1순위를 먼저 채우고 2순위로 넘어간다
    ranked = sorted((rank, order, name, symbol, reason)
                    for order, name in enumerate(found) for rank, (symbol, reason) in enumerate(found[name]))
    buys = []
    for _, _, name, symbol, reason in ranked:
        if free > 0 and used[name] < config.DAILY_STRATEGY_SLOTS[name] and symbol not in taken:
            buys.append({"symbol": symbol, "strategy": name, "reason": reason})
            used[name] += 1
            taken.add(symbol)
            free -= 1
    return sells, buys
