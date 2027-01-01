"""토스증권 Open API REST 클라이언트.

OAuth 2.0 Client Credentials 인증, 그룹별 rate limiting,
주문/시세/캘린더/잔고 API를 래핑한다.
주의: 토큰은 클라이언트당 1개만 유효 — 새 토큰 발급 시 기존 토큰 폐기됨.
"""
from __future__ import annotations

import time
import logging
import threading
import uuid
from collections import defaultdict
import httpx
from config import TOSS_API_BASE, TOSS_CLIENT_ID, TOSS_CLIENT_SECRET

logger = logging.getLogger(__name__)

# ── Rate limit groups (requests per second) ───────────────
_RATE_LIMITS = {
    "AUTH": 5,
    "MARKET_DATA": 15,
    "ORDER": 10,
    "ORDER_INFO": 6,
    "ORDER_HISTORY": 5,
    "ASSET": 5,
    "ACCOUNT": 1,
    "STOCK_ALL": 1,
    "CONDITIONAL_ORDER": 5,
    "CONDITIONAL_ORDER_HISTORY": 10,
}

_PATH_TO_GROUP = {
    "/oauth2/token": "AUTH",
    "/api/v1/prices": "MARKET_DATA",
    "/api/v1/candles": "MARKET_DATA",
    "/api/v1/orderbook": "MARKET_DATA",
    "/api/v1/trades": "MARKET_DATA",
    "/api/v1/rankings": "MARKET_DATA",
    "/api/v1/exchange-rate": "MARKET_DATA",
    "/api/v1/market-calendar/US": "MARKET_DATA",
    "/api/v1/stocks": "MARKET_DATA",
    "/api/v1/orders": "ORDER",
    "/api/v1/buying-power": "ORDER_INFO",
    "/api/v1/sellable-quantity": "ORDER_INFO",
    "/api/v1/commissions": "ORDER_INFO",
    "/api/v1/holdings": "ASSET",
    "/api/v1/accounts": "ACCOUNT",
}

_MAX_RETRIES = 3
_RETRY_BASE_DELAY = 0.5


class TossAPIError(Exception):
    """Typed exception for Toss API errors."""

    def __init__(self, code: str, message: str, status: int = 0, request_id: str = ""):
        self.code = code
        self.status = status
        self.request_id = request_id
        super().__init__(f"[{code}] {message} (status={status}, req={request_id})")


class _RateLimiter:
    """Thread-safe per-group token-bucket rate limiter."""

    def __init__(self):
        self._lock = threading.Lock()
        self._last_call: dict[str, float] = defaultdict(float)
        self._remaining: dict[str, int] = {}
        self._reset_at: dict[str, float] = {}

    def wait(self, group: str):
        limit = _RATE_LIMITS.get(group, 15)
        min_interval = 1.0 / limit
        with self._lock:
            now = time.monotonic()
            reset_at = self._reset_at.get(group, 0)
            remaining = self._remaining.get(group)
            if remaining is not None and remaining <= 1 and now < reset_at:
                sleep_for = reset_at - now + 0.05
                logger.debug("Rate limiter: sleeping %.2fs for group %s (remaining=%s)", sleep_for, group, remaining)
                time.sleep(sleep_for)

            elapsed = now - self._last_call[group]
            if elapsed < min_interval:
                time.sleep(min_interval - elapsed)
            self._last_call[group] = time.monotonic()

    def update(self, group: str, headers: httpx.Headers):
        remaining = headers.get("X-RateLimit-Remaining")
        reset_epoch = headers.get("X-RateLimit-Reset")
        with self._lock:
            if remaining is not None:
                self._remaining[group] = int(remaining)
            if reset_epoch is not None:
                self._reset_at[group] = float(reset_epoch)


class TossClient:
    """토스증권 오픈API REST 클라이언트."""

    def __init__(self):
        self._token: str = ""
        self._token_expires_at: float = 0
        self._account_seq: str = ""
        self._http = httpx.Client(
            base_url=TOSS_API_BASE,
            timeout=10,
            limits=httpx.Limits(max_keepalive_connections=10, max_connections=20, keepalive_expiry=30),
        )
        self._rl = _RateLimiter()

    # ── Internal request helpers ──────────────────────────

    def _group_for_path(self, path: str) -> str:
        if path in _PATH_TO_GROUP:
            return _PATH_TO_GROUP[path]
        for prefix, group in _PATH_TO_GROUP.items():
            if path.startswith(prefix):
                return group
        return "MARKET_DATA"

    def _parse_response(self, resp: httpx.Response, path: str, group: str | None = None):
        group = group or self._group_for_path(path)
        self._rl.update(group, resp.headers)

        if resp.status_code == 204:
            return None

        body = resp.json()

        if "error" in body:
            err = body["error"]
            raise TossAPIError(
                code=err.get("code", "unknown"),
                message=err.get("message", resp.text),
                status=resp.status_code,
                request_id=err.get("requestId", resp.headers.get("X-Request-Id", "")),
            )

        if resp.status_code >= 400:
            raise TossAPIError(
                code=f"http_{resp.status_code}",
                message=resp.text,
                status=resp.status_code,
                request_id=resp.headers.get("X-Request-Id", ""),
            )

        return body

    def _request(self, method: str, path: str, *, need_account: bool = False, **kwargs) -> dict | list | None:
        group = self._group_for_path(path)
        headers = kwargs.pop("headers", {})
        headers.update(self._headers(need_account=need_account))

        last_exc = None
        for attempt in range(1, _MAX_RETRIES + 1):
            self._rl.wait(group)
            try:
                resp = self._http.request(method, path, headers=headers, **kwargs)

                if resp.status_code == 429:
                    retry_after = float(resp.headers.get("Retry-After", _RETRY_BASE_DELAY * attempt))
                    logger.warning("Rate limited on %s (429), retry in %.1fs (attempt %d/%d)", path, retry_after, attempt, _MAX_RETRIES)
                    time.sleep(retry_after)
                    last_exc = TossAPIError("rate-limit-exceeded", "429", status=429)
                    continue

                if resp.status_code == 401:
                    logger.warning("Token expired (401) on %s, refreshing token (attempt %d/%d)", path, attempt, _MAX_RETRIES)
                    self._token = None
                    self._token_expires_at = 0
                    self._ensure_token()
                    last_exc = TossAPIError("token-expired", "401", status=401)
                    continue

                # 같은 clientOrderId 의 앞선 요청이 아직 처리 중 — 같은 본문으로 다시 조회
                if resp.status_code == 409 and "request-in-progress" in resp.text:
                    delay = _RETRY_BASE_DELAY * (2 ** (attempt - 1))
                    logger.warning("Request in progress (409) on %s, retry in %.1fs (attempt %d/%d)", path, delay, attempt, _MAX_RETRIES)
                    time.sleep(delay)
                    last_exc = TossAPIError("request-in-progress", resp.text, status=409)
                    continue

                if resp.status_code >= 500:
                    delay = _RETRY_BASE_DELAY * (2 ** (attempt - 1))
                    logger.warning("Server error %d on %s, retry in %.1fs (attempt %d/%d)", resp.status_code, path, delay, attempt, _MAX_RETRIES)
                    time.sleep(delay)
                    last_exc = TossAPIError(f"http_{resp.status_code}", resp.text, status=resp.status_code)
                    continue

                return self._parse_response(resp, path)

            except httpx.TimeoutException as e:
                delay = _RETRY_BASE_DELAY * (2 ** (attempt - 1))
                logger.warning("Timeout on %s, retry in %.1fs (attempt %d/%d)", path, delay, attempt, _MAX_RETRIES)
                time.sleep(delay)
                last_exc = e
            except httpx.ConnectError as e:
                delay = _RETRY_BASE_DELAY * (2 ** (attempt - 1))
                logger.warning("Connection error on %s, retry in %.1fs (attempt %d/%d)", path, delay, attempt, _MAX_RETRIES)
                time.sleep(delay)
                last_exc = e

        if isinstance(last_exc, TossAPIError):
            raise last_exc
        raise TossAPIError("max_retries_exceeded", f"Failed after {_MAX_RETRIES} attempts: {last_exc}")

    # ── 인증 ──────────────────────────────────────────────

    def _ensure_token(self):
        if self._token and time.time() < self._token_expires_at - 60:
            return
        self._rl.wait("AUTH")
        resp = self._http.post(
            "/oauth2/token",
            data={
                "grant_type": "client_credentials",
                "client_id": TOSS_CLIENT_ID,
                "client_secret": TOSS_CLIENT_SECRET,
            },
        )
        body = self._parse_response(resp, "/oauth2/token")
        self._token = body["access_token"]
        self._token_expires_at = time.time() + body.get("expires_in", 3600)
        self._http.headers["Authorization"] = f"Bearer {self._token}"
        logger.info("Token refreshed, expires in %ss", body.get("expires_in"))

    def _ensure_account(self):
        if self._account_seq:
            return
        self._ensure_token()
        body = self._request("GET", "/api/v1/accounts")
        accounts = body["result"]
        if not accounts:
            raise TossAPIError("no_accounts", "No accounts found")
        self._account_seq = str(accounts[0]["accountSeq"])
        logger.info("Account seq: %s", self._account_seq)

    def _headers(self, need_account: bool = False) -> dict:
        self._ensure_token()
        h = {}
        if need_account:
            self._ensure_account()
            h["X-Tossinvest-Account"] = self._account_seq
        return h

    # ── 시세 ──────────────────────────────────────────────

    def get_price(self, symbol: str) -> dict:
        body = self._request("GET", "/api/v1/prices", params={"symbols": symbol, "market": "us"})
        result = body["result"]
        return result[0] if isinstance(result, list) else result

    def get_candles(self, symbol: str, interval: str = "1m", count: int = 60, before: str | None = None) -> list:
        """캔들 조회. before(ISO 8601)를 주면 timestamp 가 그 이하인 봉만 반환한다."""
        params = {"symbol": symbol, "market": "us", "interval": interval, "count": count}
        if before:
            params["before"] = before
        body = self._request("GET", "/api/v1/candles", params=params)
        raw = body["result"].get("candles", [])
        candles = [
            {
                "timestamp": c["timestamp"],
                "open": float(c["openPrice"]),
                "high": float(c["highPrice"]),
                "low": float(c["lowPrice"]),
                "close": float(c["closePrice"]),
                "volume": int(c.get("volume", 0)),
            }
            for c in raw
        ]
        candles.sort(key=lambda c: c["timestamp"])
        return candles

    def get_orderbook(self, symbol: str) -> dict:
        body = self._request("GET", "/api/v1/orderbook", params={"symbol": symbol, "market": "us"})
        return body["result"]

    def get_trades(self, symbol: str) -> list:
        body = self._request("GET", "/api/v1/trades", params={"symbol": symbol, "market": "us"})
        return body["result"]

    # ── 랭킹 / 종목 검색 ─────────────────────────────────

    def get_rankings(self, rank_type: str = "MARKET_TRADING_AMOUNT") -> list:
        body = self._request("GET", "/api/v1/rankings", params={
            "marketCountry": "US", "type": rank_type, "duration": "1d",
        })
        return body["result"]["rankings"]

    def get_stocks(self, symbols: list[str]) -> list:
        """종목 기본 정보 (최대 200건). leverageFactor 는 ETF/ETN 에만 있다."""
        body = self._request("GET", "/api/v1/stocks", params={"symbols": ",".join(symbols)})
        return body["result"]

    # ── 계좌 ──────────────────────────────────────────────

    def get_holdings(self) -> dict:
        body = self._request("GET", "/api/v1/holdings", need_account=True, params={"market": "us"})
        return body["result"]

    def get_holding_items(self) -> list:
        holdings = self.get_holdings()
        items = holdings.get("items") if isinstance(holdings, dict) else None
        if not isinstance(items, list):
            raise TossAPIError("invalid_holdings_response", "holdings response has no items list")
        return items

    def get_buying_power(self) -> dict:
        body = self._request("GET", "/api/v1/buying-power", need_account=True, params={"currency": "USD"})
        return body["result"]

    def get_exchange_rate(self) -> float:
        body = self._request("GET", "/api/v1/exchange-rate", params={"baseCurrency": "USD", "quoteCurrency": "KRW"})
        return float(body["result"]["rate"])

    # ── 주문 ──────────────────────────────────────────────

    def place_order(
        self,
        symbol: str,
        side: str,
        quantity: float = 0,
        order_type: str = "MARKET",
        price: float | None = None,
        order_amount: float | None = None,
    ) -> dict:
        body_data = {
            # 멱등성 키: 주문당 1회 생성하고 재시도에 같은 값을 보낸다
            "clientOrderId": uuid.uuid4().hex,
            "market": "us",
            "symbol": symbol,
            "side": side.upper(),
            "orderType": order_type.upper(),
        }
        if order_amount is not None:
            body_data["orderAmount"] = str(round(order_amount, 2))
        else:
            body_data["quantity"] = round(quantity, 6)
        if price is not None and order_type.upper() == "LIMIT":
            body_data["price"] = str(price)

        result = self._request("POST", "/api/v1/orders", need_account=True, json=body_data)
        order = result["result"]
        logger.info("Order placed: %s %s %s amount=$%s qty=%s → %s",
                     side, symbol, order_type, order_amount, quantity, order)
        return order

    def buy_market_amount(self, symbol: str, amount_usd: float) -> dict:
        return self.place_order(symbol, "BUY", order_type="MARKET", order_amount=amount_usd)

    def buy_market(self, symbol: str, quantity: float) -> dict:
        return self.place_order(symbol, "BUY", quantity, "MARKET")

    def sell_market(self, symbol: str, quantity: float) -> dict:
        return self.place_order(symbol, "SELL", quantity, "MARKET")

    def cancel_order(self, order_id: str) -> dict:
        result = self._request("POST", f"/api/v1/orders/{order_id}/cancel", need_account=True)
        return result["result"]

    def get_order(self, order_id: str, timeout: float = 3.0) -> dict:
        """주문 상세를 1회 조회한다 (체결 기록용).

        재시도와 토큰 발급을 하지 않는다. 토큰은 1개만 유효하므로, 보조 스레드가
        새로 발급하면 거래 스레드의 토큰이 폐기될 수 있다.
        """
        if not self._token or not self._account_seq:
            raise TossAPIError("not_ready", "No token or account yet")
        # 같은 /api/v1/orders 아래지만 rate limit 그룹은 주문(ORDER)과 다르다
        self._rl.wait("ORDER_HISTORY")
        path = f"/api/v1/orders/{order_id}"
        resp = self._http.get(path, headers={"X-Tossinvest-Account": self._account_seq}, timeout=timeout)
        return self._parse_response(resp, path, group="ORDER_HISTORY")["result"]

    def get_open_orders(self) -> list:
        body = self._request("GET", "/api/v1/orders", need_account=True, params={"market": "us", "status": "OPEN"})
        return body["result"]

    # ── 시장 정보 ─────────────────────────────────────────

    def get_us_market_calendar(self) -> dict:
        body = self._request("GET", "/api/v1/market-calendar/US")
        return body["result"]

    _last_market_open: bool = False

    def is_market_open(self) -> bool:
        from datetime import datetime, timezone
        try:
            cal = self.get_us_market_calendar()
            now = datetime.now(timezone.utc)
            for key in ("today", "previousBusinessDay"):
                rm = cal.get(key, {}).get("regularMarket")
                if not rm:
                    continue
                start = datetime.fromisoformat(rm["startTime"])
                end = datetime.fromisoformat(rm["endTime"])
                if start <= now.astimezone(start.tzinfo) <= end:
                    self._last_market_open = True
                    return True
            self._last_market_open = False
            return False
        except Exception as e:
            logger.warning("is_market_open API error: %s, keeping previous state: %s", e, self._last_market_open)
            return self._last_market_open
