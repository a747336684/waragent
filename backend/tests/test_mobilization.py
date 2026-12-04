"""Step 7：MOBILIZATION 引擎单元测试（施工文档 §5 步骤 7 / §11.11 / §11.12）。"""
from __future__ import annotations

import pytest

from app.domain.commands import DiplomaticCommand, MilitaryCommand, TurnCommandSet
from app.domain.constants import (
    EconomyConstants, MilitaryConstants, PeaceConstants, PoliticsConstants,
)
from app.domain.enums import (
    GovernmentStatus, MilitaryAction, Terrain, WarGoalType, WarStatus,
)
from app.domain.models import (
    Country, Persona, Region, Simulation, War, WarGoal,
)
from app.domain.world import WorldState
from app.engine.mobilization import apply_mobilization


# ---------------------------------------------------------------- fixture
def _persona() -> Persona:
    return Persona(risk_tolerance=0.5, diplomatic_style="balanced",
                   aggression=0.5, honor_commitments=0.5)


def _country(cid, name, *, treasury=1000, mob=1000, avail=5000,
             logistics=1.0, readiness=0.6, morale=0.7) -> Country:
    return Country(
        id=cid, name=name, color="#112233",
        treasury=treasury, food_stock=500,
        industry=0.5, stability=0.6, war_exhaustion=0.0,
        diplomatic_reputation=0.6,
        manpower_available=avail, manpower_mobilized=mob,
        military_quality=0.5, logistics_capacity=logistics,
        capital_region_id=f"{cid}_cap",
        government_status=GovernmentStatus.STABLE,
        persona=_persona(),
        readiness=readiness, morale=morale,
    )


def _region(rid, owner, *, neighbors=None, fort=0, infra=0.5,
            terrain=Terrain.PLAINS, controller=None):
    return Region(
        id=rid, name=rid, owner_country_id=owner,
        controller_country_id=controller or owner,
        population=100, food_output=20, industrial_output=20,
        terrain=terrain, fortification_level=fort, infrastructure=infra,
        neighbors=list(neighbors or []),
        geometry=[[0.0, 0.0], [1.0, 0.0], [1.0, 1.0]],
    )


def _consts():
    ec = EconomyConstants(
        occupied_yield=0.35, tax_industry_weight=0.4, tax_stability_weight=0.3,
        tax_exhaustion_penalty=0.3, food_per_pop=0.01, food_per_troop=0.05,
        upkeep_per_troop=0.02, upkeep_front_multiplier=1.5, trade_bonus_rate=0.05,
        trade_bonus_max_treaties=3,
    )
    mc = MilitaryConstants(
        mobilize_ratio_default=0.10, mobilize_ratio_min=0.05, mobilize_ratio_max=0.30,
        mobilize_cost_per_troop=0.05, mobilize_stability_cost=0.03,
        logistics_troop_unit=5000, move_cost_per_troop=0.01, fortify_cost_base=200,
        raid_supply_factor=0.85, raid_supply_factor_with_recon=0.75,
    )
    pc = PoliticsConstants(
        exhaustion_per_1k_losses=0.010, exhaustion_per_lost_region=0.030,
        exhaustion_decay_no_combat=0.020, strained_stability=0.50,
        crisis_stability=0.30, strained_exhaustion=0.60, crisis_exhaustion=0.80,
        occupation_cost_per_pop=0.004, occupation_unrest_interval=5,
    )
    peace = PeaceConstants(
        reparations_max_ratio=0.5, overreach_extra_regions=1,
        overreach_reputation_penalty=0.05, overreach_reputation_penalty_max=0.15,
        regime_pressure_stability_cost=0.15,
        break_treaty_reputation_penalty=0.08,
        call_to_arms_reject_reputation_penalty=0.05,
    )
    return ec, mc, pc, peace


def _world(countries, regions, wars=None) -> WorldState:
    sim = Simulation(id="sim_step7", scenario_id="test", random_seed=42)
    ec, mc, pc, peace = _consts()
    return WorldState(
        simulation=sim,
        countries={c.id: c for c in countries},
        regions={r.id: r for r in regions},
        wars={w.id: w for w in (wars or [])},
        fronts={}, proposals={}, agreements={}, intel_estimates=[],
        economy_constants=ec, military_constants=mc,
        politics_constants=pc, peace_constants=peace,
    )


def _mil(cid, turn, action, *, target=None, commitment=None) -> TurnCommandSet:
    return TurnCommandSet(
        turn=turn, country_id=cid,
        military=MilitaryCommand(action=action, target_id=target, commitment=commitment),
        diplomatic=[], source_agent_call_id="test",
    )


def _war_ab():
    return War(
        id="war1", attackers=["a"], defenders=["b"], casus_belli="border",
        war_goals=[WarGoal(type=WarGoalType.REGIME_PRESSURE, target_country_id="b")],
        start_turn=1, status=WarStatus.ACTIVE,
    )


# ---------------------------------------------------------------- 前线自动生成
def test_front_created_when_adjacent_borders_exist():
    regs = [
        _region("a1", "a", neighbors=["b1"]),
        _region("b1", "b", neighbors=["a1"]),
    ]
    w = _world([_country("a", "A"), _country("b", "B")], regs, [_war_ab()])
    _, events = apply_mobilization(w, 2, {
        "a": _mil("a", 2, MilitaryAction.HOLD),
        "b": _mil("b", 2, MilitaryAction.HOLD),
    })
    assert "front_war1" in w.fronts
    front = w.fronts["front_war1"]
    assert front.border_regions_a == ["a1"]
    assert front.border_regions_b == ["b1"]
    assert any(e.type == "war.front_created" for e in events)


def test_front_dissolved_when_no_borders():
    regs = [_region("a1", "a"), _region("b1", "b")]  # no adjacency
    w = _world([_country("a", "A"), _country("b", "B")], regs, [_war_ab()])
    _, events = apply_mobilization(w, 2, {
        "a": _mil("a", 2, MilitaryAction.HOLD),
        "b": _mil("b", 2, MilitaryAction.HOLD),
    })
    assert "front_war1" not in w.fronts
    assert all(e.type != "war.front_created" for e in events)


# ---------------------------------------------------------------- MOBILIZE
def test_mobilize_uses_ratio_and_costs_treasury_and_stability():
    c = _country("a", "A", treasury=1000, mob=0, avail=1000)
    r = _region("a_cap", "a")
    w = _world([c], [r])
    prev_stability = c.stability
    _, events = apply_mobilization(w, 1, {
        "a": _mil("a", 1, MilitaryAction.MOBILIZE, commitment=0.20),
    })
    cc = w.countries["a"]
    assert cc.manpower_mobilized == 200  # ceil(1000 * 0.20)
    assert cc.manpower_available == 800
    assert cc.treasury == 990  # round(200 * 0.05)
    assert cc.stability == pytest.approx(prev_stability - 0.03)
    assert any(e.type == "mobilization.mobilized" for e in events)


def test_mobilize_partial_when_underfunded():
    c = _country("a", "A", treasury=5, mob=0, avail=1000)
    r = _region("a_cap", "a")
    w = _world([c], [r])
    _, events = apply_mobilization(w, 1, {
        "a": _mil("a", 1, MilitaryAction.MOBILIZE, commitment=0.20),
    })
    cc = w.countries["a"]
    assert cc.manpower_mobilized == 100  # floor(5 / 0.05) = 100 < 200
    assert any(e.type == "mobilization.partial" for e in events)


def test_mobilize_failed_when_treasury_zero():
    c = _country("a", "A", treasury=0, mob=0, avail=1000)
    r = _region("a_cap", "a")
    w = _world([c], [r])
    _, events = apply_mobilization(w, 1, {
        "a": _mil("a", 1, MilitaryAction.MOBILIZE, commitment=0.20),
    })
    assert w.countries["a"].manpower_mobilized == 0
    assert any(e.type == "mobilization.failed" for e in events)


# ---------------------------------------------------------------- REINFORCE_FRONT
def test_reinforce_front_uses_pool_snapshot_and_transports_troops():
    a = _country("a", "A", treasury=10000, mob=1000, logistics=1.0)
    b = _country("b", "B", treasury=1000, mob=0)
    regs = [
        _region("a1", "a", neighbors=["b1"], infra=1.0),
        _region("b1", "b", neighbors=["a1"], infra=1.0),
    ]
    w = _world([a, b], regs, [_war_ab()])
    _, events = apply_mobilization(w, 2, {
        "a": _mil("a", 2, MilitaryAction.REINFORCE_FRONT,
                  target="front_war1", commitment=1.0),
    })
    front = w.fronts["front_war1"]
    # transport_cap = floor(1.0 * 5000) = 5000; max_transfer = floor(5000 * 1.0) = 5000
    # wanted = ceil(1000 * 1.0) = 1000 → transfer = 1000
    assert front.deployment_by_country.get("a") == 1000
    # v1.20 第二步：增援是兵力的**再分布**而非消耗。manpower_mobilized 是
    # 含前线部署的总盘子（hex_garrison_projection 口径），再扣一次就是同一
    # 批兵扣两次，表现为「越增援前线越弱」。
    assert w.countries["a"].manpower_mobilized == 1000
    assert w.countries["a"].treasury == 10000 - round(1000 * 0.01)
    assert any(e.type == "mobilization.reinforced" for e in events)


def test_reinforce_front_capped_by_transport():
    a = _country("a", "A", treasury=100000, mob=100000, logistics=1.0)
    b = _country("b", "B")
    regs = [
        _region("a1", "a", neighbors=["b1"], infra=1.0),
        _region("b1", "b", neighbors=["a1"], infra=1.0),
    ]
    w = _world([a, b], regs, [_war_ab()])
    _, _ = apply_mobilization(w, 2, {
        "a": _mil("a", 2, MilitaryAction.REINFORCE_FRONT,
                  target="front_war1", commitment=1.0),
    })
    # transport_cap = 5000; max_transfer = 5000 (infra=1) → 上限
    assert w.fronts["front_war1"].deployment_by_country["a"] == 5000


def test_reinforce_weighted_average_readiness_morale():
    a = _country("a", "A", treasury=100000, mob=1000, logistics=2.0,
                 readiness=0.9, morale=0.9)
    b = _country("b", "B")
    regs = [
        _region("a1", "a", neighbors=["b1"], infra=1.0),
        _region("b1", "b", neighbors=["a1"], infra=1.0),
    ]
    w = _world([a, b], regs, [_war_ab()])
    # 先初始化 front 上已有 500 兵（readiness/morale = 0.3）
    apply_mobilization(w, 2, {"a": _mil("a", 2, MilitaryAction.HOLD)})
    front = w.fronts["front_war1"]
    front.deployment_by_country["a"] = 500
    front.readiness_by_country["a"] = 0.30
    front.morale_by_country["a"] = 0.30
    # 再增援 500 兵 (readiness/morale=0.9)
    a.manpower_mobilized = 500
    apply_mobilization(w, 3, {
        "a": _mil("a", 3, MilitaryAction.REINFORCE_FRONT,
                  target="front_war1", commitment=1.0),
    })
    # 加权均值：(0.30*500 + 0.9*500) / 1000 = 0.60
    assert front.readiness_by_country["a"] == pytest.approx(0.60)
    assert front.morale_by_country["a"] == pytest.approx(0.60)
    assert front.deployment_by_country["a"] == 1000


# ---------------------------------------------------------------- FORTIFY
def test_fortify_upgrades_level_and_charges():
    a = _country("a", "A", treasury=1000)
    r = _region("a1", "a", fort=1)
    w = _world([a], [r])
    _, events = apply_mobilization(w, 1, {
        "a": _mil("a", 1, MilitaryAction.FORTIFY, target="a1"),
    })
    assert w.regions["a1"].fortification_level == 2
    assert w.countries["a"].treasury == 1000 - 200 * 2  # base * (level+1)
    assert any(e.type == "military.fortified" for e in events)


def test_fortify_rejected_if_not_controller():
    a = _country("a", "A", treasury=1000)
    b = _country("b", "B")
    r = _region("b1", "b")
    w = _world([a, b], [r])
    _, events = apply_mobilization(w, 1, {
        "a": _mil("a", 1, MilitaryAction.FORTIFY, target="b1"),
    })
    assert w.regions["b1"].fortification_level == 0
    assert any(e.type == "military.fortify_failed" for e in events)


def test_fortify_rejected_at_max_level():
    a = _country("a", "A", treasury=10000)
    r = _region("a1", "a", fort=4)
    w = _world([a], [r])
    _, events = apply_mobilization(w, 1, {
        "a": _mil("a", 1, MilitaryAction.FORTIFY, target="a1"),
    })
    assert w.regions["a1"].fortification_level == 4
    assert any(e.type == "military.fortify_failed" for e in events)


# ---------------------------------------------------------------- RAID_SUPPLY
def test_raid_supply_writes_event_per_victim():
    a = _country("a", "A")
    b = _country("b", "B")
    regs = [
        _region("a1", "a", neighbors=["b1"]),
        _region("b1", "b", neighbors=["a1"]),
    ]
    w = _world([a, b], regs, [_war_ab()])
    apply_mobilization(w, 1, {"a": _mil("a", 1, MilitaryAction.HOLD)})  # ensure front exists
    _, events = apply_mobilization(w, 2, {
        "a": _mil("a", 2, MilitaryAction.RAID_SUPPLY, target="front_war1"),
    })
    raids = [e for e in events if e.type == "military.supply_raided"]
    assert len(raids) == 1  # one victim "b"
    ev = raids[0]
    assert ev.numeric_impact["victim_country_id"] == "b"
    assert ev.numeric_impact["front_id"] == "front_war1"


# ---------------------------------------------------------------- 子顺序：本回合新兵不可用于 REINFORCE
def test_mobilize_this_turn_not_available_for_reinforce():
    """施工文档 §11.11：pool_snapshot 锁定了 REINFORCE 可用兵源。"""
    a = _country("a", "A", treasury=100000, mob=0, avail=1000, logistics=1.0)
    b = _country("b", "B")
    regs = [
        _region("a1", "a", neighbors=["b1"], infra=1.0),
        _region("b1", "b", neighbors=["a1"], infra=1.0),
    ]
    w = _world([a, b], regs, [_war_ab()])
    # 同一国家不能同回合提交两个 MilitaryCommand（§8.3），验证方式：先让它 REINFORCE（pool=0）失败
    _, events = apply_mobilization(w, 1, {
        "a": _mil("a", 1, MilitaryAction.REINFORCE_FRONT,
                  target="front_war1", commitment=1.0),
    })
    assert w.fronts["front_war1"].deployment_by_country.get("a", 0) == 0
    assert any(e.type == "mobilization.failed" for e in events)
