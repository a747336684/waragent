"""场景经济平衡自检（施工文档 11.13）。

验收条件（默认场景）：所有国家全 HOLD 连续推进 50 回合后：

1. 不得出现 `economy.fiscal_crisis`；
2. 不得出现 `economy.famine`；
3. 各国每回合净收入极差不超过 3 倍。

本模块只跑 UPKEEP（经济）阶段：全 HOLD 下无战斗、无动员、无外交变更，
经济是唯一会持续改变国家数值的阶段，因此不需要 LLM 与数据库就能离线自检。
命令行入口：`python scripts/balance_check.py`。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from app.domain.models import Simulation
from app.domain.world import WorldState
from app.engine.economy import apply_upkeep
from app.scenarios.loader import load_scenario

DEFAULT_TURNS = 50
MAX_INCOME_SPREAD = 3.0


def default_scenario_path() -> Path:
    """返回唯一默认场景真源：项目根目录的 ``scenarios/default_world.yaml``。"""
    path = Path(__file__).resolve().parents[3] / "scenarios" / "default_world.yaml"
    if not path.is_file():
        raise FileNotFoundError(f"default scenario source is missing: {path}")
    return path


@dataclass
class BalanceReport:
    turns: int
    famine_events: list[tuple[int, str]] = field(default_factory=list)
    fiscal_crisis_events: list[tuple[int, str]] = field(default_factory=list)
    income_by_country: dict[str, int] = field(default_factory=dict)
    treasury_by_country: dict[str, int] = field(default_factory=dict)
    food_by_country: dict[str, int] = field(default_factory=dict)

    @property
    def income_spread(self) -> float:
        values = [v for v in self.income_by_country.values()]
        if not values:
            return 0.0
        lo, hi = min(values), max(values)
        if lo <= 0:
            return float("inf")
        return hi / lo

    @property
    def violations(self) -> list[str]:
        out: list[str] = []
        if self.famine_events:
            out.append(
                f"出现 {len(self.famine_events)} 次 economy.famine（首次："
                f"turn {self.famine_events[0][0]} / {self.famine_events[0][1]}）"
            )
        if self.fiscal_crisis_events:
            out.append(
                f"出现 {len(self.fiscal_crisis_events)} 次 economy.fiscal_crisis（首次："
                f"turn {self.fiscal_crisis_events[0][0]} / {self.fiscal_crisis_events[0][1]}）"
            )
        negatives = [cid for cid, v in self.treasury_by_country.items() if v < 0]
        negatives += [cid for cid, v in self.food_by_country.items() if v < 0]
        if negatives:
            out.append(f"出现负值存量：{sorted(set(negatives))}")
        if self.income_spread > MAX_INCOME_SPREAD:
            out.append(f"收入极差 {self.income_spread:.2f}× 超过 {MAX_INCOME_SPREAD:.0f}×")
        return out

    @property
    def ok(self) -> bool:
        return not self.violations


def run_balance_check(
    scenario_path: str | Path | None = None, turns: int = DEFAULT_TURNS
) -> BalanceReport:
    """加载场景，全 HOLD 跑 `turns` 回合 UPKEEP，返回自检报告。"""
    path = Path(scenario_path) if scenario_path else default_scenario_path()
    scenario = load_scenario(path).scenario
    sim = Simulation(
        id="balance-check",
        scenario_id=scenario.scenario_id,
        random_seed=scenario.random_seed,
    )
    world = WorldState.from_scenario(sim, scenario)

    report = BalanceReport(turns=turns)
    for turn in range(1, turns + 1):
        world, events = apply_upkeep(world, turn, seq_start=0)
        for ev in events:
            actor = ev.actor_country_ids[0] if ev.actor_country_ids else "?"
            if ev.type == "economy.famine":
                report.famine_events.append((turn, actor))
            elif ev.type == "economy.fiscal_crisis":
                report.fiscal_crisis_events.append((turn, actor))

    for cid, country in sorted(world.countries.items()):
        report.income_by_country[cid] = country.income_per_turn
        report.treasury_by_country[cid] = country.treasury
        report.food_by_country[cid] = country.food_stock
    return report


def format_report(report: BalanceReport) -> str:
    lines = [f"# 平衡自检（全 HOLD {report.turns} 回合）"]
    for cid in sorted(report.income_by_country):
        lines.append(
            f"  {cid:<12} income/turn={report.income_by_country[cid]:>6}"
            f"  treasury={report.treasury_by_country[cid]:>8}"
            f"  food={report.food_by_country[cid]:>8}"
        )
    lines.append(f"  famine 次数 = {len(report.famine_events)}")
    lines.append(f"  fiscal_crisis 次数 = {len(report.fiscal_crisis_events)}")
    lines.append(f"  收入极差 = {report.income_spread:.2f}× (上限 {MAX_INCOME_SPREAD:.0f}×)")
    if report.ok:
        lines.append("RESULT: OK")
    else:
        lines.append("RESULT: FAILED")
        lines.extend(f"  - {v}" for v in report.violations)
    return "\n".join(lines)


__all__ = [
    "BalanceReport",
    "DEFAULT_TURNS",
    "MAX_INCOME_SPREAD",
    "default_scenario_path",
    "format_report",
    "run_balance_check",
]
