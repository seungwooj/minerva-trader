"""SQLite 데이터베이스.

포지션, 거래 내역, 전략 가중치, 가중치 제안 등을 WAL 모드로 저장.
"""
from __future__ import annotations

import sqlite3
import json
import logging
from datetime import datetime, date, timedelta, timezone
from pathlib import Path
from config import DB_PATH

logger = logging.getLogger(__name__)


# 미국 정규장은 KST 자정을 넘긴다(22:30~05:00 또는 23:30~06:00).
# 거래는 달력 날짜가 아니라 세션 날짜(장이 끝나는 KST 날짜, 21시에 전환)로 묶는다.
_SESSION_SHIFT_HOURS = 3
SESSION_DATE_SQL = f"date(exit_time, '+{_SESSION_SHIFT_HOURS} hours')"
# trades.created_at 은 UTC, entry_time/exit_time 은 로컬 시각이다.
_CREATED_SESSION_DATE_SQL = f"date(created_at, 'localtime', '+{_SESSION_SHIFT_HOURS} hours')"


def session_date(now: datetime | None = None) -> str:
    return ((now or datetime.now()) + timedelta(hours=_SESSION_SHIFT_HOURS)).date().isoformat()


def get_conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db():
    conn = get_conn()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            trade_date TEXT NOT NULL,
            symbol TEXT NOT NULL,
            side TEXT NOT NULL,
            quantity INTEGER NOT NULL,
            price REAL NOT NULL,
            order_id TEXT,
            strategy_signals TEXT,
            created_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS positions (
            symbol TEXT PRIMARY KEY,
            quantity INTEGER NOT NULL,
            avg_entry_price REAL NOT NULL,
            entry_time TEXT NOT NULL,
            strategy_signals TEXT,
            unrealized_pnl_pct REAL DEFAULT 0,
            high_water_price REAL DEFAULT 0,
            strategy TEXT DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS daily_pnl (
            trade_date TEXT PRIMARY KEY,
            total_trades INTEGER DEFAULT 0,
            winning_trades INTEGER DEFAULT 0,
            losing_trades INTEGER DEFAULT 0,
            gross_profit REAL DEFAULT 0,
            gross_loss REAL DEFAULT 0,
            net_pnl REAL DEFAULT 0,
            net_pnl_pct REAL DEFAULT 0,
            strategy_breakdown TEXT
        );

        CREATE TABLE IF NOT EXISTS strategy_performance (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            trade_date TEXT NOT NULL,
            strategy TEXT NOT NULL,
            total_signals INTEGER DEFAULT 0,
            trades_taken INTEGER DEFAULT 0,
            wins INTEGER DEFAULT 0,
            losses INTEGER DEFAULT 0,
            avg_pnl_pct REAL DEFAULT 0,
            win_rate REAL DEFAULT 0,
            weight REAL DEFAULT 0,
            UNIQUE(trade_date, strategy)
        );

        CREATE TABLE IF NOT EXISTS trade_details (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            trade_date TEXT NOT NULL,
            symbol TEXT NOT NULL,
            entry_price REAL NOT NULL,
            exit_price REAL,
            quantity INTEGER NOT NULL,
            pnl REAL DEFAULT 0,
            pnl_pct REAL DEFAULT 0,
            hold_minutes REAL DEFAULT 0,
            strategy_signals TEXT,
            exit_reason TEXT,
            entry_time TEXT,
            exit_time TEXT
        );

        CREATE TABLE IF NOT EXISTS strategy_weights (
            strategy TEXT PRIMARY KEY,
            weight REAL NOT NULL,
            updated_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS analyst_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            report_date TEXT NOT NULL,
            analysis TEXT,
            recommendations TEXT,
            applied_changes TEXT,
            created_at TEXT DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS weight_proposals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            proposal_date TEXT NOT NULL,
            current_weights TEXT NOT NULL,
            proposed_weights TEXT NOT NULL,
            reason TEXT,
            analyst_report TEXT,
            status TEXT DEFAULT 'pending',
            created_at TEXT DEFAULT (datetime('now')),
            resolved_at TEXT
        );

        CREATE TABLE IF NOT EXISTS review_submissions (
            review_date TEXT PRIMARY KEY,
            submitted_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS review_actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            review_date TEXT NOT NULL,
            action_key TEXT NOT NULL,
            title TEXT NOT NULL,
            description TEXT,
            priority TEXT DEFAULT 'medium',
            status TEXT DEFAULT 'pending',
            created_at TEXT DEFAULT (datetime('now')),
            resolved_at TEXT,
            UNIQUE(review_date, action_key)
        );

        CREATE INDEX IF NOT EXISTS idx_trades_date ON trades(trade_date);
        CREATE INDEX IF NOT EXISTS idx_trade_details_date ON trade_details(trade_date);
        CREATE INDEX IF NOT EXISTS idx_strategy_perf_date ON strategy_performance(trade_date);
    """)
    # migrate: add columns if missing
    cols = {r[1] for r in conn.execute("PRAGMA table_info(positions)").fetchall()}
    if "high_water_price" not in cols:
        conn.execute("ALTER TABLE positions ADD COLUMN high_water_price REAL DEFAULT 0")
    if "strategy" not in cols:
        conn.execute("ALTER TABLE positions ADD COLUMN strategy TEXT DEFAULT ''")
    # migrate: 실제 체결 정보 (주문 조회 결과, 확인 전에는 NULL)
    trade_cols = {r[1] for r in conn.execute("PRAGMA table_info(trades)").fetchall()}
    if "fill_price" not in trade_cols:
        conn.execute("ALTER TABLE trades ADD COLUMN fill_price REAL")
    if "commission" not in trade_cols:
        conn.execute("ALTER TABLE trades ADD COLUMN commission REAL")
    if "tax" not in trade_cols:
        conn.execute("ALTER TABLE trades ADD COLUMN tax REAL")
    if "filled_quantity" not in trade_cols:
        conn.execute("ALTER TABLE trades ADD COLUMN filled_quantity REAL")
    # migrate: 손익 행과 매수·매도 주문의 연결 (이전 행은 NULL 이며 다시 계산하지 않는다)
    detail_cols = {r[1] for r in conn.execute("PRAGMA table_info(trade_details)").fetchall()}
    if "buy_order_id" not in detail_cols:
        conn.execute("ALTER TABLE trade_details ADD COLUMN buy_order_id TEXT")
    if "sell_order_id" not in detail_cols:
        conn.execute("ALTER TABLE trade_details ADD COLUMN sell_order_id TEXT")
    # migrate: review_actions implementation tracking columns
    ra_cols = {r[1] for r in conn.execute("PRAGMA table_info(review_actions)").fetchall()}
    if "implementation_status" not in ra_cols:
        conn.execute("ALTER TABLE review_actions ADD COLUMN implementation_status TEXT DEFAULT 'none'")
    if "pr_number" not in ra_cols:
        conn.execute("ALTER TABLE review_actions ADD COLUMN pr_number INTEGER")
    if "branch_name" not in ra_cols:
        conn.execute("ALTER TABLE review_actions ADD COLUMN branch_name TEXT")
    if "implementation_note" not in ra_cols:
        conn.execute("ALTER TABLE review_actions ADD COLUMN implementation_note TEXT")
    if "commit_sha" not in ra_cols:
        conn.execute("ALTER TABLE review_actions ADD COLUMN commit_sha TEXT")
    # merged 는 PR 번호나 커밋 근거가 있어야 한다. 트리거라서 sqlite3 로 직접 써도 막힌다.
    for name, event in (("insert", "INSERT"), ("update", "UPDATE OF implementation_status, pr_number, commit_sha")):
        conn.execute(f"""
            CREATE TRIGGER IF NOT EXISTS review_actions_merged_evidence_{name}
            BEFORE {event} ON review_actions
            WHEN NEW.implementation_status = 'merged'
                 AND NEW.pr_number IS NULL AND TRIM(COALESCE(NEW.commit_sha, '')) = ''
            BEGIN
                SELECT RAISE(ABORT, 'merged requires pr_number or commit_sha');
            END
        """)
    conn.commit()
    conn.close()


def _apply_fills(conn: sqlite3.Connection, detail_id: int):
    """체결 정보로 trade_details 행의 체결가와 손익(수수료·세금 차감)을 다시 계산한다.

    체결 정보가 없는 쪽은 기록돼 있는 값을 그대로 쓰므로, 매수·매도 중 어느 쪽이 먼저 와도
    결과가 같고 여러 번 호출해도 된다.
    """
    row = conn.execute("SELECT * FROM trade_details WHERE id = ?", (detail_id,)).fetchone()
    entry_price, exit_price, quantity = row["entry_price"], row["exit_price"], row["quantity"]
    costs = 0.0
    filled = False
    for side, order_id in (("BUY", row["buy_order_id"]), ("SELL", row["sell_order_id"])):
        fill = conn.execute(
            "SELECT fill_price, filled_quantity, commission, tax FROM trades WHERE order_id = ? AND side = ? AND fill_price IS NOT NULL",
            (order_id, side),
        ).fetchone()
        if not fill:
            continue
        filled = True
        costs += (fill["commission"] or 0) + (fill["tax"] or 0)
        if side == "BUY":
            entry_price = fill["fill_price"]
        else:
            exit_price = fill["fill_price"]
            quantity = fill["filled_quantity"] or quantity
    # 매도가가 0(시세 불명)이면 매도 체결이 올 때까지 두고 본다
    if not filled or not exit_price or entry_price * quantity <= 0:
        return
    pnl = (exit_price - entry_price) * quantity - costs
    conn.execute(
        "UPDATE trade_details SET entry_price = ?, exit_price = ?, quantity = ?, pnl = ?, pnl_pct = ? WHERE id = ?",
        (entry_price, exit_price, quantity, pnl, pnl / (entry_price * quantity), detail_id),
    )


class TradeDB:
    def __init__(self):
        init_db()

    def record_entry(self, symbol: str, quantity: int, price: float, strategies: list[str], strategy: str = "", order_id: str | None = None):
        conn = get_conn()
        today = date.today().isoformat()
        signals_json = json.dumps(strategies)
        conn.execute(
            "INSERT INTO trades (trade_date, symbol, side, quantity, price, strategy_signals, order_id) VALUES (?, ?, 'BUY', ?, ?, ?, ?)",
            (today, symbol, quantity, price, signals_json, order_id),
        )
        conn.execute(
            "INSERT OR REPLACE INTO positions (symbol, quantity, avg_entry_price, entry_time, strategy_signals, high_water_price, strategy) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (symbol, quantity, price, datetime.now().isoformat(), signals_json, price, strategy),
        )
        conn.commit()
        conn.close()

    def record_exit(self, symbol: str, quantity: int, exit_price: float, reason: str, order_id: str | None = None):
        conn = get_conn()
        today = date.today().isoformat()
        pos = conn.execute("SELECT * FROM positions WHERE symbol = ?", (symbol,)).fetchone()
        if not pos:
            conn.close()
            return

        entry_price = pos["avg_entry_price"]
        pnl = (exit_price - entry_price) * quantity
        pnl_pct = (exit_price - entry_price) / entry_price
        entry_time = datetime.fromisoformat(pos["entry_time"])
        hold_minutes = (datetime.now() - entry_time).total_seconds() / 60

        # 포지션은 record_entry 에서만 생기므로 마지막 BUY 가 이 포지션의 매수 주문이다
        buy = conn.execute(
            "SELECT order_id FROM trades WHERE side = 'BUY' AND symbol = ? ORDER BY id DESC LIMIT 1", (symbol,)
        ).fetchone()
        conn.execute(
            "INSERT INTO trades (trade_date, symbol, side, quantity, price, strategy_signals, order_id) VALUES (?, ?, 'SELL', ?, ?, ?, ?)",
            (today, symbol, quantity, exit_price, pos["strategy_signals"], order_id),
        )
        detail_id = conn.execute(
            "INSERT INTO trade_details (trade_date, symbol, entry_price, exit_price, quantity, pnl, pnl_pct, hold_minutes, strategy_signals, exit_reason, entry_time, exit_time, buy_order_id, sell_order_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (today, symbol, entry_price, exit_price, quantity, pnl, pnl_pct, hold_minutes, pos["strategy_signals"], reason, pos["entry_time"], datetime.now().isoformat(),
             buy["order_id"] if buy else None, order_id),
        ).lastrowid
        conn.execute("DELETE FROM positions WHERE symbol = ?", (symbol,))
        conn.commit()
        # 매수 체결이 이미 와 있으면 반영한다. 실패해도 위의 매도 기록은 남는다.
        try:
            conn.execute("BEGIN IMMEDIATE")
            _apply_fills(conn, detail_id)
            conn.commit()
        except Exception as e:
            logger.warning("Fill recalculation failed for %s: %s", symbol, e)
        conn.close()

    def record_fill(self, order_id: str, fill_price: float, commission: float | None,
                    tax: float | None = None, filled_quantity: float | None = None) -> set[str]:
        """체결 정보를 저장하고 관련 손익 행을 다시 계산한다. 바뀐 행의 세션 날짜를 돌려준다."""
        conn = get_conn()
        conn.execute(
            "UPDATE trades SET fill_price = ?, commission = ?, tax = ?, filled_quantity = ? WHERE order_id = ?",
            (fill_price, commission, tax, filled_quantity, order_id),
        )
        rows = conn.execute(
            f"SELECT id, {SESSION_DATE_SQL} AS day FROM trade_details WHERE buy_order_id = ? OR sell_order_id = ?",
            (order_id, order_id),
        ).fetchall()
        for row in rows:
            _apply_fills(conn, row["id"])
        conn.commit()
        conn.close()
        return {row["day"] for row in rows}

    def update_high_water(self, symbol: str, price: float):
        conn = get_conn()
        conn.execute("UPDATE positions SET high_water_price = ? WHERE symbol = ?", (price, symbol))
        conn.commit()
        conn.close()

    def get_positions(self) -> list[dict]:
        conn = get_conn()
        rows = conn.execute("SELECT * FROM positions").fetchall()
        conn.close()
        return [dict(r) for r in rows]

    def remove_position(self, symbol: str):
        conn = get_conn()
        conn.execute("DELETE FROM positions WHERE symbol = ?", (symbol,))
        conn.commit()
        conn.close()

    def restore_position(self, symbol: str, held_quantity: float) -> dict | None:
        """DB 에서 빠진 봇 보유분을 positions 에 되살린다.

        최신 거래가 BUY 이고 그 수량이 실제 보유 수량과 0.001 이하로 같을 때만.
        그 외(직접 산 종목 등)는 건드리지 않고 None.
        """
        conn = get_conn()
        try:
            buy = conn.execute("SELECT * FROM trades WHERE symbol = ? ORDER BY id DESC LIMIT 1", (symbol,)).fetchone()
            if not buy or buy["side"] != "BUY" or round(abs(buy["quantity"] - held_quantity), 6) > 0.001:
                return None
            signals = json.loads(buy["strategy_signals"] or "[]")
            # trades.created_at 은 UTC, positions.entry_time 은 로컬 시각
            bought_at = datetime.fromisoformat(buy["created_at"]).replace(tzinfo=timezone.utc)
            position = {
                "symbol": symbol,
                "quantity": held_quantity,
                "avg_entry_price": buy["price"],
                "entry_time": bought_at.astimezone().replace(tzinfo=None).isoformat(),
                "strategy": signals[0] if signals else "",
            }
            conn.execute(
                "INSERT INTO positions (symbol, quantity, avg_entry_price, entry_time, strategy_signals, high_water_price, strategy) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (symbol, held_quantity, buy["price"], position["entry_time"], buy["strategy_signals"], buy["price"], position["strategy"]),
            )
            conn.commit()
            return position
        finally:
            conn.close()

    def update_position_quantity(self, symbol: str, quantity: float):
        conn = get_conn()
        conn.execute("UPDATE positions SET quantity = ? WHERE symbol = ?", (quantity, symbol))
        conn.commit()
        conn.close()

    def count_session_buys(self, symbol: str) -> int:
        conn = get_conn()
        count = conn.execute(
            f"SELECT COUNT(*) FROM trades WHERE side = 'BUY' AND symbol = ? AND {_CREATED_SESSION_DATE_SQL} = ?",
            (symbol, session_date()),
        ).fetchone()[0]
        conn.close()
        return count

    def count_session_strategy_buys(self, strategy: str) -> int:
        """전략은 strategy_signals 의 첫 항목(진입 전략)으로 센다."""
        conn = get_conn()
        count = conn.execute(
            f"SELECT COUNT(*) FROM trades WHERE side = 'BUY' AND json_extract(strategy_signals, '$[0]') = ? AND {_CREATED_SESSION_DATE_SQL} = ?",
            (strategy, session_date()),
        ).fetchone()[0]
        conn.close()
        return count

    def get_last_sell_time(self, symbol: str) -> float | None:
        """마지막 매도 시각(epoch 초). 매도 이력이 없으면 None."""
        conn = get_conn()
        row = conn.execute(
            "SELECT CAST(strftime('%s', MAX(created_at)) AS INTEGER) FROM trades WHERE side = 'SELL' AND symbol = ?",
            (symbol,),
        ).fetchone()
        conn.close()
        return row[0]

    def get_today_trades(self) -> list[dict]:
        conn = get_conn()
        today = session_date()
        rows = conn.execute(f"SELECT * FROM trade_details WHERE {SESSION_DATE_SQL} = ? ORDER BY exit_time DESC", (today,)).fetchall()
        conn.close()
        return [dict(r) for r in rows]

    def get_daily_summary(self, d: str | None = None) -> dict:
        conn = get_conn()
        d = d or session_date()
        rows = conn.execute(f"SELECT * FROM trade_details WHERE {SESSION_DATE_SQL} = ?", (d,)).fetchall()
        conn.close()
        if not rows:
            return {"trade_date": d, "total": 0, "wins": 0, "losses": 0, "even": 0, "net_pnl": 0, "net_pnl_pct": 0}
        trades = [dict(r) for r in rows]
        wins = [t for t in trades if t["pnl"] > 0]
        losses = [t for t in trades if t["pnl"] < 0]
        net_pnl = sum(t["pnl"] for t in trades)
        return {
            "trade_date": d,
            "total": len(trades),
            "wins": len(wins),
            "losses": len(losses),
            "even": len(trades) - len(wins) - len(losses),
            "win_rate": len(wins) / len(trades) if trades else 0,
            "net_pnl": net_pnl,
            "net_pnl_pct": sum(t["pnl_pct"] for t in trades) / len(trades) if trades else 0,
            "trades": trades,
        }

    def get_recent_strategy_performance(self, days: int = 5) -> list[dict]:
        conn = get_conn()
        rows = conn.execute(
            "SELECT * FROM strategy_performance ORDER BY trade_date DESC LIMIT ?",
            (days * 10,),
        ).fetchall()
        conn.close()
        return [dict(r) for r in rows]

    def save_strategy_weights(self, weights: dict[str, float]):
        conn = get_conn()
        for strategy, weight in weights.items():
            conn.execute(
                "INSERT OR REPLACE INTO strategy_weights (strategy, weight, updated_at) VALUES (?, ?, ?)",
                (strategy, weight, datetime.now().isoformat()),
            )
        conn.commit()
        conn.close()

    def get_strategy_weights(self) -> dict[str, float]:
        conn = get_conn()
        rows = conn.execute("SELECT strategy, weight FROM strategy_weights").fetchall()
        conn.close()
        if not rows:
            from config import DEFAULT_STRATEGY_WEIGHTS
            return dict(DEFAULT_STRATEGY_WEIGHTS)
        return {r["strategy"]: r["weight"] for r in rows}

    def save_daily_pnl(self, d: str, data: dict):
        conn = get_conn()
        conn.execute(
            "INSERT OR REPLACE INTO daily_pnl (trade_date, total_trades, winning_trades, losing_trades, gross_profit, gross_loss, net_pnl, net_pnl_pct, strategy_breakdown) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (d, data.get("total", 0), data.get("wins", 0), data.get("losses", 0),
             data.get("gross_profit", 0), data.get("gross_loss", 0),
             data.get("net_pnl", 0), data.get("net_pnl_pct", 0),
             json.dumps(data.get("strategy_breakdown", {}))),
        )
        conn.commit()
        conn.close()

    def has_daily_pnl(self, d: str) -> bool:
        conn = get_conn()
        row = conn.execute("SELECT 1 FROM daily_pnl WHERE trade_date = ?", (d,)).fetchone()
        conn.close()
        return row is not None

    def get_pnl_history(self, days: int = 30) -> list[dict]:
        conn = get_conn()
        rows = conn.execute(
            "SELECT * FROM daily_pnl ORDER BY trade_date DESC LIMIT ?", (days,)
        ).fetchall()
        conn.close()
        return [dict(r) for r in rows]

    def save_analyst_report(self, report: str, recommendations: str, applied: str):
        conn = get_conn()
        conn.execute(
            "INSERT INTO analyst_reports (report_date, analysis, recommendations, applied_changes) VALUES (?, ?, ?, ?)",
            (date.today().isoformat(), report, recommendations, applied),
        )
        conn.commit()
        conn.close()

    def save_weight_proposal(self, current: dict, proposed: dict, reason: str, analyst_report: str) -> int:
        conn = get_conn()
        cur = conn.execute(
            "INSERT INTO weight_proposals (proposal_date, current_weights, proposed_weights, reason, analyst_report) VALUES (?, ?, ?, ?, ?)",
            (date.today().isoformat(), json.dumps(current), json.dumps(proposed), reason, analyst_report),
        )
        pid = cur.lastrowid
        conn.commit()
        conn.close()
        return pid

    def get_pending_proposal(self) -> dict | None:
        conn = get_conn()
        row = conn.execute(
            "SELECT * FROM weight_proposals WHERE status = 'pending' ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
        conn.close()
        return dict(row) if row else None

    def resolve_proposal(self, proposal_id: int, status: str):
        conn = get_conn()
        conn.execute(
            "UPDATE weight_proposals SET status = ?, resolved_at = ? WHERE id = ?",
            (status, datetime.now().isoformat(), proposal_id),
        )
        conn.commit()
        conn.close()

    def save_review_actions(self, review_date: str, actions: list[dict]):
        conn = get_conn()
        for a in actions:
            key = a.get("action_key", a.get("key", ""))
            # 승인/거부했거나 구현이 시작된 항목은 그대로 둔다(승인이 다른 내용으로 옮겨가지 않게).
            cur = conn.execute(
                """INSERT INTO review_actions (review_date, action_key, title, description, priority) VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(review_date, action_key) DO UPDATE SET
                       title = excluded.title, description = excluded.description, priority = excluded.priority
                   WHERE review_actions.status = 'pending'
                     AND COALESCE(review_actions.implementation_status, 'none') = 'none'""",
                (review_date, key, a["title"], a.get("description", ""), a.get("priority", "medium")),
            )
            if cur.rowcount == 0:
                logger.warning("review action %s/%s already decided, not overwritten", review_date, key)
        conn.commit()
        conn.close()

    def get_review_actions(self, review_date: str) -> list[dict]:
        conn = get_conn()
        rows = conn.execute(
            "SELECT * FROM review_actions WHERE review_date = ? ORDER BY CASE priority WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END",
            (review_date,),
        ).fetchall()
        conn.close()
        return [dict(r) for r in rows]

    def replace_pending_review_actions(self, review_date: str, actions: list[dict]) -> bool:
        """날짜의 항목을 리뷰 파일 내용과 맞춘다. 결정했거나 구현이 시작된 항목이 있으면 두고 False."""
        old = self.get_review_actions(review_date)
        if any(a["status"] != "pending" or a.get("implementation_status") not in (None, "none") for a in old):
            return False

        def signature(items):
            return sorted((a["action_key"], a["title"], a.get("description"), a.get("priority")) for a in items)

        actions = list({a["action_key"]: a for a in actions}.values())
        if signature(old) != signature(actions):
            conn = get_conn()
            conn.execute("DELETE FROM review_actions WHERE review_date = ? AND status = 'pending'", (review_date,))
            conn.commit()
            conn.close()
            self.save_review_actions(review_date, actions)
        return True

    def resolve_review_action(self, action_id: int, status: str):
        conn = get_conn()
        conn.execute(
            "UPDATE review_actions SET status = ?, resolved_at = ? WHERE id = ?",
            (status, datetime.now().isoformat(), action_id),
        )
        # 전송한 뒤에 결정이 바뀌면 다시 보내야 한다
        conn.execute(
            "DELETE FROM review_submissions WHERE review_date = (SELECT review_date FROM review_actions WHERE id = ?)",
            (action_id,),
        )
        conn.commit()
        conn.close()

    def mark_review_submitted(self, review_date: str):
        conn = get_conn()
        conn.execute(
            "INSERT OR REPLACE INTO review_submissions (review_date, submitted_at) VALUES (?, ?)",
            (review_date, datetime.now().isoformat()),
        )
        conn.commit()
        conn.close()

    def get_review_submitted_at(self, review_date: str) -> str | None:
        conn = get_conn()
        row = conn.execute("SELECT submitted_at FROM review_submissions WHERE review_date = ?", (review_date,)).fetchone()
        conn.close()
        return row["submitted_at"] if row else None

    def update_implementation_status(self, action_id: int, status: str, pr_number: int | None = None, branch_name: str | None = None, note: str | None = None, commit_sha: str | None = None):
        """status: none, queued, implementing, pr_created, partial, merged, reverted, skipped.

        merged 는 pr_number 나 commit_sha 가 (이번 호출 또는 기존 행에) 없으면 sqlite3.IntegrityError.
        """
        conn = get_conn()
        updates = ["implementation_status = ?"]
        params: list = [status]
        if pr_number is not None:
            updates.append("pr_number = ?")
            params.append(pr_number)
        if branch_name is not None:
            updates.append("branch_name = ?")
            params.append(branch_name)
        if note is not None:
            updates.append("implementation_note = ?")
            params.append(note)
        if commit_sha is not None:
            updates.append("commit_sha = ?")
            params.append(commit_sha)
        params.append(action_id)
        conn.execute(f"UPDATE review_actions SET {', '.join(updates)} WHERE id = ?", params)
        conn.commit()
        conn.close()

    def get_pending_implementations(self, review_date: str) -> list[dict]:
        conn = get_conn()
        rows = conn.execute(
            "SELECT * FROM review_actions WHERE review_date = ? AND status = 'approved' AND implementation_status IN ('none', 'queued') ORDER BY CASE priority WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END",
            (review_date,),
        ).fetchall()
        conn.close()
        return [dict(r) for r in rows]

    def get_implementation_summary(self, review_date: str) -> list[dict]:
        conn = get_conn()
        rows = conn.execute(
            "SELECT id, action_key, title, description, priority, status, implementation_status, pr_number, branch_name, implementation_note, commit_sha FROM review_actions WHERE review_date = ? ORDER BY CASE priority WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END",
            (review_date,),
        ).fetchall()
        conn.close()
        return [dict(r) for r in rows]
