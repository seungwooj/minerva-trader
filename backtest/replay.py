"""과거 1분봉으로 실제 거래 루프를 재생한다.

매매 규칙을 여기에 다시 쓰지 않는다. TradingAgent, OrderExecutor, 전략, TradeDB 를 그대로 쓰고
API 클라이언트, 시계, DB 연결, 알림만 가짜로 바꾼다. 네트워크와 운영 DB 에는 접근하지 않는다.

시각 t 에서
- 지표는 t 까지 끝난 봉만 본다. 진행 중인 봉은 시가만 있고 봇이 스스로 뺀다.
- 현재가와 체결가는 t 에 시작하는 봉의 시가다.
- 봇은 30초마다 돌지만 1분봉에는 그 사이의 정보가 없어 1분마다 한 번 돈다.

수수료와 슬리피지는 넣지 않는다. 결과 집계에서 뺀다.
"""
from __future__ import annotations

import logging
import os
import sqlite3
import time
from bisect import bisect_right
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from itertools import accumulate
from unittest.mock import patch

KST = timezone(timedelta(hours=9))
STEP_SEC = 60


class ReplayError(Exception):
    """재생 중에 나면 안 되는 오류. 봇 코드는 예외를 삼키고 계속 돌기 때문에 따로 올린다."""


@dataclass(frozen=True)
class Session:
    date: str
    open_ts: int
    close_ts: int


class _Clock:
    now: float = 0.0


class _Series:
    """한 종목의 봉. ts 는 봉이 끝나는 시각."""

    def __init__(self, bars: list[tuple]):
        self.ts = [b[0] for b in bars]
        self.bars = bars
        self.amount = [0.0, *accumulate(b[4] * b[5] for b in bars)]  # 누적 거래대금
        self._candles: dict[int, dict] = {}

    def candle(self, i: int) -> dict:
        if i not in self._candles:
            ts, o, h, l, c, v = self.bars[i]
            self._candles[i] = {"timestamp": _iso(ts), "open": o, "high": h, "low": l, "close": c, "volume": v}
        return self._candles[i]


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, KST).isoformat()


class ReplayClient:
    """TossClient 자리에 들어가는 가짜 클라이언트. 봇이 거래 중에 부르는 메서드만 있다."""

    def __init__(self, clock: _Clock, names: dict[str, str], cash: float, order_cutoff_sec: int):
        self._clock = clock
        self._names = names
        self._cutoff = order_cutoff_sec
        self._series: dict[str, _Series] = {}
        self._last_price: dict[str, float] = {}
        self._holdings: dict[str, float] = {}
        self._session: Session | None = None
        self.cash = cash

    def load(self, session: Session, bars: dict[str, list[tuple]]):
        # 보유 종목의 봉이 이번 세션에 없을 수 있으므로 마지막 가격을 남겨 둔다
        for symbol, series in self._series.items():
            if series.bars:
                self._last_price[symbol] = series.bars[-1][4]
        self._session = session
        self._series = {s: _Series(b) for s, b in bars.items() if b}

    def _price(self, symbol: str) -> float:
        series = self._series.get(symbol)
        if series:
            i = bisect_right(series.ts, self._clock.now)
            if i < len(series.ts) and series.ts[i] == self._clock.now + STEP_SEC:
                return series.bars[i][1]
            if i:
                return series.bars[i - 1][4]
        return self._last_price.get(symbol, 0.0)

    # 시세
    def get_price(self, symbol: str) -> dict:
        return {"lastPrice": self._price(symbol)}

    def get_candles(self, symbol: str, interval: str = "1m", count: int = 60, before: str | None = None) -> list:
        series = self._series.get(symbol)
        if not series:
            return []
        now = self._clock.now
        if before:
            end = bisect_right(series.ts, min(datetime.fromisoformat(before).timestamp(), now))
            return [series.candle(i) for i in range(max(0, end - count), end)]
        end = bisect_right(series.ts, now)
        running = []
        if end < len(series.ts) and series.ts[end] == now + STEP_SEC:
            price = series.bars[end][1]
            running = [{"timestamp": _iso(now + STEP_SEC), "open": price, "high": price, "low": price,
                        "close": price, "volume": 0}]
        return [series.candle(i) for i in range(max(0, end - count + len(running)), end)] + running

    def get_stocks(self, symbols: list[str]) -> list:
        return []  # 저장해 둔 종목 정보가 없다. 레버리지 ETF 는 코드 목록으로 걸러진다

    def get_rankings(self, rank_type: str = "MARKET_TRADING_AMOUNT") -> list:
        """개장 이후 지금까지의 누적 거래대금 순위."""
        rows = []
        for symbol, series in self._series.items():
            start = bisect_right(series.ts, self._session.open_ts)
            end = bisect_right(series.ts, self._clock.now)
            amount = series.amount[end] - series.amount[start]
            if amount > 0:
                rows.append((amount, symbol))
        rows.sort(reverse=True)
        return [{"symbol": s, "name": self._names.get(s, s), "price": {"lastPrice": self._price(s)},
                 "tradingAmount": a} for a, s in rows[:100]]

    # 계좌와 주문. orderId 를 주지 않으므로 봇은 체결 조회를 하지 않는다.
    def get_holding_items(self) -> list:
        return [{"symbol": s, "quantity": q} for s, q in self._holdings.items()]

    def get_buying_power(self) -> dict:
        return {"cashBuyingPower": self.cash}

    def buy_market_amount(self, symbol: str, amount_usd: float) -> dict:
        self._holdings[symbol] = self._holdings.get(symbol, 0.0) + round(amount_usd / self._price(symbol), 6)
        self.cash -= amount_usd
        return {}

    def sell_market(self, symbol: str, quantity: float) -> dict:
        if self._clock.now > self._session.close_ts - self._cutoff and quantity != int(quantity):
            raise RuntimeError("[fractional-quantity-outside-regular-hours] replay")
        del self._holdings[symbol]
        self.cash += quantity * self._price(symbol)
        return {}


class _Notifier:
    """알림은 버린다. 소수점 주문 마감은 실제로도 나는 일이라 허용하고 나머지 오류는 올린다."""

    def notify_error(self, message: str, **_):
        if "소수점 주문 시간 초과" not in message:
            raise ReplayError(message)

    def __getattr__(self, name):
        return lambda *args, **kwargs: None


class _Health:
    def check_health(self, **_):
        return {"status": "ok", "actions": []}

    def record_error(self, category: str, error: str):
        if category != "stop_loss_fail":  # 소수점 주문 마감 뒤의 손절 실패
            raise ReplayError(f"{category}: {error}")

    def __getattr__(self, name):
        return lambda *args, **kwargs: None


class _NoDailyPlan:
    """1분봉 재생에는 일봉 계획이 없다. 운영 계획 파일도 건드리지 않는다."""

    def execute(self, *_):
        pass


class _Connection(sqlite3.Connection):
    def close(self):
        """봇은 호출마다 연결을 닫는다. 메모리 DB 를 유지하려고 무시한다."""


def _memory_db(clock: _Clock) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", factory=_Connection)
    conn.row_factory = sqlite3.Row
    # trades.created_at 의 기본값 datetime('now') 를 재생 시각으로 바꾼다
    conn.create_function("datetime", 1, lambda _: datetime.fromtimestamp(clock.now, timezone.utc).strftime("%Y-%m-%d %H:%M:%S"))
    return conn


def _fake_datetime(clock: _Clock):
    class ReplayDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromtimestamp(clock.now, tz)

    return ReplayDatetime


def _use_kst():
    """봇은 KST 로컬 시각을 전제로 세션 날짜를 계산한다."""
    os.environ["TZ"] = "Asia/Tokyo"
    time.tzset()


def replay(sessions, load_bars, names: dict[str, str] | None = None, strategies: list | None = None) -> dict:
    """세션들을 순서대로 재생한다.

    sessions: Session 목록 (오래된 순)
    load_bars: Session -> {종목: [(ts, open, high, low, close, volume), ...]}
    strategies: 시험용 전략. 없으면 봇과 같은 구성.

    돌려주는 값: trades(청산된 거래), open_positions(끝까지 보유한 포지션, last_price 포함)
    """
    _use_kst()
    import config
    import core.database as database
    import core.executor as executor_module
    import strategies.orb_breakout as orb_module
    from agents import trading
    from agents.base import AgentState
    from core.aggregator import SignalAggregator
    from core.risk_manager import RiskManager
    from core.scanner import Scanner
    from strategies.ema_crossover import EMACrossover
    from strategies.rsi_momentum import RSIMomentum
    from strategies.volume_momentum import VolumeMomentum
    from strategies.vwap_reversion import VWAPReversion

    clock = _Clock()
    conn = _memory_db(clock)
    fake_datetime = _fake_datetime(clock)

    class ReplayAgent(trading.TradingAgent):
        def _sleep(self, seconds):
            clock.now += STEP_SEC

        def _post_market(self):
            pass

    with ExitStack() as stack:
        for target in (trading, database, executor_module, orb_module):
            stack.enter_context(patch.object(target, "datetime", fake_datetime))
        stack.enter_context(patch.object(database, "get_conn", lambda: conn))
        stack.enter_context(patch.object(time, "time", lambda: clock.now))
        stack.enter_context(patch.object(time, "sleep", lambda _: None))
        disabled = logging.root.manager.disable
        logging.disable(logging.CRITICAL)
        stack.callback(logging.disable, disabled)
        stack.callback(sqlite3.Connection.close, conn)

        db = database.TradeDB()
        risk = RiskManager()
        client = ReplayClient(clock, names or {}, risk.capital_usd, config.FRACTIONAL_ORDER_CUTOFF_SEC)
        notifier = _Notifier()
        orb = orb_module.ORBBreakout()
        agent = ReplayAgent({
            "db": db, "client": client, "notifier": notifier, "health": _Health(), "risk": risk,
            "executor": executor_module.OrderExecutor(client, db, risk, notifier),
            "scanner": Scanner(client), "aggregator": SignalAggregator(), "orb": orb,
            "strategies": strategies or [VWAPReversion(), VolumeMomentum(), orb, EMACrossover(), RSIMomentum()],
        })
        agent.state = AgentState.RUNNING
        agent._daily = _NoDailyPlan()

        for session in sessions:
            client.load(session, load_bars(session))
            clock.now = session.open_ts
            # _wait_for_market_open 이 개장 때 하는 일과 같다
            agent._regular_market_start = _iso(session.open_ts)
            agent._regular_market_end = datetime.fromtimestamp(session.close_ts, KST)
            agent._closing_sold = False
            agent.context["executor"].release_sell_block(new_session=True)
            agent._evaluate_overnight_positions()
            agent._trading_loop()

        trades = [dict(r) for r in conn.execute(
            f"SELECT symbol, entry_price, exit_price, quantity, pnl_pct, hold_minutes, exit_reason, entry_time, exit_time,"
            f" json_extract(strategy_signals, '$[0]') AS strategy, {database.SESSION_DATE_SQL} AS session"
            f" FROM trade_details ORDER BY id")]
        positions = [{"symbol": p["symbol"], "strategy": p["strategy"], "entry_price": p["avg_entry_price"],
                      "quantity": p["quantity"], "entry_time": p["entry_time"],
                      "last_price": client.get_price(p["symbol"])["lastPrice"]} for p in db.get_positions()]
    return {"trades": trades, "open_positions": positions}
