"""백테스트용 과거 1분봉 저장소 (SQLite, data/backtest/candles.db).

봉의 ts 는 종료 시각(epoch 초)이다. 토스 캔들의 timestamp 와 같은 기준이다.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "data" / "backtest" / "candles.db"


class CandleStore:
    def __init__(self, path: Path | str = DEFAULT_PATH):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path))
        self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS sessions (date TEXT PRIMARY KEY, open_ts INTEGER, close_ts INTEGER);
            CREATE TABLE IF NOT EXISTS symbols (symbol TEXT PRIMARY KEY, name TEXT);
            CREATE TABLE IF NOT EXISTS bars (
                symbol TEXT, ts INTEGER, open REAL, high REAL, low REAL, close REAL, volume INTEGER,
                PRIMARY KEY (symbol, ts)
            ) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS fetched (symbol TEXT, date TEXT, bars INTEGER, PRIMARY KEY (symbol, date));
        """)

    def close(self):
        self._conn.close()

    def save_session(self, date: str, open_ts: int, close_ts: int):
        with self._conn:
            self._conn.execute("INSERT OR REPLACE INTO sessions VALUES (?, ?, ?)", (date, open_ts, close_ts))

    def save_symbols(self, names: dict[str, str]):
        with self._conn:
            self._conn.executemany("INSERT OR REPLACE INTO symbols VALUES (?, ?)", names.items())

    def save_bars(self, symbol: str, date: str, bars: list[tuple]):
        """한 종목의 한 세션을 저장하고 받은 것으로 표시한다. 봉이 0개여도 표시한다."""
        with self._conn:
            self._conn.executemany("INSERT OR REPLACE INTO bars VALUES (?, ?, ?, ?, ?, ?, ?)",
                                   [(symbol, *bar) for bar in bars])
            self._conn.execute("INSERT OR REPLACE INTO fetched VALUES (?, ?, ?)", (symbol, date, len(bars)))

    def fetched_count(self, symbol: str, date: str) -> int | None:
        """받은 봉 수. 아직 받지 않았으면 None."""
        row = self._conn.execute("SELECT bars FROM fetched WHERE symbol = ? AND date = ?", (symbol, date)).fetchone()
        return row[0] if row else None

    def sessions(self) -> list[tuple[str, int, int]]:
        """(날짜, 개장, 마감) 목록. 오래된 순."""
        return self._conn.execute("SELECT date, open_ts, close_ts FROM sessions ORDER BY date").fetchall()

    def names(self) -> dict[str, str]:
        return dict(self._conn.execute("SELECT symbol, name FROM symbols"))

    def load_bars(self, start_ts: int, end_ts: int) -> dict[str, list[tuple]]:
        """start_ts < ts <= end_ts 인 봉. 종목별로 시각순 (ts, open, high, low, close, volume)."""
        result: dict[str, list[tuple]] = {}
        for symbol, *bar in self._conn.execute(
            "SELECT symbol, ts, open, high, low, close, volume FROM bars WHERE ts > ? AND ts <= ? ORDER BY symbol, ts",
            (start_ts, end_ts),
        ):
            result.setdefault(symbol, []).append(tuple(bar))
        return result
