# rec_3: SELL 게이트 경로 검증 결과

검증일: 2026-12-31

## 검증 대상
MIN_SELL_PROFIT_PCT(2%)가 모든 strategy_sell 경로에 적용되는지 확인

## SELL 경로 분석 (`agents/trading.py`)

| 경로 | 위치 | MIN_SELL_PROFIT_PCT | 판정 |
|------|------|---------------------|------|
| stop_loss | L392 | 미적용 (손절 무조건 실행) | 정상 |
| take_profit (고정) | L406 | 미적용 (이미 수익 확정) | 정상 |
| trailing_stop | L416 | 미적용 (수익 구간 하락) | 정상 |
| **strategy_sell** | **L433-443** | **적용됨 (L435)** | **정상** |
| closing_sell | L620 | 미적용 (장 마감 필수) | 정상 |
| overnight_sell | L581-609 | 미적용 (오버나잇 조건별) | 정상 |

## strategy_sell 게이트 로직 (L433-443)
```python
if any(s.action == "SELL" for s in signals):
    sell_sig = next(s for s in signals if s.action == "SELL")
    if pnl_pct < MIN_SELL_PROFIT_PCT:
        logger.info("SELL signal ignored: pnl < min sell threshold")
        continue
    executor.execute_sell(symbol, quantity, current_price, f"strategy_sell/{sell_sig.strategy}")
```

## 결론
- 모든 SELL 경로에서 MIN_SELL_PROFIT_PCT가 올바르게 적용됨
- strategy_sell만 게이트 적용, 나머지는 독립적 조건으로 매도 (게이트 불필요)
- SPCX 사례 (12/31 리뷰 지적): hotfix 이전 shutdown 매도로 발생, 현재 코드는 정상
- 코드 변경 불필요
