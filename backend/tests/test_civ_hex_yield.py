"""A2：格真源迁移、均分守恒、双形式 hex_cells、占领折损。"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from app.domain import civ
from app.domain.civ import (
    CellState,
    CellYields,
    occupied_factor,
    refresh_region_aggregates,
    resolve_cell_yields,
    seed_cell_state,
    split_region_values,
)
from app.domain.enums import StrategicResource, Terrain
from app.domain.hexgrid import HexCell, ensure_hex_grid
from app.domain.models import Simulation
from app.domain.modifiers import (
    Modifier,
    ModifierKind,
    ModifierScope,
    ModifierSource,
)
from app.domain.world import WorldState
from app.engine.civ_world_hooks import apply_cell_taxation
from app.persistence.snapshots import dump_world, load_world
from app.scenarios.loader import load_scenario, load_scenario_dict

YAML_PATH = Path(__file__).resolve().parents[2] / "scenarios" / "default_world.yaml"


def _sim(sid: str = "a2") -> Simulation:
    return Simulation(
        id=sid,
        scenario_id="default",
        current_turn=0,
        max_turns=10,
        random_seed=42,
    )


def _world_off() -> WorldState:
    return WorldState.from_scenario(_sim("off"), load_scenario(YAML_PATH).scenario)


def _world_on() -> WorldState:
    civ._RULESET_CACHE.pop("classical", None)
    raw = load_scenario(YAML_PATH).scenario.model_dump(mode="json")
    raw["ruleset_id"] = "classical"
    return WorldState.from_scenario(_sim("on"), load_scenario_dict(raw).scenario)


def _cell_totals(world: WorldState) -> dict[str, tuple[int, int, int]]:
    """按格真源聚合人口、粮食与工业，供 Region 镜像断言。"""
    totals: dict[str, tuple[int, float, float]] = {}
    for key, state in world.cell_state.items():
        region_id = world.hex_grid[key].region_id
        population, food, industry = totals.get(region_id, (0, 0.0, 0.0))
        totals[region_id] = (
            population + state.population,
            food + state.base_yields.food,
            industry + state.base_yields.industry,
        )
    return {
        region_id: (population, int(round(food)), int(round(industry)))
        for region_id, (population, food, industry) in totals.items()
    }


def test_split_int_conserves_total() -> None:
    cases = [(0, 1), (1, 1), (7, 3), (10, 3), (100, 7), (168, 24), (1, 10), (999, 8)]
    for total, n in cases:
        keys = [f"{i},0" for i in range(n)]
        parts = split_region_values(total, 0.0, 0.0, keys)["population"]
        assert sum(parts.values()) == total
        q, rem = divmod(total, n)
        for i, key in enumerate(sorted(keys)):
            assert parts[key] == q + (1 if i < rem else 0)


def test_split_float_last_cell_restores_bit_equality() -> None:
    keys = ["1,0", "0,0", "2,0"]
    parts = split_region_values(0, 10.0, 7.0, keys)
    food = parts["food"]
    # 最后一格吃的是「已分配之和」，不是两次独立减法；两者浮点末位会差。
    assert food["2,0"] == 10.0 - (food["0,0"] + food["1,0"])
    assert sum(food.values()) == 10.0
    industry = parts["industry"]
    assert industry["2,0"] == 7.0 - (industry["0,0"] + industry["1,0"])
    assert sum(industry.values()) == 7.0


def test_seed_then_refresh_makes_region_a_cell_aggregate() -> None:
    """D-132：规则包开启后格为真源，Region 是格聚合镜像，不守旧经济总量。"""
    off = _world_off()
    original = {
        rid: (r.population, r.food_output, r.industrial_output)
        for rid, r in off.regions.items()
    }
    on = _world_on()
    assert on.cell_state
    assert on.world_schema_version == 1
    aggregated = _cell_totals(on)
    for rid, (pop, food, industry) in aggregated.items():
        region = on.regions[rid]
        assert region.population == pop, rid
        assert region.food_output == food, rid
        assert region.industrial_output == industry, rid
    assert original["ast_cap"][1:] == (180, 90)
    assert aggregated["ast_cap"][1:] == (140, 56)
    assert on.regions["ast_cap"].population == original["ast_cap"][0]


def test_ruleset_off_does_not_seed_or_tax() -> None:
    world = _world_off()
    assert world.cell_state == {}
    assert apply_cell_taxation(world, 1) == []
    assert world.cell_state == {}


def test_ensure_hex_grid_does_not_rebuild_populated_grid() -> None:
    world = _world_off()
    key = next(iter(world.hex_grid))
    world.hex_grid[key].garrison = 99
    grid = ensure_hex_grid(world)
    assert grid[key].garrison == 99
    assert grid is world.hex_grid


def test_occupied_factor_is_part_of_base_not_stack() -> None:
    cell = HexCell(
        q=0,
        r=0,
        region_id="r",
        owner_country_id="A",
        controller_country_id="B",
        terrain=Terrain.PLAINS,
    )
    state = CellState(cell_key="0,0", base_yields=CellYields(food=10.0))
    world = SimpleNamespace(
        economy_constants=SimpleNamespace(occupied_yield=0.35),
        ruleset_id="classical",
    )
    assert occupied_factor(world, cell) == 0.35
    mods = [
        Modifier(
            kind=ModifierKind.FOOD_YIELD,
            source=ModifierSource.TERRAIN,
            source_id="t",
            scope=ModifierScope.CELL,
            scope_id="0,0",
            add=1.0,
        )
    ]
    y = resolve_cell_yields(world, state, cell, mods, None)
    assert y.food == (10.0 * 0.35 + 1.0)


def test_old_and_new_hex_cell_forms_give_the_same_totals() -> None:
    raw_old = load_scenario(YAML_PATH).scenario.model_dump(mode="json")
    raw_old["ruleset_id"] = "classical"
    raw_new = json.loads(json.dumps(raw_old))
    for region in raw_new["regions"]:
        cells = region.get("hex_cells") or []
        region["hex_cells"] = [{"q": c[0], "r": c[1]} for c in cells]
    old_world = WorldState.from_scenario(_sim("old"), load_scenario_dict(raw_old).scenario)
    new_world = WorldState.from_scenario(_sim("new"), load_scenario_dict(raw_new).scenario)
    assert set(old_world.cell_state) == set(new_world.cell_state)
    for key, state in old_world.cell_state.items():
        other = new_world.cell_state[key]
        assert state.population == other.population
        assert state.base_yields.food == other.base_yields.food
        assert state.base_yields.industry == other.base_yields.industry
    for rid, region in old_world.regions.items():
        other = new_world.regions[rid]
        assert region.population == other.population
        assert region.food_output == other.food_output
        assert region.industrial_output == other.industrial_output


def test_new_hex_form_keeps_resource_overlay() -> None:
    raw = load_scenario(YAML_PATH).scenario.model_dump(mode="json")
    raw["ruleset_id"] = "classical"
    region = next(r for r in raw["regions"] if r.get("hex_cells"))
    q, r = region["hex_cells"][0]
    region["hex_cells"] = [
        {"q": q, "r": r, "resource": "IRON", "facility_slots": 2},
        *([{"q": c[0], "r": c[1]} for c in region["hex_cells"][1:]]),
    ]
    world = WorldState.from_scenario(_sim("ov"), load_scenario_dict(raw).scenario)
    state = world.cell_state[f"{q},{r}"]
    assert state.resource is StrategicResource.IRON
    assert state.facility_slots == 2


def test_step11_snapshot_migration_rebuilds_region_from_cell_truth() -> None:
    """旧快照启用 classical 后按地形建格；只守人口，不把旧 Region 产出压回格。"""
    world = _world_off()
    original = {
        rid: (r.population, r.food_output, r.industrial_output)
        for rid, r in world.regions.items()
    }
    payload = json.loads(dump_world(world))
    for key in (
        "ruleset_id",
        "world_schema_version",
        "turn_span_years",
        "cell_state",
        "works_queue",
        "trade_routes",
        "blockades",
        "civ_allocation",
        "country_tech",
        "country_policy",
        "relation_ledger",
    ):
        payload.pop(key, None)
    revived = load_world(json.dumps(payload))
    assert revived.cell_state == {}
    assert revived.ruleset_id == ""
    revived.ruleset_id = "classical"
    civ._RULESET_CACHE.pop("classical", None)
    seed_cell_state(revived)
    refresh_region_aggregates(revived)
    aggregated = _cell_totals(revived)
    for rid, (pop, food, industry) in aggregated.items():
        region = revived.regions[rid]
        assert region.population == pop, rid
        assert region.food_output == food, rid
        assert region.industrial_output == industry, rid
    assert original["ast_cap"][1:] == (180, 90)
    assert aggregated["ast_cap"][1:] == (140, 56)
    assert revived.regions["ast_cap"].population == original["ast_cap"][0]
