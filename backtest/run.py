"""백테스트 실행.

    python -m backtest.run                                         # 현재 설정
    python -m backtest.run --set STOP_LOSS_PCT=-0.02               # 현재 설정과 비교
    python -m backtest.run --set TAKE_PROFIT_PCT.rsi_momentum=0.03 --set MAX_POSITIONS=5

--set 은 이 실행에만 적용되고 config.py 는 바뀌지 않는다.
"""
from __future__ import annotations

import argparse
import json
import multiprocessing
import sys
from datetime import datetime
from pathlib import Path

from backtest.report import Costs, build, to_markdown
from backtest.store import DEFAULT_PATH, CandleStore

RESULTS_DIR = Path(__file__).resolve().parent.parent / "data" / "backtest" / "results"


def parse_override(text: str) -> tuple[str, object]:
    key, sep, raw = text.partition("=")
    if not sep or not key:
        raise argparse.ArgumentTypeError(f"KEY=VALUE 형식이 아닙니다: {text}")
    try:
        return key, json.loads(raw)
    except json.JSONDecodeError:
        raise argparse.ArgumentTypeError(f"값은 JSON 이어야 합니다 (예: -0.02, null, [\"vwap_reversion\"]): {raw}")


def apply_overrides(config, overrides: dict[str, object]):
    """config 모듈의 값을 바꾼다. 다른 모듈이 값을 가져가기 전에 불러야 한다."""
    for key, value in overrides.items():
        name, _, item = key.partition(".")
        if not name.isupper() or not hasattr(config, name):
            raise ValueError(f"config.py 에 없는 설정: {name}")
        current = getattr(config, name)
        if item:
            if not isinstance(current, dict) or item not in current:
                raise ValueError(f"{name} 에 없는 항목: {item}")
            value = {**current, item: value}
        elif isinstance(current, (set, frozenset)):
            value = type(current)(value)
        elif isinstance(current, dict):
            raise ValueError(f"{name} 은 {name}.항목=값 으로 지정하세요")
        setattr(config, name, value)


def _replay_variant(args: tuple) -> dict:
    """설정마다 새 프로세스에서 돈다. 봇 모듈은 import 할 때 설정값을 복사해 가기 때문이다."""
    db_path, overrides, start, end = args
    import config
    config.DISABLED_STRATEGIES = {"vwap_reversion"}  # 운영에서는 꺼진 장중 전략을 시험하는 도구다
    apply_overrides(config, overrides)
    from backtest.replay import Session, replay
    store = CandleStore(db_path)
    try:
        sessions = [Session(*row) for row in store.sessions() if start <= row[0] <= end]
        # 개장 전 봉까지 읽는다. 수집기는 개장 30분 전부터 저장한다
        return replay(sessions, lambda s: store.load_bars(s.open_ts - 3600, s.close_ts), store.names())
    finally:
        store.close()


def run(db_path: str, overrides: dict[str, object], costs: Costs, start: str = "0000", end: str = "9999") -> str:
    store = CandleStore(db_path)
    dates = [row[0] for row in store.sessions() if start <= row[0] <= end]
    store.close()
    if not dates:
        raise ValueError("해당 기간의 시세가 없습니다. 먼저 python -m backtest.collect 로 받으세요")
    variants = {"현재 설정": {}}
    if overrides:
        variants[", ".join(f"{k}={json.dumps(v, ensure_ascii=False)}" for k, v in overrides.items())] = overrides
    with multiprocessing.get_context("spawn").Pool(len(variants), maxtasksperchild=1) as pool:
        results = pool.map(_replay_variant, [(db_path, o, start, end) for o in variants.values()], chunksize=1)
    reports = {name: build(result, costs) for name, result in zip(variants, results)}
    return to_markdown(reports, costs, f"{dates[0]} ~ {dates[-1]} (뉴욕 날짜, 거래일 {len(dates)}일)")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="수집한 1분봉으로 현재 매매 규칙을 재생한다")
    parser.add_argument("--set", dest="overrides", action="append", type=parse_override, default=[], metavar="KEY=VALUE")
    parser.add_argument("--start", default="0000", help="시작 날짜 (뉴욕, YYYY-MM-DD)")
    parser.add_argument("--end", default="9999", help="끝 날짜")
    parser.add_argument("--commission", type=float, default=Costs.commission, help="편도 수수료 비율")
    parser.add_argument("--slippage", type=float, default=Costs.slippage, help="편도 슬리피지 비율")
    parser.add_argument("--db", default=str(DEFAULT_PATH))
    args = parser.parse_args(argv)
    try:
        text = run(args.db, dict(args.overrides), Costs(args.commission, args.slippage), args.start, args.end)
    except ValueError as e:
        print(f"오류: {e}", file=sys.stderr)
        return 1
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = RESULTS_DIR / f"{datetime.now():%Y%m%d_%H%M%S}.md"
    path.write_text(text, encoding="utf-8")
    print(text)
    print(f"저장: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
