"""B5 合流共同契约 D-210–D-214 的最终行为验收。"""
from __future__ import annotations

import pytest

from app.domain.civ import CivAllocation, WorksRequest, seed_cell_state
from app.domain.commands import MilitaryCommand, TurnCommandSet
from app.domain.court import MINISTER_SEATS, CourtRuling, CourtSeat, RulingDisposition
from app.domain.court_memos import InteriorMemo
from app.domain.enums import FacilityKind, MilitaryAction, WarStatus
from app.domain.execution import ExecutionContext
from app.domain.legacy_policy import ensure_policy_state, policy_rules
from app.domain.models import Front, War, WarGoal
from app.domain.tech import ensure_tech_state, tech_rules
from app.engine.civ_court_hooks import maybe_run_policy_shift, run_court_upkeep_hook
from app.engine.civ_world_hooks import apply_civ_allocation
from app.engine.hexwar import (
    country_border_cell_count,
    hex_fortification_factor,
    hex_front_supply_ratio,
)
from app.engine.insubordination import InsubordinationEngine
from app.engine.mobilization import apply_mobilization
from app.engine.registry_bootstrap import bootstrap_registries, reset_registries
from tests._court_baseline_fixture import (
    baseline_country_id,
    build_world,
    full_minister_memos,
)


def _world_on(tag: str):
    world = build_world(f"sim-b5-final-{tag}")
    world.ruleset_id = "classical"
    world.world_schema_version = 1
    seed_cell_state(world)
    return world


def _typed_memos(world, *, works=500.0, research=200.0, share=0.4, focus="era_1_tech_a"):
    cid = baseline_country_id(world)
    other = next(k for k in sorted(world.countries) if k != cid)
    memos = {result.seat: result.memo for result in full_minister_memos(other)}
    controlled = sorted(
        key for key, cell in world.hex_grid.items()
        if cell.controller_country_id == cid and key in world.cell_state
    )
    interior = memos[CourtSeat.INTERIOR_MINISTER]
    memos[CourtSeat.INTERIOR_MINISTER] = interior.model_copy(update={
        "budget_request_gold_works": works,
        "budget_request_gold_research": research,
        "research_focus_tech": focus,
        "research_focus_share": share,
        "proposed_works": [WorksRequest(
            facility=FacilityKind.GRANARY,
            cell_key=controlled[0],
            priority=1,
        )],
    })
    return memos


def _context(world, memos, disposition: RulingDisposition):
    cid = baseline_country_id(world)
    command = TurnCommandSet(
        turn=1,
        country_id=cid,
        source_agent_call_id="ac-b5-final",
        military=[MilitaryCommand(action=MilitaryAction.HOLD)],
        court_ruling=CourtRuling(
            dispositions={seat: disposition for seat in MINISTER_SEATS},
            reason="B5 final contract test",
        ),
    )
    return InsubordinationEngine(None).build_context(
        command=command,
        world=world,
        validated_memos=memos,
    )


def test_d210_validated_memos_round_trip_and_old_payload_default():
    world = _world_on("carrier")
    memos = _typed_memos(world)
    ctx = _context(world, memos, RulingDisposition.ADOPTED)

    restored = ExecutionContext.model_validate_json(ctx.model_dump_json())
    interior = restored.validated_memos[CourtSeat.INTERIOR_MINISTER]
    assert isinstance(interior, InteriorMemo)
    assert interior.research_focus_tech == "era_1_tech_a"

    old_payload = ctx.model_dump(mode="json", exclude={"validated_memos"})
    assert ExecutionContext.model_validate(old_payload).validated_memos == {}


def test_d212_allocation_reserves_war_and_foreign_then_funds_works_first():
    world = _world_on("allocation")
    cid = baseline_country_id(world)
    world.countries[cid].treasury = 1000
    memos = _typed_memos(world)
    ctx = _context(world, memos, RulingDisposition.ADOPTED)

    assert apply_civ_allocation(world, ctx) == []
    alloc = world.civ_allocation[cid]
    # War 300 + foreign 100 reserve first: 600 remains. Works consumes 500,
    # research receives the final 100; share is not multiplied by disposition.
    assert alloc == CivAllocation(
        turn=1,
        works_gold=500.0,
        research_gold=100.0,
        research_share=0.4,
        grant_basis="ADOPTED",
    )
    assert len(world.works_queue[cid]) == 1


def test_d212_partial_and_no_memo_paths_are_explicit():
    world = _world_on("partial")
    cid = baseline_country_id(world)
    world.countries[cid].treasury = 1000
    memos = _typed_memos(world)
    partial = _context(world, memos, RulingDisposition.PARTIAL)
    apply_civ_allocation(world, partial)
    alloc = world.civ_allocation[cid]
    assert alloc.works_gold == pytest.approx(250.0)
    assert alloc.research_gold == pytest.approx(100.0)
    assert alloc.research_share == pytest.approx(0.4)
    assert alloc.grant_basis == "PARTIAL"

    no_memo = _context(world, {}, RulingDisposition.ADOPTED)
    apply_civ_allocation(world, no_memo)
    assert world.civ_allocation[cid] == CivAllocation(turn=1)


def test_d213_focus_lands_before_policy_shift_early_returns():
    world = _world_on("focus")
    cid = baseline_country_id(world)
    ctx = _context(world, _typed_memos(world, focus="era_1_tech_a"), RulingDisposition.ADOPTED)

    maybe_run_policy_shift(world, ctx)
    assert world.country_tech[cid].current_focus == "era_1_tech_a"


def test_d214_research_is_capped_by_gold_and_deducts_actual_treasury():
    reset_registries()
    bootstrap_registries()
    world = _world_on("research-gold")
    cid = baseline_country_id(world)
    country = world.countries[cid]
    country.treasury = 100

    for key, cell in world.hex_grid.items():
        if cell.controller_country_id == cid and key in world.cell_state:
            world.cell_state[key].base_yields.industry = 0.0
    key = next(
        key for key, cell in sorted(world.hex_grid.items())
        if cell.controller_country_id == cid and key in world.cell_state
    )
    world.cell_state[key].base_yields.industry = 100.0

    rules = tech_rules(world)
    state = ensure_tech_state(world, cid, turn=1, rules=rules)
    state.current_focus = "era_1_tech_a"
    world.civ_allocation[cid] = CivAllocation(
        turn=1,
        works_gold=0.0,
        research_gold=25.0,
        research_share=1.0,
        grant_basis="ADOPTED",
    )

    run_court_upkeep_hook(world, 2)
    assert state.progress["era_1_tech_a"] == pytest.approx(2.5)
    assert country.treasury == 75


@pytest.mark.parametrize("allocation_turn", [None, 1, 3, 4])
def test_d217_research_rejects_missing_stale_same_and_future_without_spending(
    allocation_turn: int | None,
):
    reset_registries()
    bootstrap_registries()
    world = _world_on(f"research-freshness-{allocation_turn}")
    cid = baseline_country_id(world)
    country = world.countries[cid]
    country.treasury = 100
    for key, cell in world.hex_grid.items():
        if cell.controller_country_id == cid and key in world.cell_state:
            world.cell_state[key].base_yields.industry = 100.0
    rules = tech_rules(world)
    state = ensure_tech_state(world, cid, turn=1, rules=rules)
    state.current_focus = "era_1_tech_a"
    if allocation_turn is not None:
        world.civ_allocation[cid] = CivAllocation(
            turn=allocation_turn,
            research_gold=100.0,
            research_share=1.0,
            grant_basis="ADOPTED",
        )
    before = country.treasury

    run_court_upkeep_hook(world, 3)
    assert state.progress.get("era_1_tech_a", 0.0) == 0.0
    assert country.treasury == before


def test_d214_zero_research_grant_means_no_free_points():
    reset_registries()
    bootstrap_registries()
    world = _world_on("research-zero")
    cid = baseline_country_id(world)
    country = world.countries[cid]
    before = country.treasury
    rules = tech_rules(world)
    state = ensure_tech_state(world, cid, turn=1, rules=rules)
    state.current_focus = "era_1_tech_a"
    world.civ_allocation[cid] = CivAllocation(
        turn=1,
        research_gold=0.0,
        research_share=1.0,
        grant_basis="ADOPTED",
    )

    run_court_upkeep_hook(world, 2)
    assert state.progress.get("era_1_tech_a", 0.0) == 0.0
    assert country.treasury == before


def test_g3_fortress_modifier_strictly_increases_hex_defense_factor():
    reset_registries()
    bootstrap_registries()
    world = _world_on("fortress-consumer")
    cid = baseline_country_id(world)
    cell = next(
        cell for _key, cell in sorted(world.hex_grid.items())
        if cell.controller_country_id == cid and cell.key in world.cell_state
    )
    region = world.regions[cell.region_id]
    base = 1.0 + min(0.40, 0.10 * region.fortification_level)
    world.cell_state[cell.key].facilities.append(FacilityKind.FORTRESS)

    assert hex_fortification_factor(world, cell, turn=1) > base


def _front_for_default_world(world):
    a, b = sorted(world.countries)[:2]
    target_region = next(
        r.id for r in world.regions.values() if r.controller_country_id == b
    )
    world.wars["b5-mod-war"] = War(
        id="b5-mod-war",
        attackers=[a],
        defenders=[b],
        casus_belli="B5 modifier seam",
        war_goals=[WarGoal(
            type="TAKE_REGION",
            target_country_id=b,
            target_region_id=target_region,
        )],
        start_turn=1,
        status=WarStatus.ACTIVE,
    )
    front = Front(
        id="b5-mod-front",
        war_id="b5-mod-war",
        side_a_countries=[a],
        side_b_countries=[b],
        border_regions_a=["ast_2"],
        border_regions_b=["bor_1"],
    )
    world.fronts[front.id] = front
    return a, front


def test_g3_road_modifier_increases_existing_supply_input():
    reset_registries()
    bootstrap_registries()
    base_world = _world_on("supply-base")
    cid, base_front = _front_for_default_world(base_world)
    length = country_border_cell_count(base_world, cid, base_front)
    assert length > 0

    chosen_capacity = None
    base_ratio = None
    for capacity in (0.25, 0.5, 1.0, 2.0, 3.0, 4.0):
        base_world.countries[cid].logistics_capacity = capacity
        candidate = hex_front_supply_ratio(base_world, base_front, cid, turn=1)
        if 0.25 < candidate < 1.0:
            chosen_capacity, base_ratio = capacity, candidate
            break
    assert chosen_capacity is not None

    road_world = _world_on("supply-road")
    road_cid, road_front = _front_for_default_world(road_world)
    road_world.countries[road_cid].logistics_capacity = chosen_capacity
    road_cell = next(
        cell for _key, cell in sorted(road_world.hex_grid.items())
        if cell.controller_country_id == road_cid and cell.key in road_world.cell_state
    )
    road_world.cell_state[road_cell.key].facilities.append(FacilityKind.ROAD)
    road_ratio = hex_front_supply_ratio(road_world, road_front, road_cid, turn=1)
    assert road_ratio > base_ratio


def test_g3_policy_modifier_changes_mobilization_batch_ceiling():
    reset_registries()
    bootstrap_registries()
    enabled = _world_on("mobilization-enabled")
    cid = baseline_country_id(enabled)
    ensure_policy_state(enabled, cid, turn=1, rules=policy_rules(enabled))
    command = TurnCommandSet(
        turn=1,
        country_id=cid,
        source_agent_call_id="ac-b5-mobilization",
        military=[MilitaryCommand(action=MilitaryAction.MOBILIZE, commitment=1.0)],
    )
    before_enabled = enabled.countries[cid].manpower_mobilized
    apply_mobilization(enabled, 1, {cid: command})
    enabled_added = enabled.countries[cid].manpower_mobilized - before_enabled

    compatible = build_world("sim-b5-final-mobilization-compatible")
    before_compatible = compatible.countries[cid].manpower_mobilized
    apply_mobilization(compatible, 1, {cid: command})
    compatible_added = compatible.countries[cid].manpower_mobilized - before_compatible

    assert enabled_added > compatible_added
