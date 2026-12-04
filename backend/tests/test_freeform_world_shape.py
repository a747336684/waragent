"""v1.28：世界外形任意化后的回归。

背景：在 v1.28 之前，前端生成器总是把世界铺成一个**填满的正六边形**（hexesInRadius），
因此后端从未真正跑过「地图中间有洞、海岸凹凸」的地形。v1.28 把外形交给用户选（单块大陆 /
内海湖泊 / 多瓣半岛）后，以下三件事必须成立：

1. 网格邻接必须按**实际存在的格**算，海洋方向不能凭空长出邻居；
2. 带洞的地图仍能渲染出全局缩略图；
3. 提示词图例必须告诉模型「空白 = 海洋」，否则模型会把海当成无主空地去打。
"""

from pathlib import Path

import yaml

from app.agents.state_compiler import _build_mini_map
from app.domain.hexgrid import build_hex_grid, grid_neighbors, hex_key
from app.domain.models import Simulation, SimulationStatus
from app.domain.world import WorldState
from app.scenarios.loader import load_scenario_dict

DEFAULT_YAML_PATH = Path(__file__).resolve().parents[2] / "scenarios" / "default_world.yaml"


def _load_raw() -> dict:
    return yaml.safe_load(DEFAULT_YAML_PATH.read_text(encoding="utf-8"))


def _world_from(raw: dict, sim_id: str) -> WorldState:
    scenario = load_scenario_dict(raw).scenario
    sim = Simulation(
        id=sim_id,
        scenario_id=scenario.scenario_id,
        status=SimulationStatus.RUNNING,
        current_turn=1,
        max_turns=scenario.max_turns or 20,
        random_seed=scenario.random_seed,
    )
    return WorldState.from_scenario(sim, scenario)


def _punch_hole(raw: dict) -> tuple[int, int]:
    """从某个格数宽裕的 Region 里挖掉一格当内海，返回被挖掉的格。"""
    for region in raw["regions"]:
        cells = [tuple(c) for c in (region.get("hex_cells") or [])]
        if len(cells) <= 6:
            continue
        for victim in cells:
            rest = [c for c in cells if c != victim]
            # 挖完剩下的格仍须连通，否则会被场景校验直接退回
            seen = {rest[0]}
            stack = [rest[0]]
            dirs = ((1, 0), (1, -1), (0, -1), (-1, 0), (-1, 1), (0, 1))
            rest_set = set(rest)
            while stack:
                q, r = stack.pop()
                for dq, dr in dirs:
                    n = (q + dq, r + dr)
                    if n in rest_set and n not in seen:
                        seen.add(n)
                        stack.append(n)
            if len(seen) == len(rest):
                region["hex_cells"] = [list(c) for c in rest]
                return victim
    raise AssertionError("找不到可以挖洞的 Region")


def test_grid_neighbors_do_not_cross_sea() -> None:
    """被挖掉的格不得以任何形式出现在邻接关系里（否则部队会“踏海行军”）。"""
    raw = _load_raw()
    victim = _punch_hole(raw)
    world = _world_from(raw, "sim-freeform-hole")

    grid = world.hex_grid or {}
    assert grid, "带洞的世界未能构建网格"
    assert hex_key(*victim) not in grid, "海洋格不应存在于网格中"

    for cell in grid.values():
        for n in grid_neighbors(grid, cell):
            assert (n.q, n.r) != victim, "邻接关系穿过了海洋格"
            assert hex_key(n.q, n.r) in grid

    # 挖洞周边的格邻居数必然少于 6，证明确实形成了内海
    dirs = ((1, 0), (1, -1), (0, -1), (-1, 0), (-1, 1), (0, 1))
    around = [
        grid[hex_key(victim[0] + dq, victim[1] + dr)]
        for dq, dr in dirs
        if hex_key(victim[0] + dq, victim[1] + dr) in grid
    ]
    assert around, "挖洞位置周围没有陆地，样本不成立"
    assert any(len(grid_neighbors(grid, c)) < 6 for c in around)


def test_mini_map_renders_holed_world_and_marks_sea() -> None:
    """带内海的世界仍能出图，且图上那个位置是空白。"""
    raw = _load_raw()
    victim = _punch_hole(raw)
    world = _world_from(raw, "sim-freeform-map")

    mini_map = _build_mini_map(world)
    assert mini_map, "带洞的世界没能渲染出缩略图"

    rows = {}
    for line in mini_map.split("\n"):
        head, sep, tail = line.partition("|")
        if not sep or not head.strip().isdigit():
            continue
        rows[int(head.strip())] = tail
    assert rows, "缩略图没有任何地图行"

    q, r = victim
    col = 2 * q + r
    line = rows.get(r, "")
    assert col >= len(line) or line[col] == " ", "海洋格在缩略图上不是空白"


def test_mini_map_legend_explains_blank_as_sea() -> None:
    """图例必须把空白解释为海洋，否则模型会向不存在的格下达军事命令。"""
    world = _world_from(_load_raw(), "sim-freeform-legend")
    mini_map = _build_mini_map(world) or ""
    assert "空白 = 海洋或内海" in mini_map
    assert "既不能进攻也不能驻防" in mini_map
    # 「空白 = 海洋」必须并入原有的大写/小写那一行，不得单独多占一行：
    # 缩略图的尾部行数是其他测试与解析逻辑的隐含契约。
    lines = mini_map.split("\n")
    legend_idx = next(i for i, ln in enumerate(lines) if ln.startswith("图例："))
    assert len(lines) - legend_idx == 3, "缩略图尾部行数发生了变化"
    assert "空白 = 海洋或内海" in lines[legend_idx + 1]
