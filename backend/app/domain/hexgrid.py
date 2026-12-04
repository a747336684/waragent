"""§27.1 六边形网格地基（v1.3 升级第 1 步）。

背景：v1.1/v1.2 引入的六边形一直只是**展示物**：``Region.hex_cells`` 是一串
裸坐标，只被前端渲染、缩略地图与（v1.6 起）计分的格数统计消费。
格子之间甚至不存在邻接关系——全库的相邻判断都走 ``Region.neighbors``。

本模块把六边形提升为**一等公民**，为“Region 管战略、Hex 管战争”的两层结构
打地基。本步只建模型与索引，**不改变任何现有行为**：战斗、占领、计分仍全部
跑在 Region 层。后续步骤（部队下沉、逐格战斗、前线派生、补给线、占领进度）
均以本模块为前提。

坐标系：**axial (q, r)**，与 v1.1 以来的 ``hex_center`` / ``hex_cells`` 完全一致，
也与前端 ``hexLayout.ts`` 一致，因此不需要任何坐标迁移。
"""
from __future__ import annotations

import collections
import heapq
from typing import Callable, Iterable, Iterator

from pydantic import BaseModel, ConfigDict, Field

from app.domain.enums import Terrain

# axial 坐标系的六个方向。顺序固定，保证寻路与遍历结果可复现。
HEX_DIRECTIONS: tuple[tuple[int, int], ...] = (
    (1, 0),
    (1, -1),
    (0, -1),
    (-1, 0),
    (-1, 1),
    (0, 1),
)

# 地形移动成本（行动力点）。本步只定义数据，尚无消费者；
# 第 2 步「军队部署到六边形」会用它做每回合 1~2 格的移动结算。
TERRAIN_MOVE_COST: dict[Terrain, int] = {
    Terrain.PLAINS: 1,
    Terrain.COASTAL: 1,
    Terrain.FOREST: 2,
    Terrain.HILLS: 2,
    Terrain.URBAN: 2,
    Terrain.MOUNTAINS: 3,
}

DEFAULT_MOVE_COST = 1


def hex_key(q: int, r: int) -> str:
    """格子的稳定字符串主键。

    用字符串而不是元组作键，是为了让 ``WorldState`` 能直接 JSON 序列化入快照
    （快照走 ``model_dump_json``，dict 的键必须是字符串）。
    """
    return f"{q},{r}"


def parse_hex_key(key: str) -> tuple[int, int]:
    q_str, r_str = key.split(",")
    return int(q_str), int(r_str)


def hex_neighbors(q: int, r: int) -> list[tuple[int, int]]:
    """六个相邻格的坐标（不管是否存在于地图上）。"""
    return [(q + dq, r + dr) for dq, dr in HEX_DIRECTIONS]


def hex_distance(a: tuple[int, int], b: tuple[int, int]) -> int:
    """axial 坐标下的六边形距离（格数）。"""
    aq, ar = a
    bq, br = b
    dq = aq - bq
    dr = ar - br
    return (abs(dq) + abs(dq + dr) + abs(dr)) // 2


class HexCell(BaseModel):
    """一个六边形格的基础状态（升级方案第 1 项）。

    字段对应关系：
      * 所属 Region -> ``region_id``
      * 地形         -> ``terrain``
      * 当前控制国   -> ``controller_country_id``
      * 驻军数量     -> ``garrison``
      * 补给状态     -> ``supplied``

    人口/工业/粮食/外交仍然留在 Region 层，格子不重复承载这些属性。
    """

    model_config = ConfigDict(extra="forbid")

    q: int
    r: int
    region_id: str = Field(min_length=1)
    # 名义所有国 vs 实际控制国。第 6 步「Region 占领进度」依赖这两者的分离：
    # 打下来先变 controller，和谈后才变 owner。
    owner_country_id: str = Field(min_length=1)
    controller_country_id: str = Field(min_length=1)
    terrain: Terrain
    garrison: int = Field(default=0, ge=0)
    # 补给状态。第 5 步会改为“能否经连续友方格连回首都”的 BFS 结果；
    # 本步先一律为 True，保证零行为变化。
    supplied: bool = True
    # 是否为该 Region 的首府格（= Region.hex_center）。
    # 第 6 步“控制首府格即获得 Region 控制权”与第 7 步目标推荐都需要它。
    is_region_capital: bool = False

    @property
    def key(self) -> str:
        return hex_key(self.q, self.r)

    @property
    def coords(self) -> tuple[int, int]:
        return (self.q, self.r)

    @property
    def move_cost(self) -> int:
        return TERRAIN_MOVE_COST.get(self.terrain, DEFAULT_MOVE_COST)

    @property
    def occupied(self) -> bool:
        """被非所有国实际控制（即已被攻占但未割让）。"""
        return self.controller_country_id != self.owner_country_id


def build_hex_grid(regions: Iterable) -> dict[str, HexCell]:
    """从现有 Region 派生出全图格子索引。

    为什么是“派生”而不是“新数据源”：场景 YAML、前端快照、坐标回填都已经产出
    ``hex_cells``，再弄一套平行的格子定义会立刻造成两边不一致。本函数保证
    格子集合永远等于 ``Region.hex_cells`` 的并集。

    地形与控制国先从所属 Region 继承（本步内同一 Region 的格子同质）；
    第 3 步开始，``controller_country_id`` 会逐格分化。

    旧场景（无 hex_cells）直接返回空网格，不报错：网格属于增强项，缺失时
    整个系统仍按 Region 层运行。
    """
    grid: dict[str, HexCell] = {}
    for region in regions:
        cells = getattr(region, "hex_cells", None)
        if not cells:
            continue
        center = getattr(region, "hex_center", None)
        center_key = hex_key(int(center[0]), int(center[1])) if center else None
        controller = (
            getattr(region, "controller_country_id", None)
            or region.owner_country_id
        )
        for cell in cells:
            q, r = int(cell[0]), int(cell[1])
            key = hex_key(q, r)
            if key in grid:
                # 两个 Region 声明了同一格。生成器不应产生这种数据，但手写 YAML 可能；
                # 先到先得，保证网格不会因脏数据而崩掉。
                continue
            grid[key] = HexCell(
                q=q,
                r=r,
                region_id=region.id,
                owner_country_id=region.owner_country_id,
                controller_country_id=controller,
                terrain=region.terrain,
                garrison=0,
                supplied=True,
                is_region_capital=(key == center_key),
            )
    return grid


def grid_neighbors(grid: dict[str, HexCell], cell: HexCell) -> list[HexCell]:
    """格子在**地图上实际存在**的邻格。地图边缘自然少于 6 个。"""
    out: list[HexCell] = []
    for q, r in hex_neighbors(cell.q, cell.r):
        nb = grid.get(hex_key(q, r))
        if nb is not None:
            out.append(nb)
    return out


def connected_component(
    grid: dict[str, HexCell], start_keys: Iterable[str], predicate
) -> set[str]:
    """从若干起点出发、只穿过满足 ``predicate`` 的格子的连通块。

    第 5 步的补给线就是这个函数的一次调用（起点 = 首都格，
    predicate = 友方控制），因此地基阶段先把它做出来并测试好。
    """
    seen: set[str] = set()
    queue: collections.deque[str] = collections.deque()
    for key in start_keys:
        cell = grid.get(key)
        if cell is not None and predicate(cell) and key not in seen:
            seen.add(key)
            queue.append(key)
    while queue:
        cur = grid[queue.popleft()]
        for nb in grid_neighbors(grid, cur):
            if nb.key not in seen and predicate(nb):
                seen.add(nb.key)
                queue.append(nb.key)
    return seen


def iter_border_cells(
    grid: dict[str, HexCell], country_id: str
) -> Iterator[HexCell]:
    """本国控制、且至少有一个邻格不属于本国的格——即边境格。

    第 4 步“用边境六边形自动生成前线”以此为基础。
    """
    for cell in grid.values():
        if cell.controller_country_id != country_id:
            continue
        for nb in grid_neighbors(grid, cell):
            if nb.controller_country_id != country_id:
                yield cell
                break


# ------------------------------------------------------------ 第 2 步：兵力摊派与机动


def distribute_troops(total: int, weights: dict[str, int]) -> dict[str, int]:
    """把 ``total`` 按权重摊到各格，总量严格守恒（不造兵、不丢兵）。

    最大余数法：先取 floor，再把差额逐 1 分给「余数降序、键名字典序」最前者。
    与 combat._distribute（差额归权重最大国）不同：驻军投影要的是无偏向平滑
    分布，且必须完全确定性。第 2 步的驻军投影与第 3 步的逐格结算都以它为前提。
    """
    if total <= 0 or not weights:
        return {k: 0 for k in weights}
    total_w = sum(weights.values())
    if total_w <= 0:
        return {k: 0 for k in weights}
    exact = {k: total * w / total_w for k, w in weights.items()}
    out = {k: int(v) for k, v in exact.items()}
    remainder = total - sum(out.values())
    order = sorted(weights, key=lambda k: (-(exact[k] - out[k]), k))
    for key in order[:remainder]:
        out[key] += 1
    return out


def find_path(
    grid: dict[str, HexCell],
    start_key: str,
    goal_key: str,
    passable: Callable[[HexCell], bool] | None = None,
) -> list[str] | None:
    """地形加权的最短路径（Dijkstra）。

    - 代价为**进入**一格的 ``HexCell.move_cost``（起点不计）。
    - ``passable(cell)`` 为 False 的格不可进入；默认全可入。
    - 返回含起终点的键序列；任一端缺失或不可达返回 None。

    第 3 步「进入敌方六边形触发战斗」的逐格推进以此结算。
    """
    start = grid.get(start_key)
    goal = grid.get(goal_key)
    if start is None or goal is None:
        return None
    if start_key == goal_key:
        return [start_key]
    ok = passable if passable is not None else (lambda cell: True)
    if not ok(goal):
        return None
    dist: dict[str, int] = {start_key: 0}
    prev: dict[str, str] = {}
    heap: list[tuple[int, str]] = [(0, start_key)]
    while heap:
        d, key = heapq.heappop(heap)
        if key == goal_key:
            break
        if d > dist.get(key, 1 << 60):
            continue
        for nb in grid_neighbors(grid, grid[key]):
            if not ok(nb):
                continue
            nd = d + nb.move_cost
            if nd < dist.get(nb.key, 1 << 60):
                dist[nb.key] = nd
                prev[nb.key] = key
                heapq.heappush(heap, (nd, nb.key))
    if goal_key not in dist:
        return None
    path = [goal_key]
    while path[-1] != start_key:
        path.append(prev[path[-1]])
    path.reverse()
    return path


def reachable_cells(
    grid: dict[str, HexCell],
    start_key: str,
    action_points: int,
    passable: Callable[[HexCell], bool] | None = None,
) -> dict[str, int]:
    """行动点预算内可达的格 → 进入代价（Dijkstra 前沿）。

    起点恒在结果中、代价 0。第 3 步用它为 AI 生成「本回合可推进到哪里」的
    合法目标集合，避免让模型输出任意坐标。
    """
    start = grid.get(start_key)
    if start is None or action_points < 0:
        return {}
    ok = passable if passable is not None else (lambda cell: True)
    dist: dict[str, int] = {start_key: 0}
    heap: list[tuple[int, str]] = [(0, start_key)]
    while heap:
        d, key = heapq.heappop(heap)
        if d > dist.get(key, 1 << 60):
            continue
        for nb in grid_neighbors(grid, grid[key]):
            if not ok(nb):
                continue
            nd = d + nb.move_cost
            if nd <= action_points and nd < dist.get(nb.key, 1 << 60):
                dist[nb.key] = nd
                heapq.heappush(heap, (nd, nb.key))
    return dist


def ensure_hex_grid(world) -> dict[str, HexCell]:
    """返回世界已有的格子索引；只有空网格才从 Region 派生一次。

    [D-132] 生产路径里 ``build_hex_grid()`` 只在 ``WorldState.from_scenario``
    调一次。``hex_grid`` 是 WorldState 字段，随快照持久化，格层战争会就地改
    ``garrison`` / ``controller_country_id``。每回合重建会把这些状态抹掉。
    文档 A §4.2 写的「每次从 Region 派生」与代码不符；§11.5 的「按回合缓存」
    在这里落实为：网格已在就直接返回，绝不重算。
    """
    grid = getattr(world, "hex_grid", None)
    if grid:
        return grid
    regions = getattr(world, "regions", None) or {}
    values = regions.values() if hasattr(regions, "values") else regions
    built = build_hex_grid(values)
    try:
        world.hex_grid = built
    except Exception:
        pass
    return built


__all__ = [
    "HEX_DIRECTIONS",
    "TERRAIN_MOVE_COST",
    "HexCell",
    "build_hex_grid",
    "connected_component",
    "distribute_troops",
    "ensure_hex_grid",
    "find_path",
    "grid_neighbors",
    "hex_distance",
    "hex_key",
    "hex_neighbors",
    "iter_border_cells",
    "parse_hex_key",
    "reachable_cells",
]
