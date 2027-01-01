"""strategy_performance.avg_pnl_pct 재계산.

기존 행에는 거래당 평균 손익(USD)이 저장되어 있다. trade_details 의 pnl_pct
(비율, -0.01 = -1%) 평균으로 다시 채운다. 여러 번 실행해도 결과가 같다.

사용: python scripts/recalc_strategy_avg_pnl.py [--db 경로]          # 변경 내용만 출력
      python scripts/recalc_strategy_avg_pnl.py [--db 경로] --apply  # 저장
"""
import argparse
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import DB_PATH  # noqa: E402
from core.database import SESSION_DATE_SQL  # noqa: E402


def recalc(db_path: Path, apply: bool) -> None:
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=rw", uri=True)

    # PerformanceTracker 와 같은 기준: 세션 날짜 + 첫 번째 전략
    pcts: dict = {}
    for day, signals, pnl_pct in conn.execute(
        f"SELECT {SESSION_DATE_SQL}, strategy_signals, pnl_pct FROM trade_details"
    ):
        names = json.loads(signals or "[]")
        pcts.setdefault((day, names[0] if names else "unknown"), []).append(pnl_pct or 0)

    updated = skipped = 0
    rows = conn.execute(
        "SELECT id, trade_date, strategy, trades_taken, avg_pnl_pct FROM strategy_performance ORDER BY trade_date, strategy"
    ).fetchall()
    for row_id, day, strategy, taken, old in rows:
        values = pcts.get((day, strategy))
        if not values:
            print(f"SKIP {day} {strategy}: trade_details 에 거래 없음")
            skipped += 1
            continue
        new = sum(values) / len(values)
        note = "" if len(values) == taken else f"  (주의: 저장된 건수 {taken}, 현재 {len(values)})"
        print(f"{day} {strategy}: {old:.6f} -> {new:.6f} ({new * 100:+.2f}%){note}")
        if apply:
            conn.execute("UPDATE strategy_performance SET avg_pnl_pct = ? WHERE id = ?", (new, row_id))
        updated += 1

    conn.commit()
    conn.close()
    print(f"{'저장' if apply else '저장 안 함 (--apply 필요)'}: {updated}행, 건너뜀 {skipped}행")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", type=Path, default=DB_PATH)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    recalc(args.db, args.apply)
