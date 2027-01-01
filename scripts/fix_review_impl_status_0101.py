#!/usr/bin/env python
"""1/1 리뷰 #11 데이터 정리 (1회 실행).

- 12/30 "마감 전 전량 청산 보장" 승인 건 폐기(skipped): 전량 마감 청산은 없앴다.
- 12/31 merged 중 일부만 구현된 2건을 partial 로 정정.

기본은 조회만 한다. --apply 를 줘야 쓴다. 다시 실행해도 같은 행을 두 번 바꾸지 않는다.
RSI 신뢰도 하한 건은 실행 시점의 코드에 맞춰 둘 중 하나를 고른다.
    --rsi-floor-missing    RSI 50 돌파 경로에 아직 하한이 없다 → partial
    --rsi-floor-pr N       하한을 추가한 PR 이 머지됐다 → merged (PR #N)
"""
import argparse
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from core import database  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", default=str(database.DB_PATH))
    parser.add_argument("--apply", action="store_true")
    rsi = parser.add_mutually_exclusive_group(required=True)
    rsi.add_argument("--rsi-floor-missing", action="store_true")
    rsi.add_argument("--rsi-floor-pr", type=int)
    args = parser.parse_args()

    if not Path(args.db).exists():
        sys.exit(f"DB not found: {args.db}")

    if args.rsi_floor_pr:
        rsi_fix = ("merged", args.rsi_floor_pr, f"RSI 50 돌파 경로의 50% 하한은 PR #{args.rsi_floor_pr} 에서 추가")
    else:
        rsi_fix = ("partial", None, "50% 하한이 과매도 반등 경로에만 있고 RSI 50 돌파 경로에는 없음")

    # (review_date, action_key, 제목에 있어야 하는 말, 현재 상태, 새 상태, PR, 메모)
    targets = [
        ("2026-12-30", "guarantee_eod_liquidation", "전량 청산", "none", "skipped", None,
         "폐기: 전량 마감 청산을 없애기로 결정"),
        ("2026-12-31", "rec_2", "RSI", "merged", *rsi_fix),
        ("2026-12-31", "rec_5", "Reconciliation", "merged", "partial", None,
         "DB에만 있는 포지션 제거와 수량 갱신은 구현. 증권사에만 있는 보유분의 DB 추가는 미구현(로그만 남김)"),
    ]

    if args.apply:
        database.DB_PATH = Path(args.db)
        database.init_db()  # commit_sha 컬럼과 merged 근거 트리거
    conn = sqlite3.connect(args.db)  # --apply 없이는 SELECT 만 한다

    failed = False
    with conn:
        for review_date, key, word, current, new, pr_number, note in targets:
            row = conn.execute(
                "SELECT id, title, status, COALESCE(implementation_status, 'none') FROM review_actions "
                "WHERE review_date = ? AND action_key = ?",
                (review_date, key),
            ).fetchone()
            label = f"{review_date} {key}"
            if not row or word not in row[1]:
                print(f"FAIL  {label}: 대상 행이 없거나 제목이 다름 ({row})")
                failed = True
                continue
            action_id, title, status, impl = row
            if impl != current:
                print(f"SKIP  {label} (id={action_id}): implementation_status={impl}, 예상={current}")
                continue
            if args.apply:
                conn.execute(
                    "UPDATE review_actions SET implementation_status = ?, implementation_note = ?, "
                    "pr_number = COALESCE(?, pr_number) WHERE id = ?",
                    (new, note, pr_number, action_id),
                )
            print(f"{'DONE' if args.apply else 'PLAN'}  {label} (id={action_id}, status={status}): {impl} -> {new} | {title}")
    conn.close()

    if not args.apply:
        print("조회만 했음. 적용하려면 --apply")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
