"""belief → DecisionPackage：段落齐备、国家视角无真值泄露（§11.6/11.22/11.24）。"""
from __future__ import annotations

import os

from app.agents.memories import MemoryStore
from app.agents.state_compiler import (
    DecisionPackage,
    build_legal_actions,
    compile_decision_package,
)
from app.domain.enums import MilitaryAction, SimulationStatus
from app.domain.models import Simulation
from app.domain.world import WorldState
from app.scenarios.loader import load_scenario

SCENARIO_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
    "scenarios", "default_world.yaml",
)


def _bootstrap_world() -> WorldState:
    lr = load_scenario(SCENARIO_PATH)
    sim = Simulation(
        id="sim-test", scenario_id=lr.scenario.scenario_id,
        status=SimulationStatus.RUNNING, current_turn=0,
        max_turns=lr.scenario.max_turns or 50, random_seed=lr.scenario.random_seed,
    )
    return WorldState.from_scenario(sim, lr.scenario)


def test_package_has_all_nine_segments():
    world = _bootstrap_world()
    country_id = sorted(world.countries.keys())[0]
    ms = MemoryStore()
    pkg = compile_decision_package(
        country_id=country_id, world=world, memory_store=ms,
        changes_last_turn=(),
    )
    assert pkg.country_id == country_id
    assert pkg.country_name == world.countries[country_id].name
    assert isinstance(pkg.dashboard, dict)
    assert set(pkg.dashboard).issuperset({
        "treasury_band", "food_band", "industry_band", "stability_band",
        "exhaustion_band", "reserve_band", "mobilized_band", "turn", "max_turns",
    })
    # 关系行不包括自己
    assert all(r.country_id != country_id for r in pkg.relations)
    # 未开战时 wars 列表为空
    assert pkg.wars == []
    # 法定行动段存在，且给出 commitment 区间
    assert pkg.commitment_ranges["PROBE"] == (0.10, 0.25)
    assert pkg.commitment_ranges["ASSAULT"] == (0.20, 0.60)
    assert pkg.commitment_ranges["BREAKTHROUGH"] == (0.50, 0.80)
    # HOLD 与 MOBILIZE 必存在
    action_names = {a for a, _ in pkg.legal_actions.main_military}
    assert MilitaryAction.HOLD.value in action_names
    assert MilitaryAction.MOBILIZE.value in action_names


def test_country_view_never_leaks_other_country_truth_numbers():
    world = _bootstrap_world()
    observer = sorted(world.countries.keys())[0]
    others = [cid for cid in world.countries if cid != observer]
    ms = MemoryStore()
    pkg = compile_decision_package(
        country_id=observer, world=world, memory_store=ms, changes_last_turn=(),
    )
    # 以 dashboard/relations/wars 为主的所有字符串面 -> 不得包含他国真实 treasury/food_stock/manpower
    def _serialize(pkg: DecisionPackage) -> str:
        # §6.6：dashboard 中的精确数值是本国真值（允许），本检查只看对外可见面。
        outward_dashboard = {
            k: v for k, v in pkg.dashboard.items()
            if k.endswith("_band")
            or k in ("turn", "max_turns", "government_status_text", "flags")
        }
        parts = [
            str(outward_dashboard),
            " ".join(r.treaty_digest for r in pkg.relations),
            " ".join(r.relation for r in pkg.relations),
            " ".join(r.reputation_band for r in pkg.relations),
            " ".join(w.war_score_band + w.negotiation_pressure_band for w in pkg.wars),
            " ".join(pkg.commitments),
            " ".join(pkg.memory_lines),
        ]
        return "|".join(parts)

    text = _serialize(pkg)
    for other in others:
        c = world.countries[other]
        for value in (c.treasury, c.food_stock, c.manpower_available, c.manpower_mobilized):
            if value >= 100:
                assert str(value) not in text, (
                    f"country view leaked {other}.value={value}"
                )


def test_own_dashboard_carries_exact_values_for_self():
    """§6.6：本国指标必须以精确数值进入 DecisionPackage。"""
    world = _bootstrap_world()
    observer = sorted(world.countries.keys())[0]
    c = world.countries[observer]
    pkg = compile_decision_package(
        country_id=observer, world=world, memory_store=MemoryStore(),
        changes_last_turn=(),
    )
    d = pkg.dashboard
    assert d["treasury"] == c.treasury
    assert d["food_stock"] == c.food_stock
    assert d["manpower_available"] == c.manpower_available
    assert d["manpower_mobilized"] == c.manpower_mobilized
    assert d["stability"] == round(c.stability, 3)
    assert d["war_exhaustion"] == round(c.war_exhaustion, 3)
    # 档位词仍保留，作为注释使用
    assert d["treasury_band"] and d["reserve_band"]


def test_legal_actions_prunes_attack_targets_to_top_three_by_industry():
    world = _bootstrap_world()
    observer = sorted(world.countries.keys())[0]
    la = build_legal_actions(observer, world)
    attack_lists = [t for a, t in la.main_military if a == MilitaryAction.PROBE.value]
    if attack_lists:
        assert len(attack_lists[0]) <= 3


def test_legal_actions_fortify_capped_at_three_upgradeable():
    world = _bootstrap_world()
    observer = sorted(world.countries.keys())[0]
    la = build_legal_actions(observer, world)
    fort_lists = [t for a, t in la.main_military if a == MilitaryAction.FORTIFY.value]
    if fort_lists:
        assert len(fort_lists[0]) <= 3


def test_diplomatic_targets_are_full_seven_other_countries():
    world = _bootstrap_world()
    observer = sorted(world.countries.keys())[0]
    la = build_legal_actions(observer, world)
    for action, targets in la.diplomatic:
        if action == "NONE":
            continue
        assert len(targets) == len(world.countries) - 1


# ------------------------------------------------ 11.18 negotiation pressure band alignment
from app.agents.state_compiler import _negotiation_pressure
from tests._step8_helpers import country as _country


def test_negotiation_pressure_flag_true_gives_085_floor():
    """11.18: persistent flag (not derived government_status) drives the 0.85 floor."""
    # stable government but flag was set in a prior turn
    c = _country("a", exhaustion=0.10, stability=0.90)
    c.government_crisis_ever_triggered = True
    p = _negotiation_pressure(c, war_score=0.60)
    assert p >= 0.85


def test_negotiation_pressure_flag_false_no_floor_even_if_crisis_status():
    """If flag is False, no 0.85 floor, even with CRISIS government_status."""
    from app.domain.enums import GovernmentStatus
    c = _country("a", exhaustion=0.10, stability=0.20)  # stability<0.30 => CRISIS status
    c.government_status = GovernmentStatus.CRISIS
    c.government_crisis_ever_triggered = False
    p = _negotiation_pressure(c, war_score=0.60)
    # p = 0.50*0.10 + 0.30*(1-0.60) + 0.20*(1-0.20) = 0.05+0.12+0.16 = 0.33 < 0.85
    assert p < 0.85


def test_negotiation_pressure_no_floor_without_flag():
    c = _country("a", exhaustion=0.20, stability=0.90)
    c.government_crisis_ever_triggered = False
    p = _negotiation_pressure(c, war_score=0.55)
    # 0.50*0.20 + 0.30*0.45 + 0.20*0.10 = 0.10+0.135+0.02 = 0.255
    assert p < 0.85
