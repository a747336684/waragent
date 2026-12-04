"""A6.1 契约修订：X-A-3 正式接口与 D-209 一局一朝数据。"""
from __future__ import annotations

from pathlib import Path

from app.domain import civ
from app.domain.constants import court_constants_v1
from app.domain.court import COURT_SEAT_ORDER, CourtSeat
from app.domain.models import Simulation
from app.domain.world import WorldState
from app.engine import population
from app.engine.civ_world_hooks import apply_population_turn
from app.persistence.snapshots import dump_world
from app.scenarios.loader import load_scenario

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SCENARIO = REPO_ROOT / "scenarios" / "default_world.yaml"
RELEASE_SCENARIOS = (
    *sorted((REPO_ROOT / "scenarios").glob("*.yaml")),
    REPO_ROOT / "backend" / "app" / "scenarios" / "default_world.yaml",
)
MINISTER_SEATS = tuple(
    seat for seat in COURT_SEAT_ORDER if seat is not CourtSeat.MONARCH
)


def _effective_max_turns(scenario) -> int:
    return int(scenario.max_turns or Simulation.model_fields["max_turns"].default)


def _world(sid: str, ruleset_id: str) -> WorldState:
    source = load_scenario(DEFAULT_SCENARIO).scenario
    scenario = source.model_copy(update={"ruleset_id": ruleset_id})
    simulation = Simulation(
        id=sid,
        scenario_id=scenario.scenario_id,
        max_turns=_effective_max_turns(scenario),
        random_seed=scenario.random_seed,
    )
    return WorldState.from_scenario(simulation, scenario)


def test_x_a_3_domain_interface_delegates_to_population(monkeypatch) -> None:
    """domain 只转交真源；返回值不经二次计算或默认值替换。"""
    marker_world = object()
    calls = []

    def fake_projected_food_need(world, country_id):
        calls.append((world, country_id))
        return 37.25

    monkeypatch.setattr(population, "projected_food_need", fake_projected_food_need)
    assert civ.collect_projected_food_need(marker_world, "asteria") == 37.25
    assert calls == [(marker_world, "asteria")]
    assert "collect_projected_food_need" in civ.__all__


def test_x_a_3_shortage_value_matches_source_and_is_deterministic() -> None:
    world = _world("a6-1-food-shortage", "classical")
    country_id = sorted(world.countries)[0]
    world.countries[country_id].food_stock = 0

    expected = population.projected_food_need(world, country_id)
    first = civ.collect_projected_food_need(world, country_id)
    second = civ.collect_projected_food_need(world, country_id)
    assert first == expected
    assert first is not None and first > 0.0
    assert second == first


def test_x_a_3_keeps_empty_ruleset_unknown_and_settlement_unchanged() -> None:
    world = _world("a6-1-food-compat", "")
    country_id = sorted(world.countries)[0]
    before = dump_world(world)

    assert population.projected_food_need(world, country_id) is None
    assert civ.collect_projected_food_need(world, country_id) is None
    assert dump_world(world) == before
    assert apply_population_turn(world, 1) == []
    assert dump_world(world) == before


def test_every_second_step_release_scenario_obeys_d_209() -> None:
    """一局只历一朝，四相仍须在一局内真实轮替。"""
    for path in RELEASE_SCENARIOS:
        scenario = load_scenario(path).scenario
        max_turns = _effective_max_turns(scenario)
        constants = scenario.court_constants or court_constants_v1()
        tenure = constants.personnel.tenure_turns_by_seat
        assert tenure[CourtSeat.MONARCH] >= max_turns, path
        for seat in MINISTER_SEATS:
            assert tenure[seat] < max_turns, (path, seat)


def test_monarch_tenure_exceeds_max_turns_at_release_boundary() -> None:
    """D-211：计数先增后判，君主任期须严格大于整局回合数。"""
    scenario = load_scenario(DEFAULT_SCENARIO).scenario
    max_turns = _effective_max_turns(scenario)
    constants = scenario.court_constants or court_constants_v1()
    assert constants.personnel.tenure_turns_by_seat[CourtSeat.MONARCH] == max_turns + 1

    simulation = Simulation(
        id="a6-1-d209-boundary",
        scenario_id=scenario.scenario_id,
        max_turns=max_turns,
        random_seed=scenario.random_seed,
    )
    world = WorldState.from_scenario(simulation, scenario)
    assert world.simulation.max_turns == max_turns
