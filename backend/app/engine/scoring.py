"""§26 终局计分（Terminal Scoring）。

引入动机（见 v1.5 机制诊断）：14 回合 56 次决策中 DECLARE_WAR 被选择 0 次。
根因之一是「没有任何终局目标奖励征服」——全库没有胜利/计分函数，
对一个只求存活的 agent，永不进攻是理性最优解。本模块提供可兑现的收益侧。

计分由两部分构成（用户指定），均用**绝对值**，不做份额归一化：
  1. 领土大小——按**六边形格子数**统计（不是地区数）。这也让六边形第一次
     具备了机制意义，而不只是渲染与边境识别。
  2. 经济实力——国库与粮食的综合值。

    score = POINTS_PER_HEX × 格数 + (国库 + FOOD_GOLD_VALUE × 粮食) / GOLD_PER_POINT

用绝对值而非份额的好处：分数只取决于自己的状态。份额制下“别国变穷”
也能让自己加分，会鼓励破坏多于建设；绝对值制下只有真实占地与真实积累算数。
代价是不同规模的地图分数不再直接可比，但同一局内排名仍然完全有效。
"""
from __future__ import annotations

from dataclasses import dataclass, field

# 一格领土值多少分。
POINTS_PER_HEX = 10.0

# 多少国库金折算 1 分。默认场景下均国约 21 格、经济综合值约 3350，
# 取 25 时领土 210 分 : 经济 134 分 ≈ 6:4，与旧版权重意图一致：
# 这是战争游戏，土地必须压过存款，否则「囤钱不打仗」又会重新变成最优解。
# 换算关系：夺下 1 格 = 10 分 = 250 国库金 = 125 粮食。
GOLD_PER_POINT = 25.0

# v1.20 第二步：经济分递减收益指数。线性折算下，默认场景每回合净增
# 约 +412 国库 / +527 粮食 ≈ +58 分，而夺下 1 格才 10 分——不打仗永远
# 是最优解。取 0.75 后，经济仍然重要但边际递减：经济综合值翻一倍只带来
# 约 1.68 倍经济分，靠囤积拉开差距变得越来越贵，占地的相对价值随之上升。
ECONOMY_DIMINISHING_EXPONENT = 0.75

# 1 单位粮食折算多少国库金。默认场景 treasury≈1300~3000、food≈500~900，
# 取 2.0 时粮食折算后约 1000~1800，与国库同一量级，不会被国库淹没。
FOOD_GOLD_VALUE = 2.0

# 旧场景的地区可能没有 hex_cells。默认生成器每个地区 7 格（§25.4 目标值），
# 用它兜底，保证老存档也能算分而不是全 0。
FALLBACK_CELLS_PER_REGION = 7


@dataclass
class CountryScore:
    country_id: str
    territory_hexes: int = 0
    regions_controlled: int = 0
    treasury: int = 0
    food_stock: int = 0
    economy_value: float = 0.0
    territory_points: float = 0.0
    development_points: float = 0.0
    economy_points: float = 0.0
    score: float = 0.0
    rank: int = 0
    alive: bool = True
    reign_goal_id: str = ""
    reign_goal_fulfilled: bool | None = None

    def to_dict(self) -> dict:
        return {
            "country_id": self.country_id,
            "territory_hexes": self.territory_hexes,
            "regions_controlled": self.regions_controlled,
            "treasury": self.treasury,
            "food_stock": self.food_stock,
            "economy_value": round(self.economy_value, 2),
            "territory_points": round(self.territory_points, 2),
            "development_points": round(self.development_points, 2),
            "economy_points": round(self.economy_points, 2),
            "score": round(self.score, 2),
            "rank": self.rank,
            "alive": self.alive,
            "reign_goal_id": self.reign_goal_id,
            "reign_goal_fulfilled": self.reign_goal_fulfilled,
        }


@dataclass
class Scoreboard:
    turn: int = 0
    total_hexes: int = 0
    total_economy: float = 0.0
    entries: list[CountryScore] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "turn": self.turn,
            "formula": {
                "points_per_hex": POINTS_PER_HEX,
                "gold_per_point": GOLD_PER_POINT,
                "food_gold_value": FOOD_GOLD_VALUE,
            },
            "total_hexes": self.total_hexes,
            "total_economy": round(self.total_economy, 2),
            "entries": [e.to_dict() for e in self.entries],
            "leader": self.entries[0].country_id if self.entries else None,
        }


def region_hex_size(region) -> int:
    """一个地区值多少格。优先用真实 hex_cells，旧场景回退到默认格数。"""
    cells = getattr(region, "hex_cells", None)
    if cells:
        return len(cells)
    return FALLBACK_CELLS_PER_REGION


def score_of(territory_hexes: int, treasury: float, food_stock: float) -> float:
    """单点真相：任何地方要算分都走这里，避免面板与榜单各算一套。"""
    economy_value = treasury + FOOD_GOLD_VALUE * food_stock
    # v1.20 第二步：经济项改为递减收益，必须与 compute_scores 一致，
    # 否则面板与榜单会各算一套。
    economy_points = (
        max(0.0, economy_value / GOLD_PER_POINT) ** ECONOMY_DIMINISHING_EXPONENT
    )
    return POINTS_PER_HEX * territory_hexes + economy_points


def compute_scores(world, turn: int | None = None) -> Scoreboard:
    """按**实际控制**（controller_country_id）计分，而非名义所有权。

    这一点是激励设计的关键：占领必须立刻转化为分数，否则打下来也没有收益，
    战争依旧不划算。反过来，被占领就是实打实的失分，防守也才有意义。
    """
    if turn is None:
        turn = getattr(getattr(world, "simulation", None), "current_turn", 0) or 0

    scores: dict[str, CountryScore] = {
        cid: CountryScore(
            country_id=cid,
            treasury=int(getattr(c, "treasury", 0) or 0),
            food_stock=int(getattr(c, "food_stock", 0) or 0),
        )
        for cid, c in world.countries.items()
    }

    # §27 第 6 步起，启用 hex_warfare 后一个 Region 的格子可能分属两国（占领进度
    # 未走完）。若仍按“整个 Region 归一人”的旧口径计分会失真，因此这里改为直接
    # 按 HexCell.controller_country_id 逐格统计（与 §27.1 验证过的“控制格数 ==
    # territory_hexes”口径同源）；未启用时继续走旧的按 Region 静态格数累加，
    # 保证零行为变化。regions_controlled 不受影响，仍按
    # Region.controller_country_id 统计（该字段已由 §27.6 的
    # sync_region_control_from_hexes 按格层多数同步）。
    hex_grid = getattr(world, "hex_grid", None) or {}
    use_hex_territory = bool(getattr(world, "hex_warfare", False)) and bool(hex_grid)

    if use_hex_territory:
        hex_counts: dict[str, int] = {}
        for cell in hex_grid.values():
            cid = cell.controller_country_id
            if cid is None:
                continue
            hex_counts[cid] = hex_counts.get(cid, 0) + 1
        for cid, count in hex_counts.items():
            entry = scores.get(cid)
            if entry is None:
                continue  # 无主/已消亡国家控制的格子不计入任何人
            entry.territory_hexes += count
        for region in world.regions.values():
            holder = region.controller_country_id or region.owner_country_id
            entry = scores.get(holder)
            if entry is not None:
                entry.regions_controlled += 1
    else:
        for region in world.regions.values():
            holder = region.controller_country_id or region.owner_country_id
            entry = scores.get(holder)
            if entry is None:
                continue  # 无主/已消亡国家控制的地区不计入任何人
            entry.territory_hexes += region_hex_size(region)
            entry.regions_controlled += 1

    ruleset_on = bool(getattr(world, "ruleset_id", "") or "")
    yields_by_cell = {}
    if ruleset_on and getattr(world, "cell_state", None):
        from app.domain.civ import effective_cell_yields

        yields_by_cell = effective_cell_yields(world, turn)

    yield_food: dict[str, float] = {}
    yield_ind: dict[str, float] = {}
    yield_gold: dict[str, float] = {}
    fac_count: dict[str, int] = {}
    if yields_by_cell:
        hex_grid = getattr(world, "hex_grid", None) or {}
        states = getattr(world, "cell_state", None) or {}
        for key, y in yields_by_cell.items():
            cell = hex_grid.get(key)
            cid = getattr(cell, "controller_country_id", None) if cell is not None else None
            if cid is None or cid not in scores:
                continue
            yield_food[cid] = yield_food.get(cid, 0.0) + y.food
            yield_ind[cid] = yield_ind.get(cid, 0.0) + y.industry
            yield_gold[cid] = yield_gold.get(cid, 0.0) + y.gold
            st = states.get(key)
            if st is not None:
                fac_count[cid] = fac_count.get(cid, 0) + len(st.facilities)

    for entry in scores.values():
        entry.economy_value = entry.treasury + FOOD_GOLD_VALUE * entry.food_stock
        entry.economy_points = (
            max(0.0, entry.economy_value / GOLD_PER_POINT)
            ** ECONOMY_DIMINISHING_EXPONENT
        )
        if yields_by_cell:
            output_value = (
                yield_food.get(entry.country_id, 0.0) * FOOD_GOLD_VALUE
                + yield_ind.get(entry.country_id, 0.0)
                + yield_gold.get(entry.country_id, 0.0)
            )
            entry.territory_points = output_value / GOLD_PER_POINT
            entry.development_points = POINTS_PER_HEX * fac_count.get(
                entry.country_id, 0
            )
        else:
            entry.territory_points = POINTS_PER_HEX * entry.territory_hexes
            entry.development_points = 0.0
        entry.score = (
            entry.territory_points + entry.development_points + entry.economy_points
        )
        # 一格不剩即视为已出局；仍然列在榜上（手上的錢还能算分）。
        entry.alive = entry.territory_hexes > 0

    # D-215：只读中立结果，不 import 目标规则，也不改 score 算术。
    for country_id, result in sorted(
        (getattr(world, "reign_goal_results", None) or {}).items()
    ):
        entry = scores.get(country_id)
        if entry is not None:
            entry.reign_goal_id = result.goal_id
            entry.reign_goal_fulfilled = bool(result.fulfilled)

    total_hexes = sum(e.territory_hexes for e in scores.values())
    total_econ = sum(e.economy_value for e in scores.values())

    # 分数降序；同分用 ID 升序，保证结果稳定可复现。
    ordered = sorted(scores.values(), key=lambda e: (-e.score, e.country_id))
    for i, entry in enumerate(ordered, start=1):
        entry.rank = i

    return Scoreboard(
        turn=turn,
        total_hexes=total_hexes,
        total_economy=total_econ,
        entries=ordered,
    )


def score_facts(world, turn: int | None = None):
    """把榜单映射成 ScoreFacts。B 应从 domain.civ.collect_score_facts 取。"""
    from app.domain.civ import ScoreFacts

    board = compute_scores(world, turn)
    return [
        ScoreFacts(
            country_id=e.country_id,
            territory=e.territory_points,
            development=e.development_points,
            economy=e.economy_points,
            total=e.score,
            rank=e.rank,
        )
        for e in board.entries
    ]


__all__ = [
    "CountryScore",
    "Scoreboard",
    "compute_scores",
    "region_hex_size",
    "score_facts",
    "score_of",
    "POINTS_PER_HEX",
    "GOLD_PER_POINT",
    "FOOD_GOLD_VALUE",
]
