"""A2：空规则包计分与 Step 11 逐字相等；ScoreFacts 可见性已登记。"""
from __future__ import annotations

from pathlib import Path

from app.domain.civ import ScoreFacts, collect_score_facts
from app.domain.court import CourtSeat
from app.domain.models import Simulation
from app.domain.visibility import CIV_VISIBILITY, visible_to
from app.domain.world import WorldState
from app.engine.registry_bootstrap import bootstrap_registries, reset_registries
from app.engine.scoring import compute_scores, score_of
from app.scenarios.loader import load_scenario, load_scenario_dict

YAML_PATH = Path(__file__).resolve().parents[2] / "scenarios" / "default_world.yaml"


def _sim(sid: str = "score") -> Simulation:
    return Simulation(
        id=sid,
        scenario_id="default",
        current_turn=1,
        max_turns=10,
        random_seed=42,
    )


def _world_off() -> WorldState:
    return WorldState.from_scenario(_sim("off"), load_scenario(YAML_PATH).scenario)


def _world_on() -> WorldState:
    raw = load_scenario(YAML_PATH).scenario.model_dump(mode="json")
    raw["ruleset_id"] = "classical"
    return WorldState.from_scenario(_sim("on"), load_scenario_dict(raw).scenario)


def test_empty_ruleset_total_matches_step11_score_of() -> None:
    world = _world_off()
    board = compute_scores(world)
    for entry in board.entries:
        expected = score_of(entry.territory_hexes, entry.treasury, entry.food_stock)
        assert entry.score == expected
        assert entry.development_points == 0.0
        assert entry.territory_points == 10.0 * entry.territory_hexes


def test_score_facts_are_importable_from_civ() -> None:
    world = _world_off()
    facts = collect_score_facts(world)
    assert facts
    assert all(isinstance(item, ScoreFacts) for item in facts)
    assert [item.rank for item in facts] == list(range(1, len(facts) + 1))
    board = compute_scores(world)
    by_id = {item.country_id: item for item in facts}
    for entry in board.entries:
        fact = by_id[entry.country_id]
        assert fact.total == entry.score
        assert fact.territory == entry.territory_points
        assert fact.development == 0.0
        assert fact.economy == entry.economy_points


def test_score_facts_visibility_is_registered() -> None:
    reset_registries()
    bootstrap_registries()
    for path in (
        "score_facts.country_id",
        "score_facts.territory",
        "score_facts.development",
        "score_facts.economy",
        "score_facts.total",
        "score_facts.rank",
    ):
        assert path in CIV_VISIBILITY
        assert visible_to(path, CourtSeat.MONARCH) is True
    reset_registries()


def test_ruleset_on_keeps_hex_count_and_zero_development_at_start() -> None:
    world = _world_on()
    board = compute_scores(world)
    off = compute_scores(_world_off())
    off_hexes = {e.country_id: e.territory_hexes for e in off.entries}
    for entry in board.entries:
        assert entry.territory_hexes == off_hexes[entry.country_id]
        assert entry.development_points == 0.0
        assert entry.alive is True
