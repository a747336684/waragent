"""§27 第 2 步：驻军投影与机动地基测试。

硬约束：
- 守恒——投影总量 == 已动员兵力（不造兵、不丢兵）；
- 只落本国控制格；
- 确定性——同一状态两次投影逐格相同；
- 零行为变化——投影只读，不改动世界状态，不影响计分。
"""
from __future__ import annotations

import hashlib
import os

from app.domain.enums import SimulationStatus, Terrain
from app.domain.hexgrid import (
    HexCell,
    distribute_troops,
    find_path,
    hex_key,
    reachable_cells,
)
from app.domain.models import Front, Simulation
from app.domain.world import WorldState
from app.engine.scoring import compute_scores
from app.scenarios.loader import load_scenario

YAML_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
    "scenarios", "default_world.yaml",
)


def _world() -> WorldState:
    lr = load_scenario(YAML_PATH)
    sim = Simulation(
        id="sim-garrison",
        scenario_id=lr.scenario.scenario_id,
        status=SimulationStatus.RUNNING,
        current_turn=1,
        max_turns=50,
        random_seed=lr.scenario.random_seed,
    )
    return WorldState.from_scenario(sim, lr.scenario)


def _cell(q: int, r: int, terrain: Terrain = Terrain.PLAINS, controller: str = "a") -> HexCell:
    return HexCell(
        q=q, r=r, region_id="rg",
        owner_country_id=controller, controller_country_id=controller,
        terrain=terrain,
    )


def _line_grid(n: int = 6) -> dict[str, HexCell]:
    return {hex_key(q, 0): _cell(q, 0) for q in range(n)}


# ------------------------------------------------------------ distribute_troops

def test_distribute_conserves_total_with_remainder():
    out = distribute_troops(100, {"a": 1, "b": 1, "c": 1})
    assert sum(out.values()) == 100
    assert max(out.values()) - min(out.values()) <= 1


def test_distribute_zero_total_gives_all_zero():
    assert distribute_troops(0, {"a": 3, "b": 2}) == {"a": 0, "b": 0}


def test_distribute_empty_or_zero_weights():
    assert distribute_troops(50, {}) == {}
    assert distribute_troops(50, {"a": 0, "b": 0}) == {"a": 0, "b": 0}


def test_distribute_is_deterministic_and_order_independent():
    first = distribute_troops(10, {"a": 1, "b": 1, "c": 1})
    second = distribute_troops(10, {"c": 1, "b": 1, "a": 1})
    assert first == second
    assert first == distribute_troops(10, {"a": 1, "b": 1, "c": 1})


def test_distribute_respects_weight_proportions():
    out = distribute_troops(90, {"front": 3, "back": 1})
    assert out["front"] > out["back"]
    assert sum(out.values()) == 90


# ------------------------------------------------------------ find_path

def test_find_path_plains_straight_line():
    grid = _line_grid(5)
    path = find_path(grid, "0,0", "3,0")
    assert path == ["0,0", "1,0", "2,0", "3,0"]


def test_find_path_detours_around_expensive_terrain():
    grid: dict[str, HexCell] = {}
    for q in range(4):
        grid[hex_key(q, 0)] = _cell(q, 0, Terrain.MOUNTAINS if q in (1, 2) else Terrain.PLAINS)
        grid[hex_key(q, 1)] = _cell(q, 1)
    path = find_path(grid, "0,0", "3,0")
    assert path is not None
    assert path[0] == "0,0" and path[-1] == "3,0"
    # 直穿山地的代价是 3+3+1=7，绕平原走廊只需 5——必须绕行
    assert "1,0" not in path and "2,0" not in path


def test_find_path_unreachable_when_goal_not_passable():
    grid = _line_grid(4)
    grid["3,0"] = _cell(3, 0, controller="b")
    only_own = lambda c: c.controller_country_id == "a"  # noqa: E731
    assert find_path(grid, "0,0", "3,0", passable=only_own) is None


def test_find_path_missing_endpoint_returns_none():
    grid = _line_grid(3)
    assert find_path(grid, "0,0", "9,9") is None
    assert find_path(grid, "9,9", "0,0") is None


def test_find_path_same_start_and_goal():
    grid = _line_grid(3)
    assert find_path(grid, "1,0", "1,0") == ["1,0"]


# ------------------------------------------------------------ reachable_cells

def test_reachable_respects_action_point_budget():
    grid = _line_grid(6)
    got = reachable_cells(grid, "0,0", 2)
    assert got == {"0,0": 0, "1,0": 1, "2,0": 2}


def test_reachable_respects_terrain_costs():
    grid = _line_grid(6)
    grid["1,0"] = _cell(1, 0, Terrain.MOUNTAINS)
    got = reachable_cells(grid, "0,0", 2)
    assert got == {"0,0": 0}  # 进山要 3 点，超出预算


def test_reachable_empty_for_missing_start_or_negative_budget():
    grid = _line_grid(3)
    assert reachable_cells(grid, "9,9", 3) == {}
    assert reachable_cells(grid, "0,0", -1) == {}


# ------------------------------------------------------------ hex_garrison_projection

def test_projection_conserves_mobilized_for_every_country():
    world = _world()
    for cid, country in world.countries.items():
        country.manpower_mobilized = 400
    for cid in world.countries:
        proj = world.hex_garrison_projection(cid)
        assert sum(proj.values()) == 400, f"{cid} 投影不守恒"


def test_projection_only_lands_on_controlled_hexes():
    world = _world()
    world.countries["asteria"].manpower_mobilized = 500
    proj = world.hex_garrison_projection("asteria")
    controlled = {c.key for c in world.controlled_hexes("asteria")}
    assert set(proj.keys()) <= controlled


def test_projection_is_deterministic_and_does_not_mutate_state():
    world = _world()
    world.countries["asteria"].manpower_mobilized = 500
    before = hashlib.sha256(world.model_dump_json().encode()).hexdigest()
    first = world.hex_garrison_projection("asteria")
    second = world.hex_garrison_projection("asteria")
    after = hashlib.sha256(world.model_dump_json().encode()).hexdigest()
    assert first == second
    assert before == after, "投影必须只读，不得改动世界状态"


def test_projection_reserve_parks_troops_on_capitals():
    world = _world()
    world.countries["asteria"].manpower_mobilized = 500
    proj = world.hex_garrison_projection("asteria")
    capitals = {c.key for c in world.capital_hexes("asteria")}
    assert capitals, "asteria 应有首府格"
    for key in capitals:
        assert proj.get(key, 0) > 0, f"首府格 {key} 应有后备驻军"


def test_projection_front_deployment_lands_on_front_border_regions():
    world = _world()
    world.countries["asteria"].manpower_mobilized = 300
    world.fronts["f1"] = Front(
        id="f1", war_id="w1",
        side_a_countries=["asteria"], side_b_countries=["calidor"],
        border_regions_a=["ast_1"], border_regions_b=["cal_2"],
        deployment_by_country={"asteria": 300},
    )
    proj = world.hex_garrison_projection("asteria")
    ast_1_keys = {c.key for c in world.region_hexes("ast_1")}
    assert sum(proj.values()) == 300
    assert set(proj.keys()) <= ast_1_keys, "前线部署必须落在该前线的本国边境地区"


def test_projection_region_garrison_stays_inside_its_region():
    world = _world()
    world.countries["asteria"].manpower_mobilized = 100
    world.regions["ast_1"].garrison = 100
    proj = world.hex_garrison_projection("asteria")
    ast_1_keys = {c.key for c in world.region_hexes("ast_1")}
    assert sum(proj.values()) == 100
    assert set(proj.keys()) <= ast_1_keys


def test_projection_empty_for_unknown_country_or_empty_grid():
    world = _world()
    assert world.hex_garrison_projection("atlantis") == {}
    world.hex_grid = {}
    assert world.hex_garrison_projection("asteria") == {}


def test_projection_does_not_change_scores():
    world = _world()
    world.countries["asteria"].manpower_mobilized = 500
    before = [(e.country_id, e.score) for e in compute_scores(world).entries]
    world.hex_garrison_projection("asteria")
    after = [(e.country_id, e.score) for e in compute_scores(world).entries]
    assert before == after
