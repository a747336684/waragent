"""§27.1 六边形网格地基（v1.3 升级第 1 步）。

本步的验收标准有两条，缺一不可：
  1. 格子真的成为了一等实体（有状态、有邻接、有索引）；
  2. **零行为变化**——战斗/占领/计分仍全部跑在 Region 层。
"""
from __future__ import annotations

from pathlib import Path

from app.domain.enums import Terrain
from app.domain.hexgrid import (
    TERRAIN_MOVE_COST,
    build_hex_grid,
    hex_distance,
    hex_key,
    hex_neighbors,
    parse_hex_key,
)
from app.domain.models import Simulation
from app.domain.world import WorldState
from app.engine.scoring import compute_scores
from app.scenarios.loader import load_scenario

YAML_PATH = Path(__file__).resolve().parents[2] / "scenarios" / "default_world.yaml"


def _world() -> WorldState:
    lr = load_scenario(YAML_PATH)
    sim = Simulation(
        id="sim-hexcell",
        scenario_id=lr.scenario.scenario_id,
        current_turn=1,
        max_turns=lr.scenario.max_turns or 50,
        random_seed=lr.scenario.random_seed,
    )
    return WorldState.from_scenario(sim, lr.scenario)


# ---------------------------------------------------------------- 坐标工具
def test_hex_key_roundtrip_handles_negative_coords() -> None:
    for q, r in [(0, 0), (3, -7), (-12, 5), (-1, -1)]:
        assert parse_hex_key(hex_key(q, r)) == (q, r)


def test_every_hex_has_exactly_six_neighbor_coords() -> None:
    nbs = hex_neighbors(4, -2)
    assert len(nbs) == 6
    assert len(set(nbs)) == 6
    # 邻接必须互相：若 B 是 A 的邻，则 A 必在 B 的邻里
    for nb in nbs:
        assert (4, -2) in hex_neighbors(*nb)


def test_hex_distance_is_one_for_neighbors_and_zero_for_self() -> None:
    assert hex_distance((0, 0), (0, 0)) == 0
    for nb in hex_neighbors(0, 0):
        assert hex_distance((0, 0), nb) == 1
    assert hex_distance((0, 0), (3, 0)) == 3


def test_every_terrain_has_a_move_cost() -> None:
    """第 2 步要用地形算移动力，不能漏枚举。"""
    for terrain in Terrain:
        assert terrain in TERRAIN_MOVE_COST, terrain
    assert TERRAIN_MOVE_COST[Terrain.MOUNTAINS] > TERRAIN_MOVE_COST[Terrain.PLAINS]


# ---------------------------------------------------------------- 网格构建
def test_grid_covers_every_region_cell_exactly_once() -> None:
    world = _world()
    expected = sum(len(r.hex_cells or []) for r in world.regions.values())
    assert expected == 168, expected
    assert len(world.hex_grid) == 168, len(world.hex_grid)


def test_grid_cells_match_region_hex_cells_exactly() -> None:
    """网格必须是 Region.hex_cells 的派生物，不得另搞一套平行定义。"""
    world = _world()
    for region in world.regions.values():
        want = {hex_key(int(q), int(r)) for q, r in (region.hex_cells or [])}
        got = {c.key for c in world.region_hexes(region.id)}
        assert want == got, region.id


def test_each_cell_inherits_region_terrain_and_controller() -> None:
    world = _world()
    for cell in world.hex_grid.values():
        region = world.regions[cell.region_id]
        assert cell.terrain is region.terrain
        assert cell.owner_country_id == region.owner_country_id
        assert cell.controller_country_id == (
            region.controller_country_id or region.owner_country_id
        )


def test_each_region_has_exactly_one_capital_hex() -> None:
    """第 6 步“控制首府格即得 Region”依赖首府格唯一。"""
    world = _world()
    for region in world.regions.values():
        caps = [c for c in world.region_hexes(region.id) if c.is_region_capital]
        assert len(caps) == 1, f"{region.id} 的首府格数为 {len(caps)}"
        assert [caps[0].q, caps[0].r] == list(region.hex_center)


def test_grid_is_empty_for_scenarios_without_hex_cells() -> None:
    """旧场景不得报错，只是没有网格。"""

    class _FakeRegion:
        id = "r1"
        owner_country_id = "a"
        controller_country_id = None
        terrain = Terrain.PLAINS
        hex_cells = None
        hex_center = None

    assert build_hex_grid([_FakeRegion()]) == {}


# ---------------------------------------------------------------- 邻接与连通
def test_grid_neighbors_are_reciprocal_and_capped_at_six() -> None:
    world = _world()
    for cell in world.hex_grid.values():
        nbs = world.hex_neighbors_of(cell)
        assert len(nbs) <= 6
        for nb in nbs:
            assert cell.key in {x.key for x in world.hex_neighbors_of(nb)}


def test_map_has_internal_borders_between_countries() -> None:
    """第 4 步要用边境格派生前线，地图必须真的存在国界格。"""
    world = _world()
    for cid in world.countries:
        if not world.controlled_hexes(cid):
            continue
        assert world.border_hexes(cid), f"{cid} 竟然没有边境格"


def test_border_hexes_are_a_subset_of_controlled_hexes() -> None:
    world = _world()
    for cid in world.countries:
        owned = {c.key for c in world.controlled_hexes(cid)}
        assert {c.key for c in world.border_hexes(cid)} <= owned, cid


def test_supply_reachability_is_a_subset_of_controlled_hexes() -> None:
    world = _world()
    for cid in world.countries:
        owned = {c.key for c in world.controlled_hexes(cid)}
        assert world.supplied_hexes(cid) <= owned, cid


def test_capital_hex_is_always_in_supply_of_its_own_country() -> None:
    world = _world()
    for cid in world.countries:
        supplied = world.supplied_hexes(cid)
        for cap in world.capital_hexes(cid):
            assert cap.key in supplied, f"{cid} 的首府格 {cap.key} 竟然断补给"


# ------------------------------------------------- 控制权（v1.16：方向已由格反推区）
# 原 test_sync_pushes_region_control_change_down_to_cells 验证的是第 1 步的
# WorldState.sync_hex_control_from_regions（区 -> 格）。第 6 步已改为由格层分布
# 反推 Region 控制权（hexwar.sync_region_control_from_hexes），旧方法及其测试一并删除；
# 反向同步的回归覆盖见 tests/test_hexwar.py::第 6 步系列。


def test_controlled_hex_count_agrees_with_scoring() -> None:
    """网格与 §26 计分必须数得一样多，否则第 6 步切换口径时会错位。"""
    world = _world()
    board = compute_scores(world)
    for entry in board.entries:
        assert len(world.controlled_hexes(entry.country_id)) == entry.territory_hexes, (
            entry.country_id
        )


# ---------------------------------------------------------------- 向后兼容
def test_worldstate_with_grid_survives_json_roundtrip() -> None:
    """快照走 model_dump_json，网格必须能原样存取。"""
    world = _world()
    revived = WorldState.model_validate_json(world.model_dump_json())
    assert len(revived.hex_grid) == len(world.hex_grid)
    sample = next(iter(world.hex_grid))
    assert revived.hex_grid[sample].region_id == world.hex_grid[sample].region_id
    assert revived.hex_grid[sample].terrain is world.hex_grid[sample].terrain


def test_old_snapshot_without_hex_grid_still_loads() -> None:
    """v1.2 以前的快照没有 hex_grid 字段，不得反序列化失败。"""
    world = _world()
    raw = world.model_dump()
    raw.pop("hex_grid")
    revived = WorldState.model_validate(raw)
    assert revived.hex_grid == {}


def test_grid_does_not_change_scores() -> None:
    """第 1 步是纯地基：引入网格不得改变任何现有结算结果。"""
    world = _world()
    with_grid = {e.country_id: e.score for e in compute_scores(world).entries}
    world.hex_grid = {}
    without_grid = {e.country_id: e.score for e in compute_scores(world).entries}
    assert with_grid == without_grid
