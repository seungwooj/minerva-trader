"""핵심 거래 에이전트.

시장 개장 대기(캘린더 API 1회 → time 기반 sleep) → 30초 주기 스캔/매수/매도
→ 마감 70분 전 청산 → 포스트마켓(리뷰/통계) → 다음 거래일 대기 반복.
모든 주문은 단일 스레드에서 순차 실행된다.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone

from agents.base import BaseAgent
from core.daily_plan import DailyPlanner
from strategies.daily import is_daily

logger = logging.getLogger(__name__)


def _completed_bars(candles: list[dict], asof: datetime) -> list[dict]:
    """진행 중인 봉을 뺀다. 1분봉 timestamp 는 봉 종료 시각이라 asof 보다 뒤면 진행 중이다."""
    return [c for c in candles if datetime.fromisoformat(c["timestamp"]) <= asof]


class TradingAgent(BaseAgent):
    """거래 루프를 담당하는 핵심 에이전트.

    시장 개장 대기 → 스캔/매수/매도 → 마감 청산 → 포스트마켓 → 반복.
    """

    def __init__(self, context: dict):
        super().__init__("trading", context)
        self._scan_count = 0
        self._first_scan_notified = False
        self._last_heartbeat = 0.0
        self._regular_market_start = ""
        self._regular_market_end = None
        self._closing_sold = False
        self._daily = DailyPlanner(context)

    def run(self):
        from config import DISABLED_STRATEGIES

        client = self.context["client"]
        notifier = self.context["notifier"]

        logger.info("[trading] Agent started — entering market open wait")

        while self.is_running:
            if not self._wait_for_market_open():
                continue
            self._trading_loop()

    # ── market open detection ─────────────────────────────

    def _wait_for_market_open(self) -> bool:
        from config import DAILY_STRATEGY_SLOTS, DISABLED_STRATEGIES

        client = self.context["client"]
        notifier = self.context["notifier"]
        strategies = self.context["strategies"]

        logger.info("[trading] Waiting for US market to open...")

        # 1) 캘린더 API 한 번만 호출해서 개장/폐장 시각 확정
        market_open_dt = None
        market_close_dt = None
        cal = None
        try:
            cal = client.get_us_market_calendar()
            now = datetime.now(timezone.utc)

            # today 또는 previousBusinessDay 중 현재 열려있는 세션 찾기
            for key in ("today", "previousBusinessDay"):
                rm = (cal.get(key) or {}).get("regularMarket")
                if not rm:
                    continue
                start = datetime.fromisoformat(rm["startTime"])
                end = datetime.fromisoformat(rm["endTime"])
                if start <= now.astimezone(start.tzinfo) <= end:
                    self._regular_market_start = rm["startTime"]
                    self._regular_market_end = end
                    self._closing_sold = False
                    self._update_status(market_open=True)
                    logger.info("[trading] Market is already OPEN (closes %s)", end)
                    end_str = end.strftime("%H:%M KST")
                    notifier.notify_trading_start(end_str, 100)
                    self.emit("market_open")
                    self._update_exchange_rate()
                    self.context["executor"].release_sell_block(new_session=True)
                    self._evaluate_overnight_positions()
                    if not self._daily.prepare(start, cal, allow_buys=False):
                        notifier.notify_critical("일봉 매매 계획을 만들지 못했습니다 — 일봉 전략 종목의 매도 판단 확인 필요")
                    return True

            # 아직 안 열렸으면 다음 개장 시각 결정
            today_rm = (cal.get("today") or {}).get("regularMarket")  # 휴장일이면 None
            if today_rm and now < datetime.fromisoformat(today_rm["endTime"]):
                market_open_dt = datetime.fromisoformat(today_rm["startTime"])
                market_close_dt = datetime.fromisoformat(today_rm["endTime"])
            else:
                next_rm = cal["nextBusinessDay"]["regularMarket"]
                market_open_dt = datetime.fromisoformat(next_rm["startTime"])
                market_close_dt = datetime.fromisoformat(next_rm["endTime"])

                next_date = cal["nextBusinessDay"].get("date", "")
                today_date = cal["today"].get("date", "")
                if next_date and today_date and next_date != today_date:
                    wait_days = (datetime.fromisoformat(next_date) - datetime.fromisoformat(today_date)).days
                    if wait_days > 1:
                        notifier._send_slack(
                            f":no_entry_sign: *미국 시장 휴장* | 다음 거래일: {next_date} ({wait_days-1}일 휴장)\n"
                            f"다음 개장: {market_open_dt.strftime('%m/%d %H:%M')} KST"
                        )

            logger.info("[trading] Next market open: %s", market_open_dt.isoformat())
        except Exception as e:
            logger.error("[trading] Failed to get market calendar: %s", e)

        if not market_open_dt:
            self._sleep(600)
            return False

        # 2) 장 준비 알림
        active = [*DAILY_STRATEGY_SLOTS, *(s.name for s in strategies if s.name not in DISABLED_STRATEGIES)]
        notifier.notify_market_ready(active, set())
        planned = self._daily.prepare(market_open_dt, cal)

        # 3) 개장 시각까지 sleep (API 호출 없음)
        now = datetime.now(timezone.utc).astimezone(market_open_dt.tzinfo)
        wait_sec = (market_open_dt - now).total_seconds()
        if wait_sec > 0:
            logger.info("[trading] Sleeping %d min until market open", int(wait_sec) // 60)
            waited = 0
            while wait_sec > 0 and self.is_running:
                self._sleep(min(wait_sec, 60))
                waited += 1
                if not planned and waited % 10 == 0:  # 일봉이 늦게 확정될 수 있어 10분마다 다시 시도
                    planned = self._daily.prepare(market_open_dt, cal)
                wait_sec = (market_open_dt - datetime.now(timezone.utc)).total_seconds()
        if not planned:
            notifier.notify_critical("일봉 매매 계획을 만들지 못했습니다 — 오늘은 일봉 전략의 매수·매도가 없습니다")

        if not self.is_running:
            return False

        # 4) 개장 시각 도달 → 바로 거래 시작 (API 폴링 없음)
        self._regular_market_start = market_open_dt.isoformat()
        self._regular_market_end = market_close_dt
        self._closing_sold = False
        self._update_status(market_open=True)
        logger.info("[trading] Market OPEN (closes %s)", market_close_dt)
        end_str = market_close_dt.strftime("%H:%M KST")
        notifier.notify_trading_start(end_str, 100)
        self.emit("market_open")
        self._update_exchange_rate()
        self.context["executor"].release_sell_block(new_session=True)
        self._evaluate_overnight_positions()
        return True

    # ── main loop ─────────────────────────────────────────

    def _trading_loop(self):
        from config import (
            SCAN_INTERVAL_SEC, FORCE_CLOSE_MINUTES_BEFORE, FRACTIONAL_ORDER_CUTOFF_SEC,
            WARMUP_MINUTES, DISABLED_STRATEGIES,
        )

        client = self.context["client"]
        notifier = self.context["notifier"]
        health = self.context["health"]
        scanner = self.context["scanner"]

        logger.info("[trading] Entering trading loop (interval: %ds)", SCAN_INTERVAL_SEC)
        self._scan_count = 0
        self._first_scan_notified = False
        self._last_heartbeat = time.monotonic()

        while self.is_running:
            cycle_start = time.monotonic()
            try:
                now = datetime.now(timezone.utc)
                if self._regular_market_end:
                    now_local = now.astimezone(self._regular_market_end.tzinfo)
                    secs_to_close = (self._regular_market_end - now_local).total_seconds()

                    if secs_to_close <= 0:
                        self._update_status(market_open=False)
                        logger.info("[trading] Market closed, entering post-market")
                        self._post_market()
                        orb = self.context.get("orb")
                        if orb:
                            orb.clear_ranges()
                        break  # 다시 run()으로 돌아가서 market_open 대기

                    close_before_sec = FORCE_CLOSE_MINUTES_BEFORE * 60

                    if secs_to_close <= close_before_sec and not self._closing_sold:
                        db = self.context["db"]
                        pos_count = sum(not is_daily(p.get("strategy")) for p in db.get_positions())
                        if pos_count:  # 일봉 전략 종목은 마감 때 팔지 않는다
                            mins_left = int(secs_to_close / 60)
                            notifier.notify_closing_warning(pos_count, mins_left)
                            logger.info("[trading] Market closing in %.0fs — checking positions for closing sell", secs_to_close)
                            self._close_day_trade_positions()
                        self._closing_sold = True

                # 소수점 주문 접수 시간 안에서 난 거부는 일시적인 것이므로 이번 주기에 다시 시도한다
                if self._regular_market_end and secs_to_close > FRACTIONAL_ORDER_CUTOFF_SEC:
                    self.context["executor"].release_sell_block()

                if self._regular_market_start:
                    self._daily.execute(datetime.fromisoformat(self._regular_market_start), now, self._fetch_price)

                self._update_positions_pnl()
                self._check_positions()

                can_buy = not self._closing_sold
                if can_buy and self._regular_market_end:
                    close_before_sec = FORCE_CLOSE_MINUTES_BEFORE * 60
                    if secs_to_close <= close_before_sec:
                        can_buy = False
                if can_buy and self._regular_market_start:
                    try:
                        market_start = datetime.fromisoformat(self._regular_market_start)
                        mins_since_open = (now.astimezone(market_start.tzinfo) - market_start).total_seconds() / 60
                        if mins_since_open < WARMUP_MINUTES:
                            can_buy = False
                            if self._scan_count % 10 == 0:
                                logger.info("[trading] Warmup: %.0f min (need %d)", mins_since_open, WARMUP_MINUTES)
                    except Exception:
                        pass

                if can_buy and any(s.name not in DISABLED_STRATEGIES for s in self.context["strategies"]):
                    self._scan_and_trade()

                health.record_cycle_ok()
            except Exception as e:
                logger.error("[trading] Loop error: %s", e)
                self._update_status(last_error=str(e))
                health.record_error("loop", str(e))
                notifier.notify_error(f"Loop error: {e}", batch=False)

            if self._scan_count % 10 == 0:
                health_result = health.check_health()
                self._update_status(health=health_result["status"])
                if "refresh_token" in health_result.get("actions", []):
                    logger.info("[trading] Health: auto-refreshing token")
                    try:
                        client._token = ""
                        client._token_expires_at = 0
                        client._ensure_token()
                        health.reset_alert("api_fail_10")
                    except Exception:
                        pass

            self._scan_count += 1
            elapsed_ms = (time.monotonic() - cycle_start) * 1000
            self._update_status(cycle_ms=round(elapsed_ms), last_scan_at=datetime.now().isoformat())
            logger.debug("[trading] Cycle done in %dms", elapsed_ms)

            if not self._first_scan_notified and scanner.watchlist:
                self._first_scan_notified = True
                symbols = scanner.get_symbols()
                logger.info("[trading] First scan — watching %d stocks, top: %s",
                           len(symbols), ", ".join(symbols[:5]))

            now_mono = time.monotonic()
            if now_mono - self._last_heartbeat >= 3600:
                self._last_heartbeat = now_mono
                db = self.context["db"]
                positions = db.get_positions()
                daily_pnl = sum(p.get("unrealized_pnl_pct", 0) * p.get("avg_entry_price", 0) * p.get("quantity", 0)
                               for p in positions)
                pos_data = [{"symbol": p["symbol"], "pnl_pct": p.get("unrealized_pnl_pct", 0)} for p in positions]
                notifier.notify_heartbeat(self._scan_count, pos_data, daily_pnl)

            sleep_sec = max(0, SCAN_INTERVAL_SEC - elapsed_ms / 1000)
            self._sleep(sleep_sec)

    # ── scan & trade ──────────────────────────────────────

    def _scan_and_trade(self):
        from config import DISABLED_STRATEGIES

        scanner = self.context["scanner"]
        client = self.context["client"]
        executor = self.context["executor"]
        aggregator = self.context["aggregator"]
        strategies = self.context["strategies"]
        health = self.context["health"]
        orb = self.context.get("orb")

        watchlist = scanner.scan()
        if not watchlist:
            return

        reg_start = self._regular_market_start or ""

        for stock in watchlist[:20]:
            if not self.is_running:
                break
            symbol = stock["symbol"]
            try:
                # 조회 전에 시각을 잡는다: 응답을 받는 사이 끝난 봉은 덜 채워졌을 수 있다
                asof = datetime.now(timezone.utc)
                candles = client.get_candles(symbol, interval="1m", count=60)
                if not candles:
                    continue

                if reg_start:
                    # timestamp == 개장 시각인 봉은 개장 전 1분이라 제외
                    session_open = datetime.fromisoformat(reg_start)
                    candles = [c for c in candles if datetime.fromisoformat(c["timestamp"]) > session_open]
                    if len(candles) < 5:
                        continue

                # 현재가는 진행 중인 봉의 최신 값, 지표는 완성된 봉으로만 계산
                current_price = float(candles[-1]["close"])
                candles = _completed_bars(candles, asof)

                if orb and reg_start:
                    orb.ensure_opening_range(symbol, client, reg_start)

                signals = [s.evaluate(symbol, candles, current_price) for s in strategies if s.name not in DISABLED_STRATEGIES]
                result = aggregator.aggregate(signals)

                non_hold = [s for s in signals if s.action != "HOLD"]
                if non_hold:
                    details = "; ".join(f"{s.strategy}={s.action}({s.confidence:.0%})" for s in non_hold)
                    logger.info("[trading] Signal %s: %s -> %s | %s", symbol, details, result["action"], result.get("reason", ""))

                if result["action"] == "BUY":
                    strats = result.get("strategies", [])
                    primary = strats[0] if strats else ""
                    executor.execute_buy(
                        symbol, current_price, strats,
                        result.get("reason", ""),
                        strategy=primary,
                    )

            except Exception as e:
                logger.warning("[trading] Error processing %s: %s", symbol, e)
                health.record_error("scan", f"{symbol}: {e}")

    # ── position management ───────────────────────────────

    def _update_positions_pnl(self):
        from core.database import get_conn

        db = self.context["db"]
        client = self.context["client"]

        positions = db.get_positions()
        if not positions:
            return
        conn = get_conn()
        for pos in positions:
            try:
                price_data = client.get_price(pos["symbol"])
                current = float(price_data.get("lastPrice", 0))
                if current <= 0:
                    continue
                pnl_pct = (current - pos["avg_entry_price"]) / pos["avg_entry_price"]
                conn.execute(
                    "UPDATE positions SET unrealized_pnl_pct = ? WHERE symbol = ?",
                    (pnl_pct, pos["symbol"]),
                )
            except Exception:
                continue
        conn.commit()
        conn.close()

    def _check_positions(self):
        from config import (
            TAKE_PROFIT_PCT, TRAILING_STOP_PCT, TRAILING_ACTIVATE_PCT,
            STOP_LOSS_PCT, MIN_HOLD_SEC, MIN_SELL_PROFIT_PCT,
            LONG_TERM_STRATEGIES, LONG_TERM_STOP_LOSS_PCT,
            LONG_TERM_TRAILING_STOP_PCT, LONG_TERM_TRAILING_ACTIVATE_PCT,
            STRATEGY_HOLD_SEC,
        )

        db = self.context["db"]
        client = self.context["client"]
        executor = self.context["executor"]
        notifier = self.context["notifier"]
        health = self.context["health"]
        strategies = self.context["strategies"]

        positions = [p for p in db.get_positions() if not is_daily(p.get("strategy"))]
        now = datetime.now()
        for pos in positions:
            symbol = pos["symbol"]
            entry_price = pos["avg_entry_price"]
            quantity = pos["quantity"]
            strategy = pos.get("strategy", "")

            entry_time = datetime.fromisoformat(pos["entry_time"])
            hold_secs = (now - entry_time).total_seconds()
            min_hold = STRATEGY_HOLD_SEC.get(strategy, MIN_HOLD_SEC)

            current_price = self._fetch_price(symbol)
            if current_price <= 0:
                health.record_error("api", f"get_price {symbol}: no price")
                notifier.notify_error(f"{symbol} 시세 없음 — 손절·익절 판정 보류, 보유 유지", batch=False)
                continue

            pnl_pct = (current_price - entry_price) / entry_price

            is_long_term = strategy in LONG_TERM_STRATEGIES
            stop_loss_pct = LONG_TERM_STOP_LOSS_PCT if is_long_term else STOP_LOSS_PCT
            trailing_pct = LONG_TERM_TRAILING_STOP_PCT if is_long_term else TRAILING_STOP_PCT
            trailing_activate = LONG_TERM_TRAILING_ACTIVATE_PCT if is_long_term else TRAILING_ACTIVATE_PCT

            if pnl_pct <= stop_loss_pct:
                sold = executor.execute_sell(symbol, quantity, current_price, f"stop_loss ({pnl_pct*100:.2f}%)")
                if not sold:
                    logger.error("[trading] STOP LOSS FAILED for %s (pnl %.2f%%). Retrying...", symbol, pnl_pct * 100)
                    sold = executor.execute_sell(symbol, quantity, current_price, f"stop_loss_retry ({pnl_pct*100:.2f}%)")
                    if not sold:
                        if executor.claim_blocked_alert(symbol):
                            notifier.notify_critical(f"손절 실패 {symbol} ({pnl_pct*100:.1f}%) — 수동 매도 필요!")
                        health.record_error("stop_loss_fail", f"{symbol}: {pnl_pct*100:.2f}%")
                self.emit("stop_loss_triggered", {"symbol": symbol, "pnl_pct": pnl_pct})
                pos_count = len(db.get_positions())
                if sold:  # 실패 시에는 위의 "손절 실패" 알림만 나간다
                    notifier.notify_stop_loss(symbol, entry_price, current_price, pnl_pct, pos_count)
                continue

            # 최소 보유시간은 손절에는 적용하지 않는다
            if hold_secs < min_hold:
                continue

            tp = TAKE_PROFIT_PCT.get(strategy)
            if tp is not None:
                if pnl_pct >= tp:
                    executor.execute_sell(symbol, quantity, current_price, f"take_profit ({pnl_pct*100:.2f}%)")
                    self.emit("trade_executed", {"symbol": symbol, "action": "SELL", "reason": "take_profit", "pnl_pct": pnl_pct})
                    continue
            else:
                high_water = pos.get("high_water_price", current_price)
                if current_price > high_water:
                    high_water = current_price
                    db.update_high_water(symbol, high_water)
                # 활성화는 현재 손익이 아니라 고점 기준 (고점이 한 번 도달하면 유지)
                if (high_water - entry_price) / entry_price >= trailing_activate:
                    drawdown = (current_price - high_water) / high_water
                    if drawdown <= trailing_pct:
                        executor.execute_sell(
                            symbol, quantity, current_price,
                            f"trailing_stop (peak {high_water:.2f}, drop {drawdown*100:.2f}%, pnl {pnl_pct*100:.2f}%)"
                        )
                        self.emit("trade_executed", {"symbol": symbol, "action": "SELL", "reason": "trailing_stop", "pnl_pct": pnl_pct})
                        continue

            try:
                asof = datetime.now(timezone.utc)
                candles = _completed_bars(client.get_candles(symbol, interval="1m", count=30), asof)
            except Exception as e:
                logger.warning("[trading] Candle fetch failed for %s, skipping strategy sell check: %s", symbol, e)
                health.record_error("api", f"{symbol}: {e}")
                continue
            if strategy:
                entry_strats = [s for s in strategies if s.name == strategy]
            else:
                entry_strats = strategies
            if entry_strats:
                signals = [s.evaluate(symbol, candles, current_price) for s in entry_strats]
                if any(s.action == "SELL" for s in signals):
                    sell_sig = next(s for s in signals if s.action == "SELL")
                    if pnl_pct < MIN_SELL_PROFIT_PCT:
                        logger.info("[trading] SELL signal for %s ignored: pnl %.2f%% < min sell threshold %.1f%%",
                                    symbol, pnl_pct * 100, MIN_SELL_PROFIT_PCT * 100)
                        continue
                    executor.execute_sell(
                        symbol, quantity, current_price,
                        f"strategy_sell/{sell_sig.strategy} ({pnl_pct*100:.2f}%)"
                    )
                    self.emit("trade_executed", {"symbol": symbol, "action": "SELL", "reason": "strategy_sell", "pnl_pct": pnl_pct})

    def _fetch_price(self, symbol: str) -> float:
        """현재가 조회. 실패하거나 0 이하면 한 번 더 조회하고, 그래도 없으면 0.0."""
        client = self.context["client"]
        for attempt in (1, 2):
            try:
                price = float(client.get_price(symbol).get("lastPrice", 0))
                if price > 0:
                    return price
                logger.warning("[trading] Invalid price for %s: %s (attempt %d/2)", symbol, price, attempt)
            except Exception as e:
                logger.warning("[trading] Price fetch failed for %s (attempt %d/2): %s", symbol, attempt, e)
        return 0.0

    def _reconcile_positions(self):
        """장 시작 시 DB ↔ 실제 보유종목 대조. 불일치 자동 보정."""
        db = self.context["db"]
        client = self.context["client"]
        notifier = self.context["notifier"]

        # DB에 포지션이 있는데 보유 목록이 비면 한 번 더 조회한다.
        for attempt in (1, 2):
            try:
                holdings = client.get_holding_items()
            except Exception as e:
                logger.error("[trading] Reconciliation failed — cannot fetch holdings: %s", e)
                return

            actual = {}
            for h in holdings:
                sym = h.get("symbol", h.get("stockCode", ""))
                qty = float(h.get("quantity", h.get("holdingQuantity", 0)))
                if sym and qty > 0:
                    actual[sym] = qty

            db_positions = db.get_positions()
            if actual or not db_positions:
                break
            logger.warning("[trading] Reconcile: holdings empty but DB has %d positions (attempt %d/2)",
                           len(db_positions), attempt)

        db_symbols = {p["symbol"]: p for p in db_positions}
        changes = []

        if db_symbols and not actual:
            logger.error("[trading] Reconcile: holdings still empty — keeping DB positions")
            notifier.notify_critical(
                f"DB 대조 보류: 보유 목록이 비어 있음 — DB 포지션 {len(db_symbols)}개를 삭제하지 않음"
                f" ({', '.join(db_symbols)}). 실제 보유 확인 필요"
            )
            return

        for sym in list(db_symbols.keys()):
            if sym not in actual:
                db.remove_position(sym)
                changes.append(f"REMOVE {sym} (DB only)")
                logger.info("[trading] Reconcile: removed %s (not in actual holdings)", sym)

        for sym, qty in actual.items():
            if sym not in db_symbols:
                try:
                    restored = db.restore_position(sym, qty)
                except Exception as e:
                    logger.error("[trading] Reconcile: restore failed for %s: %s", sym, e)
                    restored = None
                if restored:
                    changes.append(
                        f"RESTORE {sym} (qty={qty}, entry=${restored['avg_entry_price']:.2f}, {restored['strategy']})"
                    )
                    logger.info("[trading] Reconcile: restored %s from last BUY record (qty=%s, entry=%.2f, strategy=%s)",
                                sym, qty, restored["avg_entry_price"], restored["strategy"])
                    continue
                changes.append(f"SKIP {sym} (actual only, qty={qty})")
                logger.info("[trading] Reconcile: %s in holdings but not in DB (external buy?)", sym)

        for sym in set(db_symbols) & set(actual):
            db_qty = db_symbols[sym]["quantity"]
            if abs(db_qty - actual[sym]) > 0.001:
                db.update_position_quantity(sym, actual[sym])
                changes.append(f"UPDATE {sym} qty {db_qty}->{actual[sym]}")
                logger.info("[trading] Reconcile: %s qty %s -> %s", sym, db_qty, actual[sym])

        if changes:
            notifier._send_slack(f":mag: *DB Reconciliation* | {len(changes)}건\n" + "\n".join(changes))
        else:
            logger.info("[trading] Reconcile: DB and holdings match")

    def _evaluate_overnight_positions(self):
        """장 시작 시 오버나잇 보유 포지션 재평가 — 갭다운 등 이상 시 즉시 매도."""
        from config import STOP_LOSS_PCT

        self._reconcile_positions()

        db = self.context["db"]
        client = self.context["client"]
        executor = self.context["executor"]
        notifier = self.context["notifier"]

        positions = [p for p in db.get_positions() if not is_daily(p.get("strategy"))]
        # 장중 재시작: 이번 개장 뒤에 산 포지션은 이월분이 아니다 (entry_time 은 로컬 시각)
        if self._regular_market_start:
            session_open = datetime.fromisoformat(self._regular_market_start)
            positions = [p for p in positions
                         if datetime.fromisoformat(p["entry_time"]).astimezone() < session_open]
        if not positions:
            return

        logger.info("[trading] Evaluating %d overnight positions", len(positions))
        sold_symbols = []

        for pos in positions:
            symbol = pos["symbol"]
            quantity = pos["quantity"]
            entry_price = float(pos["avg_entry_price"])
            try:
                price_data = client.get_price(symbol)
                current_price = float(price_data.get("lastPrice", 0))
                if current_price <= 0:
                    logger.warning("[trading] Overnight %s: no price — keeping", symbol)
                    continue
                pnl_pct = (current_price - entry_price) / entry_price if entry_price else 0

                if pnl_pct <= STOP_LOSS_PCT:
                    logger.info("[trading] Overnight %s gap-down %.2f%% <= %.1f%% — selling",
                                symbol, pnl_pct * 100, STOP_LOSS_PCT * 100)
                    if executor.execute_sell(symbol, quantity, current_price, f"overnight_stoploss ({pnl_pct*100:.2f}%)"):
                        sold_symbols.append(symbol)
                else:
                    logger.info("[trading] Overnight %s pnl %.2f%% — keeping", symbol, pnl_pct * 100)
            except Exception as e:
                logger.error("[trading] Overnight eval failed for %s: %s", symbol, e)

        if sold_symbols:
            notifier._send_slack(
                f":warning: *오버나잇 재평가* | {len(sold_symbols)}개 매도 (갭다운): {', '.join(sold_symbols)}"
            )

    def _close_day_trade_positions(self):
        from config import (
            LONG_TERM_STRATEGIES,
            OVERNIGHT_HOLD_ENABLED,
            OVERNIGHT_SELL_LOSS_PCT, OVERNIGHT_SELL_PROFIT_PCT,
        )

        db = self.context["db"]
        client = self.context["client"]
        executor = self.context["executor"]
        notifier = self.context["notifier"]

        positions = [p for p in db.get_positions() if not is_daily(p.get("strategy"))]
        day_positions = [p for p in positions if p.get("strategy", "") not in LONG_TERM_STRATEGIES]
        long_positions = [p for p in positions if p.get("strategy", "") in LONG_TERM_STRATEGIES]

        failed = []
        overnight_held = []
        sold_symbols = []

        if day_positions:
            sell_targets = []

            for pos in day_positions:
                symbol = pos["symbol"]
                current_price = self._fetch_price(symbol)
                pos["_current_price"] = current_price

                if not OVERNIGHT_HOLD_ENABLED:
                    sell_targets.append(pos)
                    continue

                if current_price <= 0:
                    overnight_held.append(pos)
                    logger.error("[trading] Overnight HOLD %s: no price — not selling", symbol)
                    notifier.notify_error(f"마감 전 {symbol} 시세 없음 — 매도하지 않고 보유, 확인 필요", batch=False)
                    continue

                entry_price = float(pos["avg_entry_price"])
                pnl_pct = (current_price - entry_price) / entry_price if entry_price else 0

                if pnl_pct <= OVERNIGHT_SELL_LOSS_PCT:
                    sell_targets.append(pos)
                    logger.info("[trading] Overnight SELL %s: loss %.2f%% <= %.1f%%",
                                symbol, pnl_pct * 100, OVERNIGHT_SELL_LOSS_PCT * 100)
                elif pnl_pct >= OVERNIGHT_SELL_PROFIT_PCT:
                    sell_targets.append(pos)
                    logger.info("[trading] Overnight SELL %s: profit %.2f%% >= %.1f%% (take profit)",
                                symbol, pnl_pct * 100, OVERNIGHT_SELL_PROFIT_PCT * 100)
                else:
                    overnight_held.append(pos)
                    logger.info("[trading] Overnight HOLD %s: pnl %.2f%%", symbol, pnl_pct * 100)

            for pos in sell_targets:
                symbol = pos["symbol"]
                quantity = pos["quantity"]
                current_price = pos.get("_current_price", 0)
                try:
                    if current_price <= 0:
                        price_data = client.get_price(symbol)
                        current_price = float(price_data.get("lastPrice", 0))
                    sold = executor.execute_sell(symbol, quantity, current_price, "closing_sell")
                    if not sold:
                        logger.warning("[trading] Closing sell failed for %s, retrying...", symbol)
                        import time as _t; _t.sleep(2)
                        sold = executor.execute_sell(symbol, quantity, current_price, "closing_sell_retry")
                    if sold:
                        sold_symbols.append(symbol)
                    else:
                        failed.append(symbol)
                except Exception as e:
                    logger.error("[trading] Closing sell failed for %s: %s", symbol, e)
                    failed.append(symbol)

        sold_count = len(sold_symbols)
        realized_pnl = sum(
            trade["pnl"] for trade in db.get_today_trades()
            if trade["symbol"] in sold_symbols and trade["exit_reason"].startswith("closing_sell")
        )
        held_symbols = [p["symbol"] for p in overnight_held]
        logger.info("[trading] Closing sell: %d sold, %d overnight held %s, %d long-term kept",
                    sold_count, len(overnight_held), held_symbols, len(long_positions))
        notifier.notify_force_close(sold_count, failed if failed else None,
                                    realized_pnl=realized_pnl, overnight_held=held_symbols)

    # ── post-market ───────────────────────────────────────

    def _post_market(self):
        logger.info("[trading] === Post-market phase ===")
        self.emit("market_close")

        health = self.context["health"]
        executor = self.context["executor"]
        notifier = self.context["notifier"]
        tracker = self.context["tracker"]
        db = self.context["db"]

        from config import OVERNIGHT_HOLD_ENABLED
        if not OVERNIGHT_HOLD_ENABLED:
            executor.close_all_positions("market_close")

        stats = tracker.calculate_daily_stats()
        tracker.save_daily_stats(stats)
        summary = db.get_daily_summary()
        notifier.notify_daily_report(summary)

        # 초기화는 집계·리포트 뒤에 한다. 리뷰는 비동기로 돌기 때문에 통계를 이벤트에 담아 넘긴다.
        health_stats = health.get_stats()
        health.reset_daily()
        notifier.reset_daily()

        if self._orchestrator:
            self._orchestrator.notify_daily_reset()

        self.emit("post_market", {"health_stats": health_stats})
        logger.info("[trading] Post-market complete — ReviewAgent triggered")

    # ── helpers ───────────────────────────────────────────

    def _update_exchange_rate(self):
        client = self.context["client"]
        risk = self.context["risk"]
        try:
            rate = client.get_exchange_rate()
            risk.update_exchange_rate(rate)
            logger.info("[trading] Exchange rate: %.2f KRW/USD", rate)
        except Exception as e:
            logger.error("[trading] Exchange rate fetch failed: %s", e)

    def _update_status(self, **kwargs):
        status = self.context.get("_status")
        if status:
            status.update(kwargs)

    def get_status(self) -> dict:
        base = super().get_status()
        base["scan_count"] = self._scan_count
        base["market_open"] = bool(self._regular_market_end and self.context.get("_status", {}).get("market_open"))
        base["closing_sold"] = self._closing_sold
        return base

    def reset_daily(self):
        self._scan_count = 0
        self._first_scan_notified = False
        self._closing_sold = False
