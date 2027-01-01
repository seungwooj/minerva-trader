---
name: backtest
description: 과거 1분봉으로 minerva-trader 의 현재 매매 규칙을 재생하고, 손절·익절·한도 같은 설정값을 바꿨을 때와 비교하는 절차. 전략 성과 검증, 매매 기준 변경 검토에 쓴다.
---

# 백테스트

실제 거래 루프를 과거 시세로 돌린다. 운영 DB, 주문, Slack에는 영향이 없다.

## 1. 시세 수집

봇이 실행 중이고 장이 닫혀 있을 때만 된다. 봇의 토큰을 쓰므로 토스 API를 따로 부르지 않는다.

```bash
.venv/bin/python -m backtest.collect --days 20
```

요청이 수천 건이라 오래 걸린다. 백그라운드로 돌리고 개장 전에 끝낸다. 중단해도 다시 실행하면 이어서 받는다.

## 2. 실행

```bash
.venv/bin/python -m backtest.run
.venv/bin/python -m backtest.run --set STOP_LOSS_PCT=-0.02
```

- `--set`은 그 실행에만 적용된다. 이름은 `config.py`와 같고, 묶음 값은 `TAKE_PROFIT_PCT.rsi_momentum=0.03`처럼 쓴다.
- 손절 기준은 `STOP_LOSS_PCT`(장중, 다음 개장)와 `OVERNIGHT_SELL_LOSS_PCT`(마감 전)로 나뉘어 있다.
- 결과는 `data/backtest/results/`에 저장된다.

## 3. 해석

- "평균의 95% 구간"이 0을 포함하면 수익이 난다거나 손해라고 말하지 않는다.
- 여러 값을 시험해 가장 좋은 것을 고르면 우연히 좋은 값이 뽑히기 쉽다. `--start`, `--end`로 기간을 나눠, 고를 때 쓰지 않은 기간에서도 나은지 확인한다. 몇 개를 시험했는지도 보고한다.
- 수수료와 슬리피지는 가정이다. 실제 체결 기록(`trades.commission`, `fill_price`)이 쌓이면 그 값으로 바꾼다.
- 한계를 함께 적는다: 종목은 수집 시점의 거래대금 상위에서 골라 지금 인기 있는 쪽으로 치우친다. 판단은 1분 간격이다.

## 4. 다음 단계

결과가 좋아도 매매 기준을 바로 바꾸지 않는다. 값과 근거를 제안하고 사용자가 승인하면 `ship-fix` 절차로 반영한다.

공개된 곳(이슈, PR)에는 비율만 적고 계좌 금액은 적지 않는다.
