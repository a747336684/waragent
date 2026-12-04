"""Step 7：COMBAT 引擎单元测试（施工文档 §5 步骤 7 / 上游 §8.5–8.8 / §11.1–11.4）。"""
from __future__ import annotations

import pytest

from app.domain.commands import MilitaryCommand, TurnCommandSet
from app.domain.constants import (
    EconomyConstants, MilitaryConstants, PeaceConstants, PoliticsConstants,
)
from app.domain.enums import (
    BattleOutcome, EventDomain, GovernmentStatus, MilitaryAction,
    RegionControlStatus, Terrain, TurnPhase, WarGoalType, WarStatus,
)
from app.domain.events import DomainEvent, EventVisibility
from app.domain.models import (
    Country, Front, Persona, Region, Simulation, War, WarGoal,
)
from app.domain.world import WorldState
from app.engine.combat import apply_combat


def _persona() -> Persona:
    return Persona(risk_tolerance=0.5, diplomatic_style="balanced",
                   aggression=0.5, honor_commitments=0.5)


def _country(cid, name, *, treasury=1000, mob=1000, avail=1000,
             logistics=1.0, readiness=0.7, morale=0.7, quality=0.5) -> Country:
    return Country(
        id=cid, name=name, color="#112233",
        treasury=treasury, food_stock=500,
        industry=0.5, stability=0.6, war_exhaustion=0.0,
        diplomatic_reputation=0.6,
        manpower_available=avail, manpower_mobilized=mob,
        military_quality=quality, logistics_capacity=logistics,
        capital_region_id=f"{cid}_cap",
        government_status=GovernmentStatus.STABLE,
        persona=_persona(),
        readiness=readiness, morale=morale,
    )


def _region(rid, owner, *, neighbors=None, fort=0, infra=0.6,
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


def _war(attackers=("a",), defenders=("b",), wid="war1"):
    return War(
        id=wid, attackers=list(attackers), defenders=list(defenders),
        casus_belli="border",
        war_goals=[WarGoal(type=WarGoalType.REGIME_PRESSURE,
                           target_country_id=list(defenders)[0])],
        start_turn=1, status=WarStatus.ACTIVE,
    )


def _make_world(*, attacker_troops=1000, defender_troops=200,
                fort=0, terrain=Terrain.PLAINS, seed=42,
                atk_quality=0.6, def_quality=0.4,
                atk_readiness=0.8, def_readiness=0.5,
                atk_logistics=1.0):
    a = _country("a", "A", mob=attacker_troops, quality=atk_quality,
                 readiness=atk_readiness, logistics=atk_logistics)
    b = _country("b", "B", mob=defender_troops, quality=def_quality,
                 readiness=def_readiness)
    regs = [
        _region("a1", "a", neighbors=["b1"]),
        _region("b1", "b", neighbors=["a1"], terrain=terrain, fort=fort),
    ]
    sim = Simulation(id="sim_step7", scenario_id="test", random_seed=seed)
    ec, mc, pc, peace = _consts()
    w = WorldState(
        simulation=sim,
        countries={c.id: c for c in [a, b]},
        regions={r.id: r for r in regs},
        wars={"war1": _war()},
        fronts={}, proposals={}, agreements={}, intel_estimates=[],
        economy_constants=ec, military_constants=mc,
        politics_constants=pc, peace_constants=peace,
    )
    front = Front(
        id="front_war1", war_id="war1",
        side_a_countries=["a"], side_b_countries=["b"],
        border_regions_a=["a1"], border_regions_b=["b1"],
        deployment_by_country={"a": attacker_troops, "b": defender_troops},
        readiness_by_country={"a": atk_readiness, "b": def_readiness},
        morale_by_country={"a": 0.7, "b": 0.5},
        supply_by_country={"a": 1.0, "b": 1.0},
        entrenchment_by_country={"a": 0.0, "b": 0.0},
    )
    w.fronts["front_war1"] = front
    return w


def _mil(cid, action, *, target=None, commitment=None) -> TurnCommandSet:
    return TurnCommandSet(
        turn=1, country_id=cid,
        military=MilitaryCommand(action=action, target_id=target, commitment=commitment),
        diplomatic=[], source_agent_call_id="test",
    )


# ================================================================ 开始测试
def test_combat_is_deterministic_with_same_seed():
    """固定种子重复结算完全一致。"""
    def run():
        w = _make_world(attacker_troops=2000, defender_troops=400)
        _, _, battles = apply_combat(w, 5, {
            "a": _mil("a", MilitaryAction.ASSAULT, target="b1", commitment=0.5),
            "b": _mil("b", MilitaryAction.HOLD),
        })
        assert battles, "expected 1 battle"
        b = battles[0]
        return (b.combat_score, b.seeded_random, b.attacker_losses,
                b.defender_losses, b.outcome.value, b.rng_seed)
    r1 = run()
    r2 = run()
    assert r1 == r2


def test_casualties_never_exceed_committed_or_defending():
    w = _make_world(attacker_troops=1000, defender_troops=100)
    _, _, battles = apply_combat(w, 3, {
        "a": _mil("a", MilitaryAction.BREAKTHROUGH, target="b1", commitment=1.0),
        "b": _mil("b", MilitaryAction.HOLD),
    })
    assert battles
    b = battles[0]
    committed = sum(b.inputs.committed_troops.values())
    defending = sum(b.inputs.defending_troops.values())
    assert 0 <= b.attacker_losses <= committed
    assert 0 <= b.defender_losses <= defending


def test_attack_downgraded_to_hold_when_supply_below_0_40():
    """上游 §8.5：补给 < 0.40 禁止进攻。"""
    w = _make_world(attacker_troops=100000, defender_troops=1000,
                    atk_logistics=0.05)
    _, events, battles = apply_combat(w, 3, {
        "a": _mil("a", MilitaryAction.ASSAULT, target="b1", commitment=1.0),
        "b": _mil("b", MilitaryAction.HOLD),
    })
    assert battles == []
    assert any(e.type == "military.action_downgraded"
               and e.numeric_impact.get("to") == MilitaryAction.HOLD.value
               for e in events)


def test_breakthrough_downgraded_to_assault_when_supply_below_0_60():
    """上游 §8.5：补给 < 0.60 禁 BREAKTHROUGH，降级为 ASSAULT。

    参数推导：部署 1000 兵，opBREAKTHROUGH=1.60 → demand=1600
    logistics=0.20 * 5000 * (0.5 + 0.5*0.6) = 800 → ratio=0.50 ∈ [0.40, 0.60)
    """
    w = _make_world(attacker_troops=1000, defender_troops=500,
                    atk_logistics=0.20)
    _, events, battles = apply_combat(w, 3, {
        "a": _mil("a", MilitaryAction.BREAKTHROUGH, target="b1", commitment=0.5),
        "b": _mil("b", MilitaryAction.HOLD),
    })
    assert any(e.type == "military.action_downgraded"
               and e.numeric_impact.get("from") == "BREAKTHROUGH"
               and e.numeric_impact.get("to") == "ASSAULT" for e in events)
    assert len(battles) == 1
    assert battles[0].action is MilitaryAction.ASSAULT


def test_decisive_win_transfers_control_and_halves_fort():
    """DECISIVE_ATTACKER_WIN → 控制权变更，工事变 floor(prev/2)。"""
    w = _make_world(attacker_troops=5000, defender_troops=50, fort=4,
                    atk_quality=1.0, def_quality=0.1,
                    atk_readiness=1.0, def_readiness=0.2)
    _, events, battles = apply_combat(w, 3, {
        "a": _mil("a", MilitaryAction.ASSAULT, target="b1", commitment=0.6),
        "b": _mil("b", MilitaryAction.HOLD),
    })
    assert battles
    b = battles[0]
    assert b.outcome is BattleOutcome.DECISIVE_ATTACKER_WIN
    assert b.control_changed is True
    assert w.regions["b1"].controller_country_id == "a"
    assert w.regions["b1"].fortification_level == 2
    assert w.regions["b1"].control_status is RegionControlStatus.OCCUPIED
    assert any(e.type == "military.fortification_damaged" for e in events)
    assert any(e.type == "war.region_control_changed" for e in events)


def test_withdraw_returns_troops_to_mobilized_pool():
    w = _make_world(attacker_troops=500, defender_troops=800)
    prev_mob_b = w.countries["b"].manpower_mobilized
    prev_deploy_b = w.fronts["front_war1"].deployment_by_country["b"]
    _, events, battles = apply_combat(w, 3, {
        "a": _mil("a", MilitaryAction.HOLD),
        "b": _mil("b", MilitaryAction.WITHDRAW, target="front_war1"),
    })
    assert battles == []
    assert "b" not in w.fronts["front_war1"].deployment_by_country
    assert w.countries["b"].manpower_mobilized == prev_mob_b + prev_deploy_b
    assert any(e.type == "military.withdrew" for e in events)


def _recon_ev():
    return DomainEvent(
        simulation_id="sim_step7", turn=2, sequence=0,
        phase=TurnPhase.MOBILIZATION, domain=EventDomain.INTEL,
        type="military.recon", actor_country_ids=["a"], subject_ids=["front_war1"],
        description="recon", numeric_impact={"front_id": "front_war1"},
        visibility=EventVisibility.public(),
    )


def test_intelligence_factor_boosted_by_recon_last_turn():
    w = _make_world(attacker_troops=2000, defender_troops=500)
    _, _, battles = apply_combat(w, 3, {
        "a": _mil("a", MilitaryAction.ASSAULT, target="b1", commitment=0.5),
        "b": _mil("b", MilitaryAction.HOLD),
    }, prior_events=[_recon_ev()])
    assert battles
    assert battles[0].inputs.intelligence_factor == 1.05


def test_posture_factor_hold_is_1_08():
    w = _make_world(attacker_troops=1500, defender_troops=500)
    _, _, battles = apply_combat(w, 3, {
        "a": _mil("a", MilitaryAction.ASSAULT, target="b1", commitment=0.5),
        "b": _mil("b", MilitaryAction.HOLD),
    })
    assert battles
    assert battles[0].inputs.posture_factor == 1.08


def test_surprise_bonus_records_recon_advantage_item():
    w = _make_world(attacker_troops=1500, defender_troops=600)
    _, _, battles = apply_combat(w, 3, {
        "a": _mil("a", MilitaryAction.ASSAULT, target="b1", commitment=0.5),
        "b": _mil("b", MilitaryAction.HOLD),
    }, prior_events=[_recon_ev()])
    assert battles
    items = battles[0].inputs.surprise_bonus_items
    assert any(it["item"] == "侦察优势" and it["value"] == 0.10 for it in items)


def test_multi_country_same_region_merges_into_one_battle():
    """§11.3 Q9：多国同攻合为 1 Battle；行动 = max；伤亡按 committed 分配。"""
    a1 = _country("a", "A", mob=1000)
    a2 = _country("c", "C", mob=500)
    d = _country("b", "B", mob=800)
    regs = [
        _region("a_reg", "a", neighbors=["b1"]),
        _region("c_reg", "c", neighbors=["b1"]),
        _region("b1", "b", neighbors=["a_reg", "c_reg"]),
    ]
    sim = Simulation(id="sim_multi", scenario_id="t", random_seed=11)
    ec, mc, pc, peace = _consts()
    war = _war(attackers=("a", "c"), defenders=("b",), wid="w2")
    front = Front(
        id="front_w2", war_id="w2",
        side_a_countries=["a", "c"], side_b_countries=["b"],
        border_regions_a=["a_reg", "c_reg"], border_regions_b=["b1"],
        deployment_by_country={"a": 1000, "c": 500, "b": 800},
        readiness_by_country={"a": 0.7, "c": 0.7, "b": 0.6},
        morale_by_country={"a": 0.7, "c": 0.7, "b": 0.6},
        supply_by_country={}, entrenchment_by_country={},
    )
    w = WorldState(
        simulation=sim,
        countries={c.id: c for c in [a1, a2, d]},
        regions={r.id: r for r in regs},
        wars={"w2": war}, fronts={"front_w2": front},
        proposals={}, agreements={}, intel_estimates=[],
        economy_constants=ec, military_constants=mc,
        politics_constants=pc, peace_constants=peace,
    )
    _, events, battles = apply_combat(w, 3, {
        "a": _mil("a", MilitaryAction.PROBE, target="b1", commitment=0.5),
        "c": _mil("c", MilitaryAction.ASSAULT, target="b1", commitment=0.5),
        "b": _mil("b", MilitaryAction.HOLD),
    })
    assert len(battles) == 1
    b = battles[0]
    assert set(b.attacker_countries) == {"a", "c"}
    assert b.action is MilitaryAction.ASSAULT
    assert b.inputs.committed_troops["a"] == 500
    assert b.inputs.committed_troops["c"] == 250
    ev = next(e for e in events if e.type == "war.battle_resolved")
    per = ev.numeric_impact["attacker_losses_by_country"]
    assert per["a"] >= per["c"]
    assert per["a"] + per["c"] == b.attacker_losses


def test_defender_hold_only_produces_no_battle():
    w = _make_world(attacker_troops=1000, defender_troops=1000)
    _, events, battles = apply_combat(w, 3, {
        "a": _mil("a", MilitaryAction.HOLD),
        "b": _mil("b", MilitaryAction.HOLD),
    })
    assert battles == []
    assert all(e.type != "war.battle_resolved" for e in events)


def _intel(observer, subject, conf):
    from app.domain.enums import IntelSource
    from app.domain.models import IntelEstimate
    return IntelEstimate(
        observer_country_id=observer, subject_type="country", subject_id=subject,
        metric="manpower_mobilized", estimated_min=100.0, estimated_max=900.0,
        confidence=conf, source=IntelSource.BORDER, observed_turn=2,
    )


def test_intelligence_factor_low_confidence_gives_0_95():
    """11.1 row 2: attacker intel confidence < 0.40 -> 0.95."""
    w = _make_world(attacker_troops=2000, defender_troops=500)
    w.intel_estimates.append(_intel("a", "b", 0.30))
    _, _, battles = apply_combat(w, 3, {
        "a": _mil("a", MilitaryAction.ASSAULT, target="b1", commitment=0.5),
        "b": _mil("b", MilitaryAction.HOLD),
    })
    assert battles
    assert battles[0].inputs.intelligence_factor == 0.95


def test_intelligence_factor_stays_1_00_when_confidence_sufficient():
    w = _make_world(attacker_troops=2000, defender_troops=500)
    w.intel_estimates.append(_intel("a", "b", 0.40))
    _, _, battles = apply_combat(w, 3, {
        "a": _mil("a", MilitaryAction.ASSAULT, target="b1", commitment=0.5),
        "b": _mil("b", MilitaryAction.HOLD),
    })
    assert battles
    assert battles[0].inputs.intelligence_factor == 1.00


def test_recon_advantage_wins_over_low_confidence():
    """11.1: first matching row wins; recon beats low confidence."""
    w = _make_world(attacker_troops=2000, defender_troops=500)
    w.intel_estimates.append(_intel("a", "b", 0.10))
    _, _, battles = apply_combat(w, 3, {
        "a": _mil("a", MilitaryAction.ASSAULT, target="b1", commitment=0.5),
        "b": _mil("b", MilitaryAction.HOLD),
    }, prior_events=[_recon_ev()])
    assert battles
    assert battles[0].inputs.intelligence_factor == 1.05


def _add_nap(w, turn_signed):
    from app.domain.enums import TreatyType
    from app.domain.models import Agreement
    ag = Agreement(id="ag1", type=TreatyType.NON_AGGRESSION, parties=["a", "b"],
                   start_turn=turn_signed, active=True)
    w.agreements[ag.id] = ag
    return ag


DECEPTION_ITEM = "外交欺骗"


def test_surprise_bonus_includes_diplomatic_deception_on_war_start_turn():
    """11.2: first attack on the turn the war starts, with a pre-existing NAP -> +0.10."""
    w = _make_world(attacker_troops=1500, defender_troops=600)
    _add_nap(w, 0)
    w.wars["war1"].start_turn = 3
    _, _, battles = apply_combat(w, 3, {
        "a": _mil("a", MilitaryAction.ASSAULT, target="b1", commitment=0.5),
        "b": _mil("b", MilitaryAction.HOLD),
    })
    assert battles
    items = battles[0].inputs.surprise_bonus_items
    assert any(it["item"] == DECEPTION_ITEM and it["value"] == 0.10 for it in items)


def test_diplomatic_deception_only_on_first_turn_of_war():
    """11.2: only effective on the first turn after the war starts."""
    w = _make_world(attacker_troops=1500, defender_troops=600)
    _add_nap(w, 0)
    w.wars["war1"].start_turn = 2
    _, _, battles = apply_combat(w, 3, {
        "a": _mil("a", MilitaryAction.ASSAULT, target="b1", commitment=0.5),
        "b": _mil("b", MilitaryAction.HOLD),
    })
    assert battles
    items = battles[0].inputs.surprise_bonus_items
    assert not any(it["item"] == DECEPTION_ITEM for it in items)


def test_diplomatic_deception_requires_pre_existing_treaty():
    """No hit when the treaty only takes effect on the same turn."""
    w = _make_world(attacker_troops=1500, defender_troops=600)
    _add_nap(w, 3)
    w.wars["war1"].start_turn = 3
    _, _, battles = apply_combat(w, 3, {
        "a": _mil("a", MilitaryAction.ASSAULT, target="b1", commitment=0.5),
        "b": _mil("b", MilitaryAction.HOLD),
    })
    assert battles
    assert not any(it["item"] == DECEPTION_ITEM
                   for it in battles[0].inputs.surprise_bonus_items)
