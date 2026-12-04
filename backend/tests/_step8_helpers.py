"""Step 8 共享测试脚手架（只供 tests/ 内部使用）。"""
from __future__ import annotations

from app.domain.constants import (
    EconomyConstants, MilitaryConstants, PeaceConstants, PoliticsConstants,
)
from app.domain.enums import (
    GovernmentStatus, RegionControlStatus, Terrain, TreatyType, WarGoalType,
    WarStatus,
)
from app.domain.models import (
    Agreement, Country, Front, Persona, Proposal, Region, Simulation, War,
    WarGoal,
)
from app.domain.world import WorldState


def persona() -> Persona:
    return Persona(risk_tolerance=0.5, diplomatic_style="balanced",
                   aggression=0.5, honor_commitments=0.5)


def country(cid, *, treasury=1000, mob=1000, avail=1000, stability=0.6,
            exhaustion=0.0, morale=0.7, reputation=0.6) -> Country:
    return Country(
        id=cid, name=cid.upper(), color="#112233",
        treasury=treasury, food_stock=500,
        industry=0.5, stability=stability, war_exhaustion=exhaustion,
        diplomatic_reputation=reputation,
        manpower_available=avail, manpower_mobilized=mob,
        military_quality=0.5, logistics_capacity=1.0,
        capital_region_id=f"{cid}_cap",
        government_status=GovernmentStatus.STABLE,
        persona=persona(),
        readiness=0.7, morale=morale,
    )


def region(rid, owner, *, controller=None, pop=1000, fort=0, terrain=Terrain.PLAINS,
           occ_turns=0, status=None):
    ctrl = controller or owner
    stat = status if status is not None else (
        RegionControlStatus.NORMAL if ctrl == owner else RegionControlStatus.OCCUPIED
    )
    return Region(
        id=rid, name=rid, owner_country_id=owner, controller_country_id=ctrl,
        population=pop, food_output=20, industrial_output=20,
        terrain=terrain, fortification_level=fort, infrastructure=0.6,
        neighbors=[], geometry=[[0.0, 0.0], [1.0, 0.0], [1.0, 1.0]],
        occupation_turns=occ_turns, control_status=stat,
    )


def consts():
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


def bare_world(countries, regions, *, wars=None, proposals=None, agreements=None,
               fronts=None, sim_id="sim_step8", seed=42) -> WorldState:
    sim = Simulation(id=sim_id, scenario_id="test", random_seed=seed)
    ec, mc, pc, peace = consts()
    return WorldState(
        simulation=sim,
        countries={c.id: c for c in countries},
        regions={r.id: r for r in regions},
        wars=wars or {},
        fronts=fronts or {},
        proposals=proposals or {},
        agreements=agreements or {},
        intel_estimates=[],
        economy_constants=ec, military_constants=mc,
        politics_constants=pc, peace_constants=peace,
    )


def make_war(wid="war1", attackers=("a",), defenders=("b",),
             goals=None) -> War:
    if goals is None:
        goals = [WarGoal(type=WarGoalType.TAKE_REGION,
                          target_country_id=list(defenders)[0],
                          target_region_id=f"{list(defenders)[0]}1")]
    return War(
        id=wid, attackers=list(attackers), defenders=list(defenders),
        casus_belli="border", war_goals=goals,
        start_turn=1, status=WarStatus.ACTIVE,
    )
