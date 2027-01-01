"""일봉 전략의 하루: 장 마감 뒤 매매 계획을 만들고, 다음 개장에 매도부터 주문한다.

계획은 파일에 저장한다. 봇이 재시작돼도 같은 계획을 이어서 실행하고 같은 주문을 두 번 내지 않는다.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import config
from core.scanner import ETF_SECURITY_TYPES, is_leveraged
from strategies import daily

logger = logging.getLogger(__name__)
NEW_YORK = ZoneInfo("America/New_York")
PLAN_FILE = Path(__file__).resolve().parent.parent / "data" / "daily_plan.json"
STOCK_TYPES = frozenset({"STOCK", "FOREIGN_STOCK", "DEPOSITARY_RECEIPT"})


class PlanError(Exception):
    """시세가 아직 준비되지 않았거나 일부를 받지 못해 계획을 만들 수 없다."""


def ny_date(stamp: str) -> str:
    return datetime.fromisoformat(stamp).astimezone(NEW_YORK).date().isoformat()


def last_completed_session(calendar: dict, now: datetime) -> str:
    """끝난 정규장 중 가장 최근 것의 뉴욕 날짜."""
    ends = [rm["endTime"] for key in ("today", "previousBusinessDay")
            if (rm := (calendar.get(key) or {}).get("regularMarket")) and datetime.fromisoformat(rm["endTime"]) <= now]
    if not ends:
        raise PlanError("끝난 거래일을 찾지 못했습니다")
    return max(ny_date(end) for end in ends)


class DailyPlanner:
    def __init__(self, context: dict, path: Path | None = None):
        self.context = context
        self.path = path or PLAN_FILE

    # ── 저장 ──
    def load(self) -> dict | None:
        try:
            return json.loads(self.path.read_text())
        except FileNotFoundError:
            return None
        except ValueError as e:
            logger.error("[daily] Plan file unreadable: %s", e)
            return None

    def _save(self, plan: dict):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(plan, ensure_ascii=False, indent=1))
        os.replace(tmp, self.path)

    # ── 계획 ──
    def _bars(self, symbol: str, session: str) -> list[daily.Bar]:
        client = self.context["client"]
        page = client.get_candles(symbol, interval="1d", count=200)
        rows = {ny_date(c["timestamp"]): c for c in page}
        if len(page) == 200:
            older = client.get_candles(symbol, interval="1d", count=60, before=page[0]["timestamp"])
            rows = {**{ny_date(c["timestamp"]): c for c in older}, **rows}
        return [daily.Bar(d, c["open"], c["high"], c["low"], c["close"], c["volume"])
                for d, c in sorted(rows.items()) if d <= session]

    def _universe(self) -> tuple[list[str], list[str]]:
        """거래대금 상위 종목을 일반 주식과 ETF 로 나눈다."""
        client = self.context["client"]
        ranked = [s["symbol"] for s in client.get_rankings(rank_type="MARKET_TRADING_AMOUNT")[:config.SCAN_TOP_N]
                  if float((s.get("price") or {}).get("lastPrice") or 0) >= config.MIN_PRICE_USD
                  and s["symbol"] not in config.EXCLUDED_BUY_SYMBOLS]
        if not ranked:
            raise PlanError("거래대금 순위가 비어 있습니다")
        info = {i["symbol"]: i for i in client.get_stocks(ranked)}
        stocks, etfs = [], []
        for symbol in ranked:
            item = info.get(symbol)
            if not item or is_leveraged(symbol, item):
                continue
            if item.get("securityType") in STOCK_TYPES:
                stocks.append(symbol)
            elif (item.get("securityType") in ETF_SECURITY_TYPES and float(item.get("leverageFactor") or 0) == 1
                  and symbol not in config.DAILY_EXCLUDED_ETFS):
                etfs.append(symbol)
        if not stocks:
            raise PlanError("종목 정보를 받지 못했습니다")
        return stocks, etfs

    def build(self, market_open: datetime, session: str, allow_buys: bool = True) -> dict:
        """session 까지의 일봉으로 market_open 에 실행할 계획을 만들어 저장한다."""
        positions = [{"symbol": p["symbol"], "strategy": p.get("strategy", ""), "entry_price": float(p["avg_entry_price"]),
                      # entry_time 은 봇의 로컬 시각
                      "entry_date": datetime.fromisoformat(p["entry_time"]).astimezone(NEW_YORK).date().isoformat()}
                     for p in self.context["db"].get_positions()]
        stocks, etfs = self._universe() if allow_buys else ([], [])
        mine = [p["symbol"] for p in positions if daily.is_daily(p["strategy"])]
        fixed = [config.DAILY_MARKET_SYMBOL, *config.DAILY_DEFENSIVE_SYMBOLS,
                 *config.DAILY_INVERSE_SYMBOLS, *config.DAILY_INVERSE_SYMBOLS.values()]
        bars = {}
        for symbol in dict.fromkeys([*fixed, *mine, *stocks, *etfs]):
            rows = self._bars(symbol, session)
            if rows and rows[-1].date == session:
                bars[symbol] = rows
            elif symbol in fixed or symbol in mine:
                raise PlanError(f"{symbol} {session} 일봉이 아직 없습니다")
            else:
                logger.info("[daily] Skip %s: no %s bar", symbol, session)
        sells, buys = daily.decide(bars, stocks, etfs, positions, allow_buys)
        # 지난 계획에서 팔지 못한 종목은 조건이 바뀌었어도 이어서 판다
        previous = self.load() or {"sells": []}
        planned = {s["symbol"] for s in sells}
        sells += [{k: s[k] for k in ("symbol", "strategy", "reason")} for s in previous["sells"]
                  if s["status"] == "pending" and s["symbol"] in mine and s["symbol"] not in planned]
        blocked = {s["symbol"] for s in sells}
        plan = {
            "market_open": market_open.astimezone(timezone.utc).isoformat(), "based_on": session,
            "bear": daily.is_bear(bars[config.DAILY_MARKET_SYMBOL]),
            "sells": [{**s, "status": "pending"} for s in sells],
            "buys": [{**b, "status": "pending"} for b in buys if b["symbol"] not in blocked],
        }
        self._save(plan)
        logger.info("[daily] Plan for %s based on %s: %d sells %s, %d buys %s", plan["market_open"], session,
                    len(sells), sorted(blocked), len(plan["buys"]), [b["symbol"] for b in plan["buys"]])
        self.context["notifier"].notify_daily_plan(plan)
        return plan

    def prepare(self, market_open: datetime, calendar: dict, allow_buys: bool = True) -> bool:
        """그 개장용 계획이 없으면 만든다. 준비됐으면 True. 실패하면 나중에 다시 부른다.

        이미 개장했으면 거래대금 순위가 바뀐 뒤라 매도만 정한다 (allow_buys=False).
        """
        plan = self.load()
        if plan and datetime.fromisoformat(plan["market_open"]) == market_open:
            return True
        try:
            self.build(market_open, last_completed_session(calendar, datetime.now(timezone.utc)), allow_buys)
            return True
        except Exception as e:
            logger.warning("[daily] Plan not ready, will retry: %s", e)
            return False

    # ── 실행 ──
    def execute(self, market_open: datetime, now: datetime, fetch_price) -> None:
        """개장 뒤 매 주기마다 부른다. 남은 주문이 없으면 바로 끝난다."""
        plan = self.load()
        if not plan or datetime.fromisoformat(plan["market_open"]) != market_open:
            return
        db, executor, notifier = (self.context[k] for k in ("db", "executor", "notifier"))
        pending_sells = [s for s in plan["sells"] if s["status"] == "pending"]
        pending_buys = [b for b in plan["buys"] if b["status"] == "pending"]
        if not pending_sells and not pending_buys:
            return

        for order in pending_sells:
            held = next((p for p in db.get_positions() if p["symbol"] == order["symbol"]), None)
            if held is None:
                order["status"] = "not_held"
            else:
                price = fetch_price(order["symbol"])
                if price > 0 and executor.execute_sell(order["symbol"], held["quantity"], price, order["reason"]):
                    order["status"] = "done"
            self._save(plan)

        if (now - market_open).total_seconds() > config.DAILY_BUY_WINDOW_MIN * 60:
            if pending_buys:
                for order in pending_buys:
                    order["status"] = "expired"
                self._save(plan)
                notifier.notify_error(
                    f"개장 {config.DAILY_BUY_WINDOW_MIN}분 안에 사지 못함 (잔고 부족 또는 주문 실패): "
                    + ", ".join(b["symbol"] for b in pending_buys), batch=False)
            return
        if not pending_buys:
            return
        # 응답을 못 받은 주문이 체결됐을 수 있다. 계좌에 있는데 기록에 없으면 다시 사지 않는다
        actual = {h["symbol"] for h in self.context["client"].get_holding_items() if float(h.get("quantity", 0)) > 0}
        recorded = {p["symbol"] for p in db.get_positions()}
        for order in pending_buys:
            symbol = order["symbol"]
            if symbol in recorded:
                order["status"] = "done"
            elif symbol in actual:
                order["status"] = "unknown"
                notifier.notify_critical(f"{symbol}: 계좌에는 있는데 봇 기록에 없음 — 매수하지 않음, 확인 필요")
            else:
                price = fetch_price(symbol)
                if price > 0 and executor.execute_buy(symbol, price, [order["strategy"]], order["reason"],
                                                      strategy=order["strategy"]):
                    order["status"] = "done"
            self._save(plan)
