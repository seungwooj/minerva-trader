"""과거 1분봉 수집기. 실행 중인 봇의 대시보드 API 를 거쳐 받는다 (장중에는 동작하지 않음).

    python -m backtest.collect --days 20

이미 받은 종목·날짜는 건너뛰므로 중단한 뒤 다시 실행하면 이어서 받는다.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from backtest.store import DEFAULT_PATH, CandleStore

NEW_YORK = ZoneInfo("America/New_York")
PRE_OPEN_MINUTES = 30   # 개장 직후 지표 계산에 쓰이는 개장 전 봉
PROBE_SYMBOL = "SPY"    # 거래일인지 확인하는 기준 종목
PAGE_SIZE = 200


class CollectError(Exception):
    pass


def _closes_early(day: date) -> bool:
    """뉴욕 13시 조기 폐장일: 추수감사절 다음 날, 평일인 12/24 와 7/3 (그날이 대체휴일이면 어차피 봉이 없다)."""
    if (day.month, day.day) in ((12, 24), (7, 3)):
        return True
    return day.month == 11 and day.weekday() == 4 and 23 <= day.day <= 29


def session_bounds(day: date) -> tuple[int, int]:
    """정규장 개장·마감 시각(epoch 초). 서머타임은 뉴욕 시간대로 처리된다."""
    start = datetime(day.year, day.month, day.day, 9, 30, tzinfo=NEW_YORK)
    end = start.replace(hour=13 if _closes_early(day) else 16, minute=0)
    return int(start.timestamp()), int(end.timestamp())


class DashboardApi:
    def __init__(self, base_url: str, interval: float = 0.25):
        self.base_url = base_url.rstrip("/")
        self.interval = interval

    def _get(self, path: str, **params):
        url = f"{self.base_url}{path}?{urllib.parse.urlencode(params)}"
        for attempt in range(3):
            time.sleep(self.interval * (1 + 8 * attempt))
            try:
                with urllib.request.urlopen(url, timeout=60) as resp:
                    return json.load(resp)
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", "replace")
                try:
                    message = json.loads(body)["error"]
                except (ValueError, KeyError, TypeError):
                    message = body[:200]
                if e.code < 500 or e.code == 503:
                    raise CollectError(f"HTTP {e.code}: {message}") from e
                error = CollectError(f"HTTP {e.code}: {message}")
            except (urllib.error.URLError, OSError) as e:
                error = CollectError(f"대시보드에 연결할 수 없습니다: {e}")
        raise error

    def candles(self, symbol: str, before_ts: int) -> list[dict]:
        before = datetime.fromtimestamp(before_ts, timezone.utc).isoformat()
        return self._get("/api/proxy/candles", symbol=symbol, count=PAGE_SIZE, before=before)

    def rankings(self) -> list[dict]:
        return self._get("/api/proxy/rankings")


def fetch_session(api, symbol: str, open_ts: int, close_ts: int) -> list[tuple]:
    """한 세션의 봉을 마감부터 거꾸로 받는다."""
    start_ts = open_ts - PRE_OPEN_MINUTES * 60
    bars: dict[int, tuple] = {}
    before = close_ts
    while before > start_ts:
        page = api.candles(symbol, before)
        if not page:
            break
        stamps = []
        for c in page:
            ts = int(datetime.fromisoformat(c["timestamp"]).timestamp())
            stamps.append(ts)
            if start_ts < ts <= close_ts:
                bars[ts] = (ts, c["open"], c["high"], c["low"], c["close"], c["volume"])
        oldest = min(stamps)
        if oldest > before:
            raise CollectError(f"{symbol}: before 이후의 봉이 왔습니다")
        before = oldest - 60  # before 는 그 시각을 포함하므로 한 봉 앞으로
    return [bars[ts] for ts in sorted(bars)]


def find_sessions(api, store: CandleStore, days: int, now: datetime) -> list[tuple[str, int, int]]:
    """끝난 거래일을 최근 것부터 days 개 찾는다. 기준 종목의 정규장 봉이 없으면 휴장일이다."""
    found = []
    day = now.astimezone(NEW_YORK).date()
    for _ in range(days * 2 + 10):
        if len(found) == days:
            break
        open_ts, close_ts = session_bounds(day)
        if day.weekday() < 5 and close_ts <= now.timestamp():
            count = store.fetched_count(PROBE_SYMBOL, day.isoformat())
            if count is None:
                bars = [b for b in fetch_session(api, PROBE_SYMBOL, open_ts, close_ts)]
                if not any(b[0] > open_ts for b in bars):
                    bars = []
                store.save_bars(PROBE_SYMBOL, day.isoformat(), bars)
                count = len(bars)
            if count:
                store.save_session(day.isoformat(), open_ts, close_ts)
                found.append((day.isoformat(), open_ts, close_ts))
        day -= timedelta(days=1)
    return found


def collect(api, store: CandleStore, days: int, top: int, now: datetime | None = None, log=print) -> int:
    """받은 종목·세션 수를 돌려준다."""
    ranked = api.rankings()[:top]
    names = {s["symbol"]: s.get("name", s["symbol"]) for s in ranked}
    store.save_symbols(names)
    symbols = list(dict.fromkeys([*store.names(), PROBE_SYMBOL]))
    sessions = find_sessions(api, store, days, now or datetime.now(timezone.utc))
    log(f"거래일 {len(sessions)}일, 종목 {len(symbols)}개")
    done = 0
    for date_str, open_ts, close_ts in sessions:
        for symbol in symbols:
            if store.fetched_count(symbol, date_str) is None:
                store.save_bars(symbol, date_str, fetch_session(api, symbol, open_ts, close_ts))
                done += 1
        log(f"{date_str} 완료")
    return done


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="과거 1분봉 수집 (봇 실행 중, 장 마감 상태에서)")
    parser.add_argument("--days", type=int, default=20, help="최근 거래일 수")
    parser.add_argument("--top", type=int, default=100, help="현재 거래대금 상위 종목 수")
    parser.add_argument("--url", default="http://localhost:8080")
    parser.add_argument("--db", default=str(DEFAULT_PATH))
    args = parser.parse_args(argv)
    store = CandleStore(args.db)
    try:
        done = collect(DashboardApi(args.url), store, args.days, args.top)
    except CollectError as e:
        print(f"중단: {e}\n받은 데이터는 저장돼 있습니다. 다시 실행하면 이어서 받습니다.", file=sys.stderr)
        return 1
    finally:
        store.close()
    print(f"새로 받은 종목·일: {done}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
