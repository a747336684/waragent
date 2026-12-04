"""§25.6 回归：提示词缩略地图必须与前端 hex_cells 逐格一致，且不得触发分段预算降级。

背景：旧实现把每个地区的 hex_center 采样到固定 15x15 网格（一个地区只占 1 个字符），
丢弃了全部 hex_cells，导致提示词里的地图与前端所见完全对不上。
"""
from __future__ import annotations

import pathlib

from app.agents.prompt_builder import NON_TRIMMABLE, SECTION_BUDGETS, render_prompt
from app.agents.memories import MemoryStore
from app.agents.state_compiler import (
    _build_mini_map,
    _country_symbols,
    _mini_map_cells,
    _mini_map_coords,
    _mini_map_frame,
    _region_notes_for,
    compile_decision_package,
)
from app.agents.tokens import estimate_tokens
from app.domain.enums import SimulationStatus
from app.domain.models import Simulation
from app.domain.world import WorldState
from app.scenarios.loader import load_scenario

YAML_PATH = pathlib.Path(__file__).resolve().parents[2] / "scenarios" / "default_world.yaml"


def _world() -> WorldState:
    lr = load_scenario(YAML_PATH)
    sim = Simulation(
        id="sim-map-fidelity",
        scenario_id=lr.scenario.scenario_id,
        status=SimulationStatus.RUNNING,
        current_turn=1,
        max_turns=lr.scenario.max_turns or 50,
        random_seed=lr.scenario.random_seed,
    )
    return WorldState.from_scenario(sim, lr.scenario)


def _map_body(mini_map: str) -> dict[int, str]:
    """把缩略图正文解成 {行号: 该行字符}。"""
    rows: dict[int, str] = {}
    for line in mini_map.splitlines():
        head, sep, body = line.partition("|")
        if sep and head.strip().isdigit():
            rows[int(head.strip())] = body
    return rows


def test_mini_map_renders_every_hex_cell_not_just_region_centers() -> None:
    """缩略图上的字母总数必须等于全世界 hex_cells 总数（前端着色的同一份数据）。"""
    world = _world()
    mini_map = _build_mini_map(world)
    assert mini_map is not None

    total_cells = sum(len(r.hex_cells or []) for r in world.regions.values())
    assert total_cells > 0

    painted = sum(
        1 for body in _map_body(mini_map).values() for ch in body if ch != " "
    )
    assert painted == total_cells, (
        f"缩略图只画了 {painted} 格，但世界共有 {total_cells} 格，与前端不一致"
    )
    # 旧实现的字符数等于地区数，远小于格数，这里显式钉住回归方向。
    assert painted > len(world.regions)


def test_mini_map_cell_ownership_matches_frontend_data() -> None:
    """逐格比对：每一格的字母必须等于该格实控国的符号。"""
    world = _world()
    mini_map = _build_mini_map(world)
    frame = _mini_map_frame(world)
    assert mini_map is not None and frame is not None
    col_min, row_min, step = frame
    assert step == 1, "default_world 应无需缩放，便于做严格逐格比对"

    rows = _map_body(mini_map)
    symbols = _country_symbols(world)
    for (col, row), owner in _mini_map_cells(world).items():
        body = rows[row - row_min]
        assert body[col - col_min] == symbols[owner]


def test_region_descriptor_coordinates_point_at_the_right_map_cell() -> None:
    """地区坐标参考里的（行,列）必须能在缩略图上直接定位到该国领土。"""
    world = _world()
    mini_map = _build_mini_map(world)
    frame = _mini_map_frame(world)
    assert mini_map is not None and frame is not None
    rows = _map_body(mini_map)
    symbols = _country_symbols(world)

    for region in world.regions.values():
        row, col = _mini_map_coords(region.hex_center, frame)
        owner = region.controller_country_id or region.owner_country_id
        assert rows[row][col] == symbols[owner], (
            f"{region.id} 的缩略图坐标(行{row},列{col})没有落在本国领土上"
        )

    notes = _region_notes_for(world, list(world.regions))
    assert notes and all("缩略图(行" in n for n in notes), "坐标参考缺少缩略图行列号"


def test_prompt_renders_without_budget_degradation_for_every_country() -> None:
    """回归两个 DEGRADED：LEGAL_ACTIONS 加入坐标参考后曾超出 300 分段预算，
    而它属于 NON_TRIMMABLE，会直接抛 PromptBudgetExceeded 使整国降级。"""
    world = _world()
    store = MemoryStore()
    assert "LEGAL_ACTIONS" in NON_TRIMMABLE

    for cid in sorted(world.countries):
        pkg = compile_decision_package(country_id=cid, world=world, memory_store=store)
        rendered = render_prompt(pkg)  # 超预算会直接抛异常
        text = rendered.prompt_text
        assert "全局六边形地图" in text, f"{cid} 的提示词缺少缩略地图"
        assert "行 = r，列 = 2q + r" in text, f"{cid} 的提示词缺少格键与地图的换算规则"


def test_legal_actions_budget_covers_coordinate_reference() -> None:
    """分段预算必须真的盖得住带坐标参考的 LEGAL_ACTIONS。"""
    from app.agents.prompt_builder import _render_legal_actions

    world = _world()
    store = MemoryStore()
    for cid in sorted(world.countries):
        pkg = compile_decision_package(country_id=cid, world=world, memory_store=store)
        used = estimate_tokens(_render_legal_actions(pkg.legal_actions))
        assert used <= SECTION_BUDGETS["LEGAL_ACTIONS"], (
            f"{cid} 的 LEGAL_ACTIONS 占 {used} tokens，超出预算"
            f" {SECTION_BUDGETS['LEGAL_ACTIONS']}"
        )
