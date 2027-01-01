---
name: ship-fix
description: minerva-trader 코드를 고쳐 배포하는 절차. 버그 수정, 승인된 리뷰 항목 구현, data/impl_tasks 의 작업 파일 처리, 되돌리기, 머지 후 봇 재시작과 동작 확인에 쓴다. 분석만 하거나 상태만 조회할 때는 쓰지 않는다.
---

# 수정과 배포

## 1. 무엇을 고칠지 확정

- 대시보드에서 온 작업은 `data/impl_tasks/{날짜}_rec_{N}.md`, 되돌리기는 `..._revert.md`에 있다.
- 시작 전에 이미 고쳐졌는지 코드와 PR 목록(`gh pr list --state all`)에서 확인한다. 이미 됐으면 만들지 말고 그렇게 알린다.
- 매매 조건이나 숫자가 바뀌는데 지시에 그 값이 없으면, 구현 전에 값을 제안하고 답을 받는다.
- 되돌리기는 작업 파일의 Dependencies를 먼저 본다. 다른 항목과 겹치면 되돌린 뒤의 전체 동작까지 확인한다.

## 2. 브랜치와 수정

- 항목마다 브랜치와 PR을 따로 만든다. 작업 파일에 브랜치 이름이 있으면 그대로 쓴다.
- 봇은 메인 작업 폴더에서 돌고 있다. 브랜치 작업은 `git worktree`로 다른 폴더에서 한다.
- `git add -A`를 쓰지 않고 바꾼 파일만 올린다.
- 실제 주문, Slack 전송, 토큰 발급이 일어나지 않게 가짜 클라이언트와 임시 DB로 테스트한다. 운영 DB로 시험해야 하면 복사본을 쓴다.

## 3. PR

- 본문에 문제, 바꾼 내용, 확인한 방법과 결과, 확인하지 못한 것을 적는다.
- 리뷰 항목이면 `review_actions`의 상태를 `pr_created`와 PR 번호로 바꾼다 (`TradeDB.update_implementation_status`).
- 머지는 사용자가 한다. 사용자가 시켰을 때만 `gh pr merge N --merge`를 실행한다.

## 4. 배포 (머지한 뒤)

1. DB 구조가 바뀌면 먼저 `data/backup/`에 `sqlite3 data/minerva.db ".backup ..."`로 백업한다.
2. 메인 작업 폴더에서 `git pull --ff-only`를 실행한다.
3. 봇을 다시 띄운다. PID가 이 봇의 것인지 확인하고 `kill -9`로 멈춘다.

```bash
source .venv/bin/activate && P=$(cat data/minerva.pid) && ps -o command= -p $P | grep -q 'main.py' && kill -9 $P && sleep 3 && { nohup python main.py > /dev/null 2>&1 & disown; }
```

장중이면 재시작하는 동안 손절 감시가 멈춘다. 재시작은 짧게 끝내고 바로 확인한다.

## 5. 확인

- 프로세스가 하나인지 본다: `pgrep -f '[Pp]ython main\.py$' | wc -l` (`main.py`로만 찾으면 로그를 기다리는 셸도 함께 세어진다)
- 재시작한 뒤의 로그에 `ERROR`, `Traceback`이 없고 다음 개장 시각 또는 거래 루프 시작이 찍혔는지 본다.
- 바꾼 기능을 API로 호출한다. 대시보드가 바뀌었으면 화면까지 본다. API가 정상이어도 화면은 비어 있을 수 있다.
- 리뷰 항목이면 상태를 `merged`와 PR 번호로 바꾼다.

## 6. 보고

무엇이 바뀌었는지, 무엇으로 확인했는지, 실제 거래에서만 확인할 수 있는 것은 무엇인지 적는다.
