"""백테스트 결과 집계. 수수료와 슬리피지를 뺀 거래당 수익률로 계산한다.

계좌 크기가 드러나지 않도록 금액이 아니라 비율만 쓴다.
"""
from __future__ import annotations

import random
import re
from dataclasses import dataclass
from statistics import mean, median


@dataclass(frozen=True)
class Costs:
    """편도 비율. commission 0.001 = 0.1%, slippage 0.0005 = 0.05%."""
    commission: float = 0.001
    slippage: float = 0.0005

    def net_return(self, entry: float, exit_: float) -> float:
        paid = entry * (1 + self.slippage) * (1 + self.commission)
        received = exit_ * (1 - self.slippage) * (1 - self.commission)
        return received / paid - 1


def exit_kind(reason: str) -> str:
    """'stop_loss (-1.20%)' → 'stop_loss', 'strategy_sell/ema_crossover (2.10%)' → 'strategy_sell'."""
    return re.split(r"[ (/]", reason or "unknown", maxsplit=1)[0]


def summarize(returns: list[float]) -> dict:
    """거래당 순수익률 목록의 요약. returns 는 청산 순서."""
    if not returns:
        return {"trades": 0}
    gains = sum(r for r in returns if r > 0)
    losses = -sum(r for r in returns if r < 0)
    total = peak = drawdown = 0.0
    for r in returns:
        total += r
        peak = max(peak, total)
        drawdown = min(drawdown, total - peak)
    return {
        "trades": len(returns),
        "win_rate": sum(r > 0 for r in returns) / len(returns),
        "mean": mean(returns),
        "median": median(returns),
        "sum": total,
        "profit_factor": gains / losses if losses else None,
        "max_drawdown": drawdown,
    }


def mean_interval(by_session: dict[str, list[float]], rounds: int = 2000, seed: int = 0) -> tuple[float, float] | None:
    """거래당 평균의 95% 구간. 같은 날의 거래는 함께 움직이므로 거래가 아니라 세션을 다시 뽑는다."""
    groups = [g for g in by_session.values() if g]
    if len(groups) < 5:
        return None
    rng = random.Random(seed)
    means = []
    for _ in range(rounds):
        picked = rng.choices(groups, k=len(groups))
        means.append(sum(map(sum, picked)) / sum(map(len, picked)))
    means.sort()
    return means[int(rounds * 0.025)], means[int(rounds * 0.975)]


def build(result: dict, costs: Costs) -> dict:
    """replay() 의 결과를 집계한다."""
    groups: dict[str, dict[str, list[float]]] = {"strategy": {}, "exit": {}, "session": {}}
    returns, gross = [], []
    for t in result["trades"]:
        r = costs.net_return(t["entry_price"], t["exit_price"])
        returns.append(r)
        gross.append(t["exit_price"] / t["entry_price"] - 1)
        for group, key in (("strategy", t["strategy"]), ("exit", exit_kind(t["exit_reason"])), ("session", t["session"])):
            groups[group].setdefault(key, []).append(r)
    held = [costs.net_return(p["entry_price"], p["last_price"]) for p in result["open_positions"]]
    return {
        "total": summarize(returns),
        "gross_mean": mean(gross) if gross else None,
        "mean_interval": mean_interval(groups["session"]),
        "open": {"positions": len(held), "mean": mean(held) if held else None},
        **{f"by_{name}": {k: summarize(v) for k, v in sorted(values.items())} for name, values in groups.items()},
    }


def _pct(value: float | None) -> str:
    return "-" if value is None else f"{value * 100:+.2f}%"


def _row(name: str, s: dict) -> str:
    if not s["trades"]:
        return f"| {name} | 0 | - | - | - | - | - | - |"
    factor = "-" if s["profit_factor"] is None else f"{s['profit_factor']:.2f}"
    return (f"| {name} | {s['trades']} | {s['win_rate'] * 100:.0f}% | {_pct(s['mean'])} | {_pct(s['median'])} | {_pct(s['sum'])} "
            f"| {factor} | {_pct(s['max_drawdown'])} |")


_HEADER = ("| {} | 거래 | 승률 | 평균 | 중앙값 | 합계 | 손익비 | 최대 낙폭 |\n"
           "|---|---|---|---|---|---|---|---|")


def _interval_text(report: dict) -> str:
    interval = report["mean_interval"]
    if interval is None:
        return "거래일이 5일 미만이라 계산하지 않음"
    verdict = "0을 포함하므로 손익 방향을 말할 수 없음" if interval[0] <= 0 <= interval[1] else "0을 포함하지 않음"
    return f"{_pct(interval[0])} ~ {_pct(interval[1])} ({verdict})"


def to_markdown(reports: dict[str, dict], costs: Costs, period: str) -> str:
    """이름 → 집계. 여러 개면 전체 표에서 나란히 비교된다."""
    lines = ["# 백테스트 결과", "", f"- 기간: {period}",
             f"- 비용(편도): 수수료 {costs.commission * 100:.3f}%, 슬리피지 {costs.slippage * 100:.3f}%",
             "- 수익률은 비용을 뺀 거래당 값이고, 합계와 낙폭은 거래마다 같은 금액을 넣었을 때의 단순 합이다.", "",
             "## 전체", "", _HEADER.format("설정")]
    lines += [_row(name, r["total"]) for name, r in reports.items()]
    for name, r in reports.items():
        lines += ["", f"## {name}", "",
                  f"- 비용을 빼기 전 평균: {_pct(r['gross_mean'])}",
                  f"- 평균의 95% 구간: {_interval_text(r)}",
                  f"- 끝까지 보유: {r['open']['positions']}개, 평균 {_pct(r['open']['mean'])} (위 표에는 없음)"]
        for key, title in (("by_strategy", "전략"), ("by_exit", "청산 사유"), ("by_session", "세션 (KST 마감일)")):
            lines += ["", _HEADER.format(title), *(_row(k, s) for k, s in r[key].items())]
    return "\n".join(lines) + "\n"
