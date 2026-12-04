"""咨询线与成本估算单测（施工步骤 6 / §8.2 / §8.3）。"""
from __future__ import annotations

import math
import os

from app.domain.commands import MilitaryCommand, TurnCommandSet
from app.domain.court_memos import AdvisoryLimits, LimitSource
from app.domain.enums import MilitaryAction, SimulationStatus
from app.domain.execution import AdvisoryLine, LineStatus
from app.domain.models import Simulation
from app.domain.world import WorldState
from app.engine.court_limits import (
    CommandCostEstimator,
    LimitComparisonService,
    action_id_for,
    measure_actual_cost,
    snapshot_resources,
)
from app.scenarios.loader import load_scenario

SCENARIO = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
    "scenarios", "default_world.yaml",
)
CID = "asteria"


def _world() -> WorldState:
    lr = load_scenario(SCENARIO)
    sim = Simulation(
        id="sim_limits", scenario_id=lr.scenario.scenario_id,
        status=SimulationStatus.RUNNING, current_turn=0,
        max_turns=lr.scenario.max_turns or 50,
        random_seed=lr.scenario.random_seed,
    )
    return WorldState.from_scenario(sim, lr.scenario)


def _cmd(*mils: MilitaryCommand, cid: str = CID, turn: int = 1) -> TurnCommandSet:
    return TurnCommandSet(
        turn=turn, country_id=cid, military=list(mils),
        source_agent_call_id="ac_test",
    )


def _limits(
    *, gold=None, manpower=None, food=None, interior=None, stability=None,
    src=LimitSource.MEMO,
) -> AdvisoryLimits:
    """构造一份咨询线；未给值的维度一律标 UNKNOWN。"""
    return AdvisoryLimits(
        finance_gold=gold, finance_manpower=manpower, finance_food=food,
        finance_source=src if gold is not None else LimitSource.UNKNOWN,
        interior_manpower=interior,
        interior_source=src if interior is not None else LimitSource.UNKNOWN,
        stability_cost=stability,
        stability_cost_source=(
            src if stability is not None else LimitSource.UNKNOWN
        ),
    )


def test_action_id_format_is_stable():
    got = action_id_for(CID, 1, 0, MilitaryAction.MOBILIZE)
    assert got == "asteria:t1:mil0:MOBILIZE"


def test_mobilize_cost_mirrors_engine_formula():
    """估算器必须与 mobilization.py 的公式逐步一致，否则越线判定失真。"""
    w = _world()
    mc = w.military_constants
    c = w.countries[CID]
    cost = CommandCostEstimator().estimate(
        _cmd(MilitaryCommand(action=MilitaryAction.MOBILIZE, commitment=0.5)), w,
    )
    ratio = max(mc.mobilize_ratio_min, min(mc.mobilize_ratio_max, 0.5))
    batch = int(math.ceil(c.manpower_available * ratio))
    assert cost.manpower == float(batch)
    assert cost.gold == float(round(batch * mc.mobilize_cost_per_troop))
    assert cost.stability_cost == mc.mobilize_stability_cost


def test_fortify_cost_scales_with_current_level():
    w = _world()
    mc = w.military_constants
    region = next(
        r for r in w.regions.values() if r.controller_country_id == CID
    )
    cost = CommandCostEstimator().estimate(
        _cmd(MilitaryCommand(
            action=MilitaryAction.FORTIFY, target_id=region.id,
        )), w,
    )
    assert cost.gold == float(
        mc.fortify_cost_base * (region.fortification_level + 1)
    )


def test_hold_produces_no_line_items():
    w = _world()
    cost = CommandCostEstimator().estimate(
        _cmd(MilitaryCommand(action=MilitaryAction.HOLD)), w,
    )
    assert cost.items == ()
    assert cost.gold == 0.0 and cost.manpower == 0.0


def test_snapshot_reads_live_country_stock():
    w = _world()
    c = w.countries[CID]
    snap = snapshot_resources(w, CID)
    assert snap.gold == float(c.treasury)
    assert snap.manpower_available == c.manpower_available
    assert snap.stability == c.stability


def test_measure_actual_cost_uses_real_deltas():
    """实际口径只看真实存量差额，不能把预计值抄一遍。"""
    w = _world()
    before = snapshot_resources(w, CID)
    c = w.countries[CID]
    c.treasury -= 60
    c.manpower_available -= 1200
    after = snapshot_resources(w, CID)
    actual = measure_actual_cost(
        country_id=CID, turn=1, before=before, after=after,
    )
    assert actual.gold == 60.0
    assert actual.manpower == 1200.0


def _line(report, line):
    return next(b for b in report.projected if b.line is line)


def test_over_finance_line_is_reported_not_blocked():
    """§8.3：合法但超财政线的 MOBILIZE 只记越线，不被改写成 HOLD。"""
    w = _world()
    cmd = _cmd(MilitaryCommand(action=MilitaryAction.MOBILIZE, commitment=0.5))
    cost = CommandCostEstimator().estimate(cmd, w)
    report = LimitComparisonService().compare(cost, _limits(gold=10))
    gold = _line(report, AdvisoryLine.FINANCE_GOLD)
    assert gold.status is LineStatus.OVER
    assert gold.delta == cost.gold - 10.0
    assert gold.action_ids
    # 越线不改命令：命令本身一个字都没变
    assert cmd.military[0].action is MilitaryAction.MOBILIZE


def test_over_interior_manpower_line_is_reported():
    """§8.3：超内政线的动员同样只记越线。"""
    w = _world()
    cost = CommandCostEstimator().estimate(
        _cmd(MilitaryCommand(action=MilitaryAction.MOBILIZE, commitment=0.5)), w,
    )
    report = LimitComparisonService().compare(cost, _limits(interior=150))
    interior = _line(report, AdvisoryLine.INTERIOR_MANPOWER)
    assert interior.status is LineStatus.OVER
    assert interior.delta == cost.manpower - 150.0


def test_within_line_carries_zero_delta():
    w = _world()
    cost = CommandCostEstimator().estimate(
        _cmd(MilitaryCommand(action=MilitaryAction.MOBILIZE, commitment=0.5)), w,
    )
    report = LimitComparisonService().compare(cost, _limits(gold=999999))
    gold = _line(report, AdvisoryLine.FINANCE_GOLD)
    assert gold.status is LineStatus.WITHIN
    assert gold.delta == 0.0


def test_unknown_limit_is_never_faked_as_zero():
    """§8.2：不知道就是不知道，禁止用 0 冒充阀值。"""
    w = _world()
    cost = CommandCostEstimator().estimate(
        _cmd(MilitaryCommand(action=MilitaryAction.MOBILIZE, commitment=0.5)), w,
    )
    report = LimitComparisonService().compare(cost, _limits())
    for breach in report.projected:
        assert breach.status is LineStatus.UNKNOWN
        assert breach.threshold is None
        assert breach.threshold_source is LimitSource.UNKNOWN
        assert breach.delta == 0.0


def test_compare_actual_keeps_projected_side():
    """一份报告同时保存预计与实际两个口径。"""
    w = _world()
    svc = LimitComparisonService()
    limits = _limits(gold=10)
    cost = CommandCostEstimator().estimate(
        _cmd(MilitaryCommand(action=MilitaryAction.MOBILIZE, commitment=0.5)), w,
    )
    projected = svc.compare(cost, limits)
    before = snapshot_resources(w, CID)
    w.countries[CID].treasury -= 60
    actual_cost = measure_actual_cost(
        country_id=CID, turn=1, before=before,
        after=snapshot_resources(w, CID),
    )
    full = svc.compare_actual(projected, actual_cost, limits)
    assert len(full.projected) == len(projected.projected)
    assert len(full.actual) == len(projected.projected)
    assert next(
        b for b in full.actual if b.line is AdvisoryLine.FINANCE_GOLD
    ).machine_value == 60.0
