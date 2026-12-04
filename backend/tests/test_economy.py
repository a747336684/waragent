"""UPKEEP（经济）引擎测试 —— 施工文档 11.9 / 11.10 / 11.12。

覆盖：
- 步 1..6 的事件顺序与类型
- 占领区产出 ×occupied_yield
- 贸易加成上限 trade_bonus_max_treaties
- domestic.strike 回读使税收 ×0.90
- 粮食短缺（famine）与财政赤字（fiscal_crisis）的临界与同回合并发
- 财政赤字对「全国前线 supply 上限」的同回合折扣（经 COMBAT 回读）
"""
from __future__ import annotations

import pytest

from app.domain.commands import MilitaryCommand, TurnCommandSet
from app.domain.enums import (
    EventDomain, MilitaryAction, TreatyType, TurnPhase, WarStatus,
)
from app.domain.events import DomainEvent, EventVisibility
from app.domain.models import Agreement, Front
from app.engine.combat import apply_combat
from app.engine.economy import apply_upkeep

from ._step8_helpers import bare_world, country, make_war, region


def _event_types(events):
    return [e.type for e in events]


def _by_country(events, cid, etype):
    return [e for e in events
            if e.type == etype and cid in e.actor_country_ids]


# ------------------------------------------------------------------ 步骤顺序
def test_upkeep_emits_six_steps_in_documented_order():
    a = country("a", treasury=1000, mob=1000)
    w = bare_world([a], [region("a_cap", "a", pop=1000)])
    world, events = apply_upkeep(w, 1, seq_start=0)

    types = _event_types(events)
    # 步 1 税收 → 步 2 贸易 → 步 3/4 粮食 → 步 5 军费（步 6 仅在赤字时出现）
    assert types[0] == "economy.tax_income"
    assert types[1] == "economy.trade_income"
    assert "economy.food" in types
    assert types[-1] == "economy.military_upkeep"
    assert types.index("economy.food") < types.index("economy.military_upkeep")
    # 所有事件都属于 UPKEEP 阶段 / ECONOMY 域，且 sequence 从 seq_start 起递增
    assert all(e.phase is TurnPhase.UPKEEP for e in events)
    assert all(e.domain is EventDomain.ECONOMY for e in events)
    assert [e.sequence for e in events] == list(range(len(events)))


def test_seq_start_offsets_sequences():
    a = country("a")
    w = bare_world([a], [region("a_cap", "a")])
    _, events = apply_upkeep(w, 3, seq_start=17)
    assert events[0].sequence == 17
    assert [e.turn for e in events] == [3] * len(events)


# ------------------------------------------------------------------ 占领区产出
def test_occupied_region_yields_occupied_yield_factor():
    """占领区的产出按 occupied_yield=0.35 计入占领方。"""
    a = country("a")
    b = country("b")
    own = [region("a_cap", "a", pop=1000), region("b_cap", "b", pop=1000)]
    base = bare_world([a, b], own)
    _, base_events = apply_upkeep(base, 1)
    base_tax = _by_country(base_events, "a", "economy.tax_income")[0]

    a2 = country("a")
    b2 = country("b")
    occ = [region("a_cap", "a", pop=1000),
           region("b_cap", "b", pop=1000),
           region("b_r2", "b", controller="a", pop=1000)]
    w2 = bare_world([a2, b2], occ)
    _, occ_events = apply_upkeep(w2, 1)
    occ_tax = _by_country(occ_events, "a", "economy.tax_income")[0]

    gained = occ_tax.numeric_impact["tax_income"] - base_tax.numeric_impact["tax_income"]
    assert gained > 0
    # 被占领区只贡献 35% 的产出，因此增益小于一个完整同规模地区
    full = base_tax.numeric_impact["tax_income"]
    assert gained < full


# ------------------------------------------------------------------ 贸易上限
@pytest.mark.parametrize("n_treaties,expected_multiple", [(0, 0), (1, 1), (3, 3), (5, 3)])
def test_trade_bonus_caps_at_max_treaties(n_treaties, expected_multiple):
    partners = [country(f"p{i}") for i in range(n_treaties)]
    a = country("a")
    regions = [region("a_cap", "a")] + [region(f"p{i}_cap", f"p{i}") for i in range(n_treaties)]
    agreements = {}
    for i in range(n_treaties):
        aid = f"tr{i}"
        agreements[aid] = Agreement(
            id=aid, type=TreatyType.TRADE,
            parties=["a", f"p{i}"], start_turn=1, terms={},
        )
    w = bare_world([a, *partners], regions, agreements=agreements)
    _, events = apply_upkeep(w, 2)
    trade = _by_country(events, "a", "economy.trade_income")[0]
    assert trade.numeric_impact["counted"] == expected_multiple


# ------------------------------------------------------------------ 罢工回读
def test_strike_event_last_turn_reduces_tax_income_by_ten_percent():
    a = country("a")
    w = bare_world([a], [region("a_cap", "a", pop=1000)])
    _, clean = apply_upkeep(w, 5)
    clean_amount = _by_country(clean, "a", "economy.tax_income")[0].numeric_impact["tax_income"]

    a2 = country("a")
    w2 = bare_world([a2], [region("a_cap", "a", pop=1000)])
    strike = DomainEvent(
        simulation_id=w2.simulation.id, turn=4, sequence=0,
        phase=TurnPhase.AFTERMATH, domain=EventDomain.DOMESTIC,
        type="domestic.strike", actor_country_ids=["a"], subject_ids=["a"],
        description="罢工", numeric_impact={},
        visibility=EventVisibility.public(),
    )
    _, struck = apply_upkeep(w2, 5, prior_events=[strike])
    struck_amount = _by_country(struck, "a", "economy.tax_income")[0].numeric_impact["tax_income"]

    assert struck_amount == int(clean_amount * 0.90) or struck_amount == pytest.approx(
        clean_amount * 0.90, abs=1.0
    )
    assert struck_amount < clean_amount


def test_strike_two_turns_ago_does_not_reduce_tax():
    a = country("a")
    w = bare_world([a], [region("a_cap", "a", pop=1000)])
    _, clean = apply_upkeep(w, 5)
    clean_amount = _by_country(clean, "a", "economy.tax_income")[0].numeric_impact["tax_income"]

    a2 = country("a")
    w2 = bare_world([a2], [region("a_cap", "a", pop=1000)])
    old_strike = DomainEvent(
        simulation_id=w2.simulation.id, turn=3, sequence=0,
        phase=TurnPhase.AFTERMATH, domain=EventDomain.DOMESTIC,
        type="domestic.strike", actor_country_ids=["a"], subject_ids=["a"],
        description="罢工", numeric_impact={},
        visibility=EventVisibility.public(),
    )
    _, out = apply_upkeep(w2, 5, prior_events=[old_strike])
    assert (_by_country(out, "a", "economy.tax_income")[0]
            .numeric_impact["tax_income"]) == clean_amount


# ------------------------------------------------------------------ 粮食短缺
def test_no_famine_when_food_exactly_sufficient():
    a = country("a", mob=0)
    a.food_stock = 0
    r = region("a_cap", "a", pop=1000)  # food_output=20, food_per_pop=0.01 → need 10
    w = bare_world([a], [r])
    world, events = apply_upkeep(w, 1)
    assert not [e for e in events if e.type == "economy.famine"]
    assert world.countries["a"].food_stock >= 0


def test_famine_hits_stability_country_morale_and_all_front_morale():
    # 国库充足，避开步 6 财政赤字叠加影响，只验证步 4 粮食惩罚
    a = country("a", treasury=1_000_000, mob=100_000, avail=100_000,
                stability=0.6, morale=0.7)
    a.food_stock = 0
    war = make_war(attackers=("a",), defenders=("b",))
    b = country("b")
    front = Front(
        id="f1", war_id=war.id, side_a_countries=["a"], side_b_countries=["b"],
        border_regions_a=["a_cap"], border_regions_b=["b_cap"],
        deployment_by_country={"a": 1000, "b": 1000},
        morale_by_country={"a": 0.70, "b": 0.70},
        readiness_by_country={"a": 0.7, "b": 0.7},
    )
    w = bare_world([a, b], [region("a_cap", "a", pop=1000), region("b_cap", "b")],
                   wars={war.id: war}, fronts={"f1": front})
    world, events = apply_upkeep(w, 1)

    famine = [e for e in events if e.type == "economy.famine"]
    assert famine, "食物严重不足应产生 economy.famine"
    ratio = famine[0].numeric_impact["shortfall_ratio"]
    assert 0 < ratio <= 1.0
    ca = world.countries["a"]
    assert ca.stability == pytest.approx(max(0.0, 0.6 - 0.10 * ratio), abs=1e-6)
    assert ca.morale == pytest.approx(max(0.0, 0.7 - 0.05 * ratio), abs=1e-6)
    # 11.10 步 4：全国前线 morale 同样下调，B 国不受影响
    assert world.fronts["f1"].morale_by_country["a"] == pytest.approx(
        max(0.0, 0.70 - 0.05 * ratio), abs=1e-6
    )
    assert world.fronts["f1"].morale_by_country["b"] == pytest.approx(0.70, abs=1e-9)
    assert ca.food_stock == 0


# ------------------------------------------------------------------ 财政赤字
def test_no_fiscal_crisis_when_treasury_stays_non_negative():
    a = country("a", treasury=100_000, mob=1000, avail=1000)
    w = bare_world([a], [region("a_cap", "a")])
    world, events = apply_upkeep(w, 1)
    assert not [e for e in events if e.type == "economy.fiscal_crisis"]
    assert world.countries["a"].treasury > 0


def test_fiscal_crisis_clamps_treasury_and_lowers_front_morale():
    a = country("a", treasury=0, mob=200_000, avail=200_000, stability=0.6, morale=0.7)
    a.food_stock = 100_000
    b = country("b")
    war = make_war(attackers=("a",), defenders=("b",))
    front = Front(
        id="f1", war_id=war.id, side_a_countries=["a"], side_b_countries=["b"],
        border_regions_a=["a_cap"], border_regions_b=["b_cap"],
        deployment_by_country={"a": 1000, "b": 1000},
        morale_by_country={"a": 0.70, "b": 0.70},
        readiness_by_country={"a": 0.7, "b": 0.7},
    )
    w = bare_world([a, b], [region("a_cap", "a"), region("b_cap", "b")],
                   wars={war.id: war}, fronts={"f1": front})
    world, events = apply_upkeep(w, 1)

    crisis = [e for e in events if e.type == "economy.fiscal_crisis"]
    assert crisis, "国库为负应产生 economy.fiscal_crisis"
    ratio = crisis[0].numeric_impact["deficit_ratio"]
    assert 0 < ratio <= 1.0
    assert world.countries["a"].treasury == 0
    assert world.countries["a"].morale == pytest.approx(max(0.0, 0.7 - 0.05 * ratio), abs=1e-6)
    assert world.fronts["f1"].morale_by_country["a"] == pytest.approx(
        max(0.0, 0.70 - 0.05 * ratio), abs=1e-6
    )


def test_famine_and_fiscal_crisis_can_trigger_in_same_turn():
    a = country("a", treasury=0, mob=200_000, avail=200_000)
    a.food_stock = 0
    w = bare_world([a], [region("a_cap", "a", pop=1000)])
    world, events = apply_upkeep(w, 1)
    types = _event_types(events)
    assert "economy.famine" in types
    assert "economy.fiscal_crisis" in types
    # 步 4（粮食）先于步 6（财政）
    assert types.index("economy.famine") < types.index("economy.fiscal_crisis")


# ------------------------------------------------------------------ 赤字 → 前线补给上限
def _combat_world(*, deficit_event=None):
    a = country("a", mob=100_000, avail=100_000)
    b = country("b", mob=100_000, avail=100_000)
    war = make_war(attackers=("a",), defenders=("b",))
    front = Front(
        id="f1", war_id=war.id, side_a_countries=["a"], side_b_countries=["b"],
        border_regions_a=["a_r1"], border_regions_b=["b_r1"],
        deployment_by_country={"a": 20_000, "b": 20_000},
        supply_by_country={},
        entrenchment_by_country={"a": 0.2, "b": 0.2},
        readiness_by_country={"a": 0.7, "b": 0.7},
        morale_by_country={"a": 0.7, "b": 0.7},
    )
    regions = [
        region("a_cap", "a"), region("b_cap", "b"),
        region("a_r1", "a"), region("b_r1", "b"),
    ]
    w = bare_world([a, b], regions, wars={war.id: war}, fronts={"f1": front})
    cmds = {
        cid: TurnCommandSet(
            turn=1, country_id=cid,
            military=MilitaryCommand(action=MilitaryAction.HOLD),
            diplomatic=[], source_agent_call_id="test",
        )
        for cid in ("a", "b")
    }
    prior = [deficit_event] if deficit_event else []
    world, _events, _battles = apply_combat(w, 1, cmds, prior_events=prior, seq_start=0)
    return world


def test_fiscal_crisis_reduces_front_supply_cap_same_turn():
    """11.10 步 6：本回合 economy.fiscal_crisis → 本国全部前线 supply ×(1-0.30×ratio)。"""
    baseline = _combat_world().fronts["f1"].supply_by_country
    crisis = DomainEvent(
        simulation_id="sim_step8", turn=1, sequence=0,
        phase=TurnPhase.UPKEEP, domain=EventDomain.ECONOMY,
        type="economy.fiscal_crisis", actor_country_ids=["a"], subject_ids=["a"],
        description="赤字", numeric_impact={"deficit_ratio": 0.5},
        visibility=EventVisibility.public(),
    )
    after = _combat_world(deficit_event=crisis).fronts["f1"].supply_by_country
    assert after["a"] == pytest.approx(baseline["a"] * (1 - 0.30 * 0.5), abs=1e-6)
    # 只影响赤字国
    assert after["b"] == pytest.approx(baseline["b"], abs=1e-9)


def test_fiscal_crisis_of_previous_turn_does_not_reduce_supply():
    baseline = _combat_world().fronts["f1"].supply_by_country
    stale = DomainEvent(
        simulation_id="sim_step8", turn=0, sequence=0,
        phase=TurnPhase.UPKEEP, domain=EventDomain.ECONOMY,
        type="economy.fiscal_crisis", actor_country_ids=["a"], subject_ids=["a"],
        description="赤字", numeric_impact={"deficit_ratio": 1.0},
        visibility=EventVisibility.public(),
    )
    after = _combat_world(deficit_event=stale).fronts["f1"].supply_by_country
    assert after["a"] == pytest.approx(baseline["a"], abs=1e-9)


# ------------------------------------------------- 11.17 resistance readback
def _resistance_event(region_id, occupier, owner, *, turn,
                      sim_id="sim_step8"):
    return DomainEvent(
        simulation_id=sim_id, turn=turn, sequence=0,
        phase=TurnPhase.AFTERMATH, domain=EventDomain.WAR,
        type="war.resistance",
        actor_country_ids=[occupier, owner], subject_ids=[region_id],
        description="", numeric_impact={
            "region_id": region_id, "occupier": occupier, "owner": owner,
            "occupation_turns": 5, "triggers": ["occupation_turns=5"],
        },
        visibility=EventVisibility.public(),
    )


def _occupier_world():
    a = country("a", treasury=5000, mob=0)
    b = country("b")
    return bare_world([a, b], [region("a1", "a", pop=1000),
                               region("b1", "b", controller="a", pop=1000)])


def _tax_and_food(events, cid):
    tax = _by_country(events, cid, "economy.tax_income")[0].numeric_impact
    food = _by_country(events, cid, "economy.food")[0].numeric_impact
    return tax, food


def test_occupied_region_without_resistance_still_yields_35_percent():
    """Control case: occupied region contributes occupied_yield."""
    _, events = apply_upkeep(_occupier_world(), 6, prior_events=[])
    tax, food = _tax_and_food(events, "a")
    assert tax["base"] == 20 + 20 * 0.35
    assert food["food_income"] == int(20 + 20 * 0.35)


def test_resistance_last_turn_zeroes_that_region_output():
    """11.17: a region that resisted last turn yields 0.00 this turn."""
    prior = [_resistance_event("b1", "a", "b", turn=5)]
    _, events = apply_upkeep(_occupier_world(), 6, prior_events=prior)
    tax, food = _tax_and_food(events, "a")
    assert tax["base"] == 20          # only the home region counts
    assert food["food_income"] == 20


def test_resistance_two_turns_ago_does_not_zero_output():
    prior = [_resistance_event("b1", "a", "b", turn=4)]
    _, events = apply_upkeep(_occupier_world(), 6, prior_events=prior)
    tax, _ = _tax_and_food(events, "a")
    assert tax["base"] == 20 + 20 * 0.35


def test_resistance_of_another_occupier_does_not_affect_this_country():
    prior = [_resistance_event("b1", "c", "b", turn=5)]
    _, events = apply_upkeep(_occupier_world(), 6, prior_events=prior)
    tax, _ = _tax_and_food(events, "a")
    assert tax["base"] == 20 + 20 * 0.35


def test_resistance_does_not_zero_home_region_output():
    prior = [_resistance_event("a1", "b", "a", turn=5)]
    _, events = apply_upkeep(_occupier_world(), 6, prior_events=prior)
    tax, _ = _tax_and_food(events, "a")
    assert tax["base"] == 20 + 20 * 0.35
