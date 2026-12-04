"""v1.1 六边形升级回归测试（施工规格 §25.1–25.7，按 §23 惯例新增）。

覆盖：
- Region.hex_center / hex_cells / border_features 字段验证与默认值（§25.4，旧场景向后兼容）。
- state_compiler._region_descriptor 消费 border_features 生成边界文案（§25.5）。
- 迷你地图生成/缺失与冲突避免行为（§25.6）。
- 根目录 scenarios/default_world.yaml 是唯一默认场景真源（§25.7 / v2 G4）。
- 旧场景（default_world.yaml）与 5 份前端预设快照的每个 Region 均严格落在 6~10 格，且互不重叠、各自连通（§25.4）。
"""
from __future__ import annotations

import json
from pathlib import Path

import yaml

from app.agents.state_compiler import (
    _border_features_digest,
    _build_mini_map,
    _mini_map_frame,
    _region_descriptor,
)
from app.domain.enums import SimulationStatus
from app.domain.models import Country, Persona, Region, Simulation
from app.domain.world import WorldState
from app.scenarios.loader import load_scenario

REPO_ROOT = Path(__file__).resolve().parents[2]
ROOT_YAML_PATH = REPO_ROOT / "scenarios" / "default_world.yaml"
MIN_CELLS_HARD_FLOOR = 6
MAX_CELLS_HARD_CAP = 10


def _bootstrap_world_from(path: Path) -> WorldState:
    lr = load_scenario(path)
    sim = Simulation(
        id="sim-hex-test",
        scenario_id=lr.scenario.scenario_id,
        status=SimulationStatus.RUNNING,
        current_turn=0,
        max_turns=lr.scenario.max_turns or 50,
        random_seed=lr.scenario.random_seed,
    )
    return WorldState.from_scenario(sim, lr.scenario)


def _make_region(region_id: str, **overrides) -> Region:
    base = dict(
        id=region_id,
        name=region_id,
        owner_country_id="c1",
        controller_country_id="c1",
        population=100,
        food_output=10,
        industrial_output=10,
        terrain="PLAINS",
        fortification_level=0,
        infrastructure=0.5,
        neighbors=[],
        geometry=[[0, 0], [1, 0], [1, 1]],
    )
    base.update(overrides)
    return Region(**base)


# ------------------------------------------------------------------ §25.4 字段与默认值
def test_region_hex_fields_default_to_none_and_empty_dict() -> None:
    """旧场景/未指定六边形字段时，hex_center/hex_cells 默认 None，border_features 默认空 dict，不报错。"""
    region = _make_region("r1")
    assert region.hex_center is None
    assert region.hex_cells is None
    assert region.border_features == {}


def test_region_hex_center_accepts_valid_qr_pair() -> None:
    region = _make_region("r2", hex_center=[3, -2], hex_cells=[[3, -2], [3, -1]], border_features={"r1": ["山地屏障"]})
    assert region.hex_center == [3, -2]
    assert region.hex_cells == [[3, -2], [3, -1]]
    assert region.border_features == {"r1": ["山地屏障"]}


def test_region_hex_center_rejects_wrong_length() -> None:
    """§25.4：hex_center 必须是长度 2 的 [q, r]，非法长度应报错。"""
    try:
        _make_region("r3", hex_center=[1, 2, 3])
    except Exception:
        return
    raise AssertionError("hex_center 长度错误时应该校验失败")


# ------------------------------------------------------------------ §25.5 border_features 消费
def test_border_features_digest_none_when_empty() -> None:
    region = _make_region("r4")
    assert _border_features_digest(region) is None


def test_border_features_digest_formats_labels() -> None:
    region = _make_region("r5", border_features={"r1": ["山地屏障"], "r2": ["海岸走廊"]})
    digest = _border_features_digest(region)
    assert digest is not None
    assert "经山地屏障与r1接壤" in digest
    assert "经海岸走廊与r2接壤" in digest


def test_region_descriptor_appends_border_features_text() -> None:
    """§25.5：生成器写入的 border_features 标签必须真正进入 _region_descriptor 输出的提示词文本。"""
    region = _make_region(
        "r6",
        hex_center=[1, 1],
        border_features={"r1": ["山地屏障"]},
    )
    desc = _region_descriptor(region)
    assert desc is not None
    # v1.18：删除裸轴向坐标 "@ (q,r)"（与缩略图的（行,列）并行且模型从未引用）。
    # 不传 frame 时不附加（行,列），这里只验证地形/归属与边界特征仍在。
    assert "@ (" not in desc
    assert desc.startswith("r6：")
    assert "经山地屏障与r1接壤" in desc


def test_region_descriptor_with_frame_keeps_mini_map_coords() -> None:
    """v1.18：传入 frame 时仍须输出与缩略图逐字对应的（行,列）——这才是模型能用的定位信息。"""
    region = _make_region("r6b", hex_center=[1, 1])
    desc = _region_descriptor(region, _mini_map_frame(_bootstrap_world_with_regions([region])))
    assert desc is not None
    assert "缩略图(行" in desc
    assert "@ (" not in desc


def test_region_descriptor_none_without_hex_center() -> None:
    """旧场景无 hex_center 时仍返回 None，不因 border_features 消费而改变向后兼容行为。"""
    region = _make_region("r7", border_features={"r1": ["山地屏障"]})
    assert _region_descriptor(region) is None


# ------------------------------------------------------------------ §25.6 迷你地图
def _bootstrap_world_with_regions(regions: list[Region]) -> WorldState:
    country = Country(
        id="c1",
        name="C1",
        color="#ffffff",
        treasury=1000,
        food_stock=100,
        industry=0.5,
        stability=0.5,
        war_exhaustion=0.0,
        diplomatic_reputation=0.5,
        manpower_available=1000,
        military_quality=0.5,
        logistics_capacity=1.0,
        capital_region_id=regions[0].id,
        persona=Persona(risk_tolerance=0.5, diplomatic_style="pragmatic", aggression=0.5, honor_commitments=0.5),
        readiness=0.5,
        morale=0.5,
    )
    sim = Simulation(
        id="sim-minimap-test",
        scenario_id="unit-test",
        status=SimulationStatus.RUNNING,
        current_turn=0,
        max_turns=10,
        random_seed=1,
    )
    # 相常量块（economy/military/politics/peace_constants）与本测试无关，直接复用默认 default_world.yaml 加载后的真实常量，
    # 避免在测试中重复编写它们的大量必填字段。
    reference = _bootstrap_world_from(ROOT_YAML_PATH)
    world = WorldState(
        simulation=sim,
        countries={country.id: country},
        regions={r.id: r for r in regions},
        economy_constants=reference.economy_constants,
        military_constants=reference.military_constants,
        politics_constants=reference.politics_constants,
        peace_constants=reference.peace_constants,
    )
    return world


def test_mini_map_none_without_any_hex_center() -> None:
    world = _bootstrap_world_with_regions([_make_region("r1")])
    assert _build_mini_map(world) is None


def test_mini_map_present_with_hex_center() -> None:
    world = _bootstrap_world_with_regions([_make_region("r1", hex_center=[0, 0])])
    mini_map = _build_mini_map(world)
    assert mini_map is not None
    assert "图例" in mini_map


def test_mini_map_avoids_collision_when_regions_share_grid_cell() -> None:
    """§25.6 小修正：多个 Region 的 (q,r) 线性映射到同一固定网格时，应试图把其中一个挖到附近空位，而不是直接覆盖。"""
    # 15x15 网格下，q 跨度极小、r 跨度很大时，多个不同 q 的点仍可能四舍五入落到同一格；
    # 这里直接构造两个 hex_center 完全相同的 Region（最极端的碰撞场景）来验证不会互相抹掉。
    regions = [
        _make_region("r1", hex_center=[0, 0], owner_country_id="c1", controller_country_id="c1"),
        _make_region("r2", hex_center=[0, 0], owner_country_id="c1", controller_country_id="c1"),
        _make_region("r3", hex_center=[10, 10], owner_country_id="c1", controller_country_id="c1"),
    ]
    world = _bootstrap_world_with_regions(regions)
    mini_map = _build_mini_map(world)
    assert mini_map is not None
    body = mini_map.split("\n")[1:-2]  # 去掉首行提示与末两行图例
    occupied_cells = sum(row.count("A") for row in body)
    # 三个地区同属一国（符号相同），碰撞处理应尽量把它们分散到不同格，而不是让计数坍缩成 1。
    assert occupied_cells >= 2


# ------------------------------------------------------------------ §25.7 预设与旧场景同步
def test_backend_default_world_is_generated_from_the_only_source() -> None:
    """A6：根目录仍是唯一真源；backend 路径是逐字生成的兼容镜像。"""
    assert ROOT_YAML_PATH.is_file()
    generated = REPO_ROOT / "backend" / "app" / "scenarios" / "default_world.yaml"
    assert generated.is_file()
    assert generated.read_bytes() == ROOT_YAML_PATH.read_bytes()

    root_raw = yaml.safe_load(ROOT_YAML_PATH.read_text(encoding="utf-8"))
    assert root_raw["court_enabled"] is True
    assert root_raw.get("court_constants")
    assert set(root_raw.get("courts", {})) == {country["id"] for country in root_raw["countries"]}
    root_centers = {region["id"]: region.get("hex_center") for region in root_raw["regions"]}
    assert sum(1 for center in root_centers.values() if center) == len(root_raw["regions"])


def test_default_world_loads_with_hex_fields_populated() -> None:
    """旧场景经拟合后应能正常加载，且每个 Region 都带有 hex_center/hex_cells，不破坏原有加载流程。"""
    world = _bootstrap_world_from(ROOT_YAML_PATH)
    assert len(world.regions) == 24
    for region in world.regions.values():
        assert region.hex_center is not None
        assert region.hex_cells is not None and len(region.hex_cells) >= 1


def _hex_cells_connected(cells: set[tuple[int, int]]) -> bool:
    """六边形 axial 坐标集合是否为单一连通块。"""
    if not cells:
        return False
    dirs = [(1, 0), (1, -1), (0, -1), (-1, 0), (-1, 1), (0, 1)]
    start = next(iter(cells))
    seen = {start}
    stack = [start]
    while stack:
        q, r = stack.pop()
        for dq, dr in dirs:
            nb = (q + dq, r + dr)
            if nb in cells and nb not in seen:
                seen.add(nb)
                stack.append(nb)
    return len(seen) == len(cells)


def test_default_world_region_cell_counts_within_6_to_10() -> None:
    """§25.4：旧场景经 scripts/fit_default_world_hexes.py 重新拟合后，每个 Region 都必须落在 6~10 格。

    首版反向拟合留下 5 个 1~4 格的地区（cal_cap / cal_1 / cal_2 / dra_2 / fer_2，均值 5.46），
    那是“只搬格子、不重排”的妥协。现在拟合脚本以 hex_center 为拓扑骨架重新生长，不再保留越界例外。
    """
    world = _bootstrap_world_from(ROOT_YAML_PATH)
    sizes = {rid: len(region.hex_cells or []) for rid, region in world.regions.items()}
    out_of_range = {
        rid: s for rid, s in sizes.items() if not (MIN_CELLS_HARD_FLOOR <= s <= MAX_CELLS_HARD_CAP)
    }
    assert out_of_range == {}, out_of_range


def test_default_world_hex_cells_are_disjoint_and_connected() -> None:
    """§25.4：两个地区不得共用同一个格，且每个地区自身必须是连通块。"""
    world = _bootstrap_world_from(ROOT_YAML_PATH)
    seen: dict[tuple[int, int], str] = {}
    for rid, region in world.regions.items():
        cells = {(c[0], c[1]) for c in (region.hex_cells or [])}
        for cell in cells:
            assert cell not in seen, f"{rid} 与 {seen.get(cell)} 共用格 {cell}"
            seen[cell] = rid
        assert _hex_cells_connected(cells), f"{rid} 的 hex_cells 不连通"


# ------------------------------------------------------------------ §25.4 前端预设快照产物自检
def test_hex_preset_snapshots_all_regions_within_6_to_10() -> None:
    """§25.4：hexWorldGen.ts 产出的 5 份预设快照，每个 Region 都必须是 6~10 格。

    回归护栏：首版只做边界格迁移、Region 数被 regionsPerCountryMax 卡死，
    121 个 Region 里 51 个（42%）越界（最大 17 格、最小 1 格）。
    现在 Region 数按面积动态增减（超额拆分、不足合并），产物必须零越界。
    """
    snapshot_dir = REPO_ROOT / "frontend" / "src" / "features" / "setup" / "hexPresetSnapshots"
    snapshots = sorted(snapshot_dir.glob("*.json"))
    assert len(snapshots) == 5, [p.name for p in snapshots]

    for path in snapshots:
        payload = json.loads(path.read_text(encoding="utf-8"))
        regions = payload["regions"]
        assert regions, path.name
        sizes = {r["id"]: len(r.get("hex_cells") or []) for r in regions}
        out_of_range = {
            rid: s for rid, s in sizes.items() if not (MIN_CELLS_HARD_FLOOR <= s <= MAX_CELLS_HARD_CAP)
        }
        assert out_of_range == {}, f"{path.name}: {out_of_range}"

        seen: dict[tuple[int, int], str] = {}
        for region in regions:
            cells = {(c[0], c[1]) for c in (region.get("hex_cells") or [])}
            for cell in cells:
                assert cell not in seen, f"{path.name}: {region['id']} 与 {seen.get(cell)} 共用格 {cell}"
                seen[cell] = region["id"]
            assert _hex_cells_connected(cells), f"{path.name}: {region['id']} 的 hex_cells 不连通"


def test_default_world_mini_map_and_descriptor_wire_border_features() -> None:
    """旧场景中至少有一个带 border_features 的 Region，其 _region_descriptor 输出应包含接壤文案；迷你地图应成功生成。"""
    world = _bootstrap_world_from(ROOT_YAML_PATH)
    described_with_border = [
        _region_descriptor(r) for r in world.regions.values() if r.border_features
    ]
    assert any(d and "接壤" in d for d in described_with_border)
    assert _build_mini_map(world) is not None


def test_legacy_scenario_without_hex_gets_backfilled_coordinates() -> None:
    """§25.6/§25.7：不带 hex_center / hex_cells 的旧场景必须在加载层拿到六边形坐标。

    回归目标：这正是「前端地图没有六边形、提示词没有坐标与缩略地图」的根因——
    两侧都以 hex 字段为开关，旧版生成器与用户上传的 YAML 都不带这些字段。
    """
    from app.scenarios.loader import load_scenario_dict

    raw = yaml.safe_load(ROOT_YAML_PATH.read_text(encoding="utf-8"))
    for region in raw["regions"]:
        region.pop("hex_center", None)
        region.pop("hex_cells", None)
    assert not any(r.get("hex_center") for r in raw["regions"])

    scenario = load_scenario_dict(raw).scenario

    all_cells: list[tuple[int, int]] = []
    for region in scenario.regions:
        assert region.hex_center is not None, f"{region.id} 未回填 hex_center"
        cells = region.hex_cells or []
        assert MIN_CELLS_HARD_FLOOR <= len(cells) <= MAX_CELLS_HARD_CAP, (
            f"{region.id} 回填后为 {len(cells)} 格，超出 6~10"
        )
        assert _hex_cells_connected([tuple(c) for c in cells])
        all_cells.extend(tuple(c) for c in cells)
    assert len(all_cells) == len(set(all_cells)), "回填的 hex_cells 出现重叠"

    sim = Simulation(
        id="sim-hex-backfill",
        scenario_id=scenario.scenario_id,
        status=SimulationStatus.RUNNING,
        current_turn=0,
        max_turns=scenario.max_turns or 50,
        random_seed=scenario.random_seed,
    )
    world = WorldState.from_scenario(sim, scenario)
    assert _build_mini_map(world) is not None, "回填后仍未生成全局缩略地图"
    for region in world.regions.values():
        assert _region_descriptor(region) is not None


def test_scenario_with_explicit_hex_center_is_not_overwritten() -> None:
    """§25.7：已显式提供 hex_center 的场景（如拟合过的 default_world）不得被回填改写。"""
    from app.scenarios.loader import load_scenario_dict

    raw = yaml.safe_load(ROOT_YAML_PATH.read_text(encoding="utf-8"))
    expected = {r["id"]: list(r["hex_center"]) for r in raw["regions"]}

    scenario = load_scenario_dict(raw).scenario

    for region in scenario.regions:
        assert list(region.hex_center or []) == expected[region.id], (
            f"{region.id} 的既有 hex_center 被回填覆盖"
        )
