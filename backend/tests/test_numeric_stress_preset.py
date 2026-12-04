from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from app.agents.state_compiler import build_legal_actions
from app.domain.enums import MilitaryAction
from app.domain.models import Simulation
from app.domain.world import WorldState
from app.scenarios.loader import ScenarioSchemaError, load_scenario, load_scenario_dict
from scripts.numeric_stress_probe import build_report

ROOT = Path(__file__).resolve().parents[2]
PRESET = ROOT / "scenarios" / "numeric_stress_world.yaml"
MIRROR = ROOT / "backend" / "app" / "scenarios" / "numeric_stress_world.yaml"


def test_numeric_stress_preset_is_mirrored_and_loadable() -> None:
    assert PRESET.read_bytes() == MIRROR.read_bytes()
    scenario = load_scenario(PRESET).scenario
    assert scenario.scenario_id == "numeric_stress_world"
    assert scenario.ruleset_id == "classical"
    assert scenario.court_enabled is True
    assert scenario.max_turns == 30
    assert len(scenario.countries) == 4
    assert len(scenario.initial_wars) == 1
    assert len(scenario.initial_fronts) == 1
    world = WorldState.from_scenario(
        Simulation(
            id="stress-test",
            scenario_id=scenario.scenario_id,
            max_turns=scenario.max_turns,
            random_seed=scenario.random_seed,
        ),
        scenario,
    )
    assert set(world.wars) == {"stress_war_cd"}
    assert set(world.fronts) == {"stress_front_cd"}


def test_numeric_stress_probe_guarantees_exposure_surfaces() -> None:
    report = build_report(PRESET)
    assert report["base_llm_calls"] == 600
    assert len(report["trade_routes"]) == 3
    assert max(route["path_length"] for route in report["trade_routes"]) >= 8
    assert len(report["calidor_blockade_targets"]) >= 2
    rows = report["countries_at_start"]
    assert max(row["population"] for row in rows) / min(row["population"] for row in rows) >= 2.0
    assert max(row["treasury"] for row in rows) / min(row["treasury"] for row in rows) >= 2.5


def test_initial_conflict_rejects_dangling_front() -> None:
    raw = yaml.safe_load(PRESET.read_text(encoding="utf-8"))
    raw["initial_wars"][0]["front_ids"] = ["missing-front"]
    with pytest.raises(ScenarioSchemaError, match="missing-front"):
        load_scenario_dict(raw)


def test_legacy_scenario_defaults_to_no_initial_conflict() -> None:
    scenario = load_scenario(ROOT / "scenarios" / "default_world.yaml").scenario
    assert scenario.initial_wars == []
    assert scenario.initial_fronts == []


def test_hex_fortify_targets_obey_exact_treasury_boundary() -> None:
    """格层 FORTIFY 与地区层共用同一条可负担性契约。"""
    scenario = load_scenario(PRESET).scenario
    world = WorldState.from_scenario(
        Simulation(
            id="hex-fortify-budget",
            scenario_id=scenario.scenario_id,
            max_turns=scenario.max_turns,
            random_seed=scenario.random_seed,
        ),
        scenario,
    )
    country_id = "asteria"
    base = world.military_constants.fortify_cost_base
    own_regions = [
        region
        for region in world.regions.values()
        if region.controller_country_id == country_id
        and region.fortification_level < 4
        and any(
            cell.region_id == region.id
            and cell.controller_country_id == country_id
            for cell in world.hex_grid.values()
        )
    ]
    assert own_regions
    cheapest = min(base * (region.fortification_level + 1) for region in own_regions)

    world.countries[country_id].treasury = int(cheapest) - 1
    actions = dict(build_legal_actions(country_id, world).main_military)
    assert MilitaryAction.FORTIFY.value not in actions

    world.countries[country_id].treasury = int(cheapest)
    actions = dict(build_legal_actions(country_id, world).main_military)
    assert MilitaryAction.FORTIFY.value in actions
    assert actions[MilitaryAction.FORTIFY.value]
    assert all(target.startswith("(") and target.endswith(")") for target in actions[MilitaryAction.FORTIFY.value])
