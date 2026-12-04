"""文明层领域模型与两侧共用的派生函数。

来源：施工文档 A §四（内部结构）+ 冻结契约 §5.1 / §5.4 / §5.5（跳方接缝形状）。
文明层模型**不散进 ``models.py``**（文档 A §四首句）。

**三问（契约 §八.3）在这里的答案**：
  主人：``cell_state`` / ``works_queue`` / ``trade_routes`` / ``blockades`` 均属**世界**。
  写入相：只有 UPKEEP（增长与完工）与 AFTERMATH（战损与损毁），别处一律只读。
  不可见者：见 ``domain/visibility.py`` 的 ``CIV_VISIBILITY``，未登记即不可见。

本模块不在顶层 import ``engine/``；两个冻结接缝只做延迟转交：
``collect_score_facts`` 转交 ``scoring.py``，``collect_projected_food_need`` 转交
``population.py``，均不在 domain 复制公式。
也不出现 era / tech / policy / legacy 任何标识符（§2.3）。
"""
from __future__ import annotations

import hashlib
from random import Random
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.domain.enums import FacilityKind, RouteStatus, StrategicResource, WorksStatus

if TYPE_CHECKING:  # pragma: no cover
    from app.domain.world import WorldState


class _CivBase(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ================================================================== §4.1 格状态
class CellYields(_CivBase):
    """一格的三项产出。地理底子，不含任何修正项。"""

    food: float = 0.0
    industry: float = 0.0
    gold: float = 0.0


class CellState(_CivBase):
    """一格的长期状态。与 ``HexCell`` **同键并行**，不是它的字段。

    [D-132] ``hex_grid`` 其实会进快照、并在格层战争里就地改驻军与控制权，
    并不是每回合从 Region 重建。仍然另立 ``cell_state``，因为 HexCell 是
    控制/地形索引，人口与产出是文明层真源；混在一起会把 extra=forbid 的
    索引模型撑破，旧快照缺网格时也会把长期状态一起丢光。
    """

    cell_key: str = Field(min_length=1)  # = hex_key(q, r)，与 HexCell 同键
    base_yields: CellYields = Field(default_factory=CellYields)
    resource: StrategicResource | None = None
    facility_slots: int = Field(default=0, ge=0)  # 总位数，由地形与规则包定
    facilities: list[FacilityKind] = Field(default_factory=list)  # 已建成
    population: int = Field(default=0, ge=0)
    # unrest 与既有的 Country.stability **不互相喂数**（两个稳定度互喂会立即变成
    # 正反馈环，而 politics.py 的口径属「一个字都不动」清单）；本步只由饥荒写。
    # 但「不互喂数」不等于「饥荒不许影响 stability」：两者可以有同一个上游输入
    # （粮食满足系数），去重办法见文档 A §七.3。
    unrest: float = Field(default=0.0, ge=0.0, le=1.0)


class HexCellOverlay(_CivBase):
    """YAML 新形式 hex_cells 上的逐格附加属性。解析在 loader，这里只保存语义。"""

    resource: StrategicResource | None = None
    facility_slots: int | None = Field(default=None, ge=0)


# ================================================================== §6.4 计分 DTO（住本模块，不住 scoring.py）
class ScoreBreakdown(_CivBase):
    """单轴四项。第三步四轴留位；本步只实装合计。"""

    territory: float = 0.0
    development: float = 0.0
    economy: float = 0.0
    total: float = 0.0


class ScoreFacts(_CivBase):
    """B 提示词的计分数据源。接线属 B（X-A-2）；A 只交结构 + 聚合函数 + 可见性。"""

    country_id: str = Field(min_length=1)
    territory: float = 0.0
    development: float = 0.0
    economy: float = 0.0
    total: float = 0.0
    rank: int = Field(default=0, ge=0)


class ReignGoalResult(_CivBase):
    """终局目标的中立结算载体（D-215）。

    世界层只保存已经机械求值的结果；计分、API 与纪要都读本 DTO，绝不反向
    import 目标规则或各自重算。``actual``/``target`` 保留原始数值，便于回放审计。
    """

    country_id: str = Field(min_length=1)
    goal_id: str = Field(min_length=1)
    evaluated_turn: int = Field(ge=1)
    fulfilled: bool
    metric: str = Field(min_length=1)
    actual: float
    target: float


# ================================================================== §5.1 建设接缝
class WorksRequest(BaseModel):
    """B 从内政奏报的 ``PROPOSED_WORKS`` 解析出的请求（契约 §5.1，冻结）。

    **不加 ``country_id``**：一次调用只服务一个国家，把国家放进每条请求既冗余
    又可能自相矛盾。国家由调用方给，不从请求里推。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    facility: FacilityKind
    # 未知格 → B 置空串；A 返回 BLOCKED 单并写 UNKNOWN_TARGET（**不丢弃**）。
    cell_key: str = ""
    priority: int = Field(ge=1, le=3)  # B 负责夹回；越界在 B 侧就地报错，不进 A


class WorksOrder(_CivBase):
    """建设队列里的一张单。队列按国家存（``works_queue[country_id]``）。

    ``country_id`` 与 ``priority`` **缺一不可**：没前者无法校验「格不属本国」也无法
    按国家入队；没后者 ``(priority, order_id)`` 排序无从谈起。

    [自行决断 D-123] 契约 §5.1 的字段表写的是 ``progress: float``，而文档 A §4.4
    写的是 ``industry_required`` / ``industry_invested`` / ``started_turn`` 三字段。
    两者不是同一张表：契约给跳方可见面，文档 A 明言「本节只给内部结构」。取
    文档 A 的超集（§5.4 的产能记账需要 required/invested 两个量，单一 progress
    算不出本回合该投多少），并把 ``progress`` 保留为**派生只读属性**，使契约
    声明的读取面仍然成立。两侧都不必返工。
    """

    order_id: str = Field(min_length=1)  # sha256 派生，不用 UUID
    country_id: str = Field(min_length=1)
    facility: FacilityKind
    cell_key: str = ""
    priority: int = Field(ge=1, le=3)  # 排序键，由 WorksRequest 带入
    status: WorksStatus
    industry_required: float = Field(default=0.0, ge=0.0)  # 总产能需求，规则包给
    industry_invested: float = Field(default=0.0, ge=0.0)
    started_turn: int = Field(default=0, ge=0)
    blocked_reason: str = ""  # BLOCKED 时必填，进事件

    @property
    def progress(self) -> float:
        """0..1 完成度。契约 §5.1 声明的读取面，派生而非存储（见 D-123）。"""
        if self.industry_required <= 0.0:
            return 0.0
        return min(1.0, self.industry_invested / self.industry_required)


# 五类拒绝的原因码（契约 §5.1）。全部返回 BLOCKED 单，**一条都不静默丢弃**——
# 丢弃的话内政席永远不知道自己写错了格，会一直照错的写。
BLOCK_NOT_OWNED = "NOT_OWNED"
BLOCK_SLOTS_FULL = "SLOTS_FULL"
BLOCK_GATE_LOCKED = "GATE_LOCKED"
BLOCK_DUPLICATE = "DUPLICATE"
BLOCK_UNKNOWN_TARGET = "UNKNOWN_TARGET"


# ================================================================== §4.5 贸易与封锁
class TradeRoute(_CivBase):
    """一条贸易路线。成立条件需三者全具（G-4 与文档 A §八）：已签通商条约、
    非交战、有陆路通路。一个 ``pair_key`` 只一条路线。
    """

    route_id: str = Field(min_length=1)  # sha256(pair_key | 起格 | 讫格)
    pair_key: str = Field(min_length=1)  # 与契约 §4.2 同一个函数
    path_cell_keys: list[str] = Field(default_factory=list)  # 完整路径
    status: RouteStatus = RouteStatus.OPEN
    base_value: float = Field(default=0.0, ge=0.0)
    # 造成封锁的国家 ID，进纪要。收集路径上**全部**标记，去重后按字典序——
    # 顺序不定死就会出现「同一份存档两次读出的封锁国名单顺序不同」。
    blocked_by: list[str] = Field(default_factory=list)


class BlockadeMark(_CivBase):
    """一次真实 ``BLOCKADE`` 命令留下的单回合意图（D-216）。

    COMBAT T 写入；UPKEEP T+1 只消费 ``turn == T`` 的标记，并重新检查战争、路线
    与邻接驻军。``route_id`` 给旧快照默认空串：旧式驻军推断标记不会被误当作命令。
    """

    route_id: str = ""
    cell_key: str = Field(min_length=1)  # 下令时邻接驻军所威胁的路径格
    by_country_id: str = Field(min_length=1)
    turn: int = Field(ge=1)


class BlockadeTarget(BaseModel):
    """可下达 BLOCKADE 的路线投影（契约 §5.5，供军务提示词与
    ``legal_military_actions`` 渲染）。没有它，跳方请求 ``X-A-4`` 落不了地。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    route_id: str = Field(min_length=1)  # MilitaryAction.BLOCKADE 的 target_id 就取它
    pair_key: str = Field(min_length=1)
    nearest_cell_key: str = ""  # 本国兵力最近的可封锁格
    status: RouteStatus = RouteStatus.OPEN


# ================================================================== §5.4 拨付
GRANT_BASES: tuple[str, ...] = (
    "ADOPTED",
    "PARTIAL",
    "REJECTED",
    "UNSTATED",
    "NO_MEMO",
)


class CivAllocation(BaseModel):
    """本回合裁定的工程/科研拨付（契约 §5.4，冻结）。

    时序：**本回合裁断，下回合消费**。T 回 DECISION 之后落盘，T+1 的 UPKEEP ⑤/⑥
    才花。一回合延迟是设计：君主准的钱要一个回合才到工地。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    turn: int = Field(ge=1)  # 裁定发生的回合
    works_gold: float = Field(default=0.0, ge=0.0)
    research_gold: float = Field(default=0.0, ge=0.0)
    research_share: float = Field(default=0.0, ge=0.0, le=1.0)
    grant_basis: str = "NO_MEMO"

    @field_validator("grant_basis")
    @classmethod
    def _known_basis(cls, v: str) -> str:
        if v not in GRANT_BASES:
            raise ValueError(f"grant_basis must be one of {GRANT_BASES}, got {v!r}")
        return v


# ================================================================== 共用派生函数
def pair_key(a: str, b: str) -> str:
    """国家对偶键（契约 §4.2，冻结）：``min(a, b) + \"|\" + max(a, b)``。

    两侧共用本函数。各写一份必然出现「甲乙」和「乙甲」两本账。
    """
    if not a or not b:
        raise ValueError("pair_key requires two non-empty country ids")
    return f"{min(a, b)}|{max(a, b)}"


def _sha_hex(*parts: str) -> str:
    """确定性派生的唯一入口。**禁用内置 ``hash()``**（§八.5）——它逐进程加盐，
    同种子重放会得到不同结果，而且单进程测试看不出来。
    """
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def derive_order_id(
    country_id: str, turn: int, cell_key: str, facility: FacilityKind, seq: int
) -> str:
    """``sha256(f\"{country_id}|{turn}|{cell_key}|{facility.value}|{seq}\")`` 前 16 位。

    ``seq`` 是该国本回合请求**在入参列表中的下标**（契约 §5.1 冻结）。
    """
    return _sha_hex(country_id, str(turn), cell_key, facility.value, str(seq))[:16]


def derive_route_id(pair: str, start_cell_key: str, end_cell_key: str) -> str:
    """``sha256(pair_key | 起格 | 讫格)`` 前 16 位（文档 A §4.5）。"""
    return _sha_hex(pair, start_cell_key, end_cell_key)[:16]


def civ_rng(
    world: "WorldState", turn: int, phase: str, entity_id: str, purpose: str
) -> Random:
    """具名确定性子流（契约 §八.5）。

    种子 = ``sha256(random_seed | turn | phase | entity_id | purpose)`` 前 8 字节。
    **人口增长、产出结算、建设推进全部做成确定公式，不用随机**；只有饥荒强度、
    迁徙方向这类确实需要抖动的地方才用它。确定公式比确定随机更好调平。

    B 需要抖动的地方同样必须走它，``purpose`` 串自取（§5.5）。
    """
    seed_source = str(getattr(world.simulation, "random_seed", 0))
    digest = hashlib.sha256(
        "|".join([seed_source, str(turn), phase, entity_id, purpose]).encode("utf-8")
    ).digest()
    return Random(int.from_bytes(digest[:8], "big"))


def _ruleset_id(world: "WorldState") -> str:
    """文明层的 feature flag（契约 §4.3）。空串 = 兼容模式，全关。"""
    return getattr(world, "ruleset_id", "") or ""


OVERRIDE_WARNINGS: list[str] = []
OVERRIDE_COUNT: int = 0
_RULESET_CACHE: dict[str, object] = {}


def reset_override_log() -> None:
    global OVERRIDE_COUNT
    OVERRIDE_WARNINGS.clear()
    OVERRIDE_COUNT = 0


def note_override(warns: list[str]) -> None:
    global OVERRIDE_COUNT
    OVERRIDE_WARNINGS.extend(warns)
    OVERRIDE_COUNT += len(warns)


def _try_load_ruleset(ruleset_id: str):
    if not ruleset_id:
        return None
    if ruleset_id in _RULESET_CACHE:
        return _RULESET_CACHE[ruleset_id]
    try:
        from app.domain.ruleset import load_ruleset_by_id

        rs = load_ruleset_by_id(ruleset_id)
    except Exception:
        rs = None
    _RULESET_CACHE[ruleset_id] = rs
    return rs


def _turn_for_stack(world: "WorldState") -> int:
    sim = getattr(world, "simulation", None)
    return int(getattr(sim, "current_turn", 0) or 0)


def _as_count(x: float) -> int:
    return int(round(float(x)))


def _split_int(total: int, keys: list[str]) -> dict[str, int]:
    n = len(keys)
    if n == 0:
        return {}
    if n == 1:
        return {keys[0]: int(total)}
    q, rem = divmod(int(total), n)
    return {k: q + (1 if i < rem else 0) for i, k in enumerate(keys)}


def _split_float(total: float, keys: list[str]) -> dict[str, float]:
    n = len(keys)
    if n == 0:
        return {}
    if n == 1:
        return {keys[0]: float(total)}
    share = float(total) / n
    out: dict[str, float] = {}
    acc = 0.0
    for k in keys[:-1]:
        out[k] = share
        acc += share
    out[keys[-1]] = float(total) - acc
    return out


def split_region_values(
    population: int, food: float, industry: float, cell_keys: list[str]
) -> dict[str, dict[str, float | int]]:
    """把地区三字段摊到格子上。人口整数守恒；产出前 n-1 取商、最后一格吃差值。"""
    keys = sorted(cell_keys)
    return {
        "population": _split_int(int(population), keys),
        "food": _split_float(float(food), keys),
        "industry": _split_float(float(industry), keys),
    }


def _terrain_complete(spec) -> bool:
    return (
        spec is not None
        and spec.food is not None
        and spec.industry is not None
        and spec.gold is not None
        and spec.facility_slots is not None
    )


def _overlay_slots_and_resource(ov) -> tuple[int | None, object]:
    if ov is None:
        return None, None
    if isinstance(ov, dict):
        return ov.get("facility_slots"), ov.get("resource")
    return getattr(ov, "facility_slots", None), getattr(ov, "resource", None)


def occupied_factor(world: "WorldState", cell) -> float:
    """占领折损是 base 的一部分，不进修正栈（文档 A §3.3 / D-133）。"""
    if cell is None:
        return 1.0
    owner = getattr(cell, "owner_country_id", None)
    controller = getattr(cell, "controller_country_id", None)
    if not owner or controller == owner:
        return 1.0
    ec = getattr(world, "economy_constants", None)
    return float(getattr(ec, "occupied_yield", 0.35)) if ec is not None else 0.35


def cell_scope_chain(cell) -> list:
    from app.domain.modifiers import ModifierScope

    if cell is None:
        return [(ModifierScope.WORLD, "")]
    return [
        (ModifierScope.WORLD, ""),
        (ModifierScope.COUNTRY, cell.controller_country_id),
        (ModifierScope.REGION, cell.region_id),
        (ModifierScope.CELL, cell.key),
    ]


def resolve_cell_yields(
    world: "WorldState", state: CellState, cell, mods, ruleset=None,
    *, turn: int | None = None,
) -> CellYields:
    """一格的有效产出：先乘占领系数，再走修正栈。"""
    from app.domain.modifiers import ModifierKind, resolve_for_world

    factor = occupied_factor(world, cell)
    chain = cell_scope_chain(cell)
    resolved_turn = (
        int(getattr(getattr(world, "simulation", None), "current_turn", 0) or 0)
        if turn is None else int(turn)
    )

    def one(base: float, kind: ModifierKind) -> float:
        return resolve_for_world(
            world, resolved_turn, base * factor, kind, chain, mods, ruleset
        ).value

    return CellYields(
        food=one(state.base_yields.food, ModifierKind.FOOD_YIELD),
        industry=one(state.base_yields.industry, ModifierKind.INDUSTRY_YIELD),
        gold=one(state.base_yields.gold, ModifierKind.GOLD_YIELD),
    )


def effective_cell_yields(world: "WorldState", turn: int) -> dict[str, CellYields]:
    """全图有效产出。修正栈走 turn_modifiers，一回合一份。"""
    from app.domain.hexgrid import ensure_hex_grid
    from app.domain.modifiers import turn_modifiers

    ensure_hex_grid(world)
    mods = turn_modifiers(world, turn)
    ruleset = _try_load_ruleset(_ruleset_id(world))
    out: dict[str, CellYields] = {}
    grid = getattr(world, "hex_grid", None) or {}
    for key, state in (getattr(world, "cell_state", None) or {}).items():
        out[key] = resolve_cell_yields(
            world, state, grid.get(key), mods, ruleset, turn=turn
        )
    return out


def refresh_region_aggregates(
    world: "WorldState", yields_by_cell: dict[str, CellYields] | None = None
) -> None:
    """用格子回填 Region 三字段。ruleset 关闭时不写。"""
    if not _ruleset_id(world):
        return
    from app.domain.hexgrid import ensure_hex_grid

    ensure_hex_grid(world)
    pop: dict[str, int] = {}
    food: dict[str, float] = {}
    industry: dict[str, float] = {}
    grid = getattr(world, "hex_grid", None) or {}
    for key, state in (getattr(world, "cell_state", None) or {}).items():
        cell = grid.get(key)
        if cell is None:
            continue
        y = yields_by_cell.get(key) if yields_by_cell is not None else state.base_yields
        if y is None:
            y = state.base_yields
        rid = cell.region_id
        pop[rid] = pop.get(rid, 0) + int(state.population)
        food[rid] = food.get(rid, 0.0) + float(y.food)
        industry[rid] = industry.get(rid, 0.0) + float(y.industry)
    for rid, region in (getattr(world, "regions", None) or {}).items():
        if rid not in pop and rid not in food:
            continue
        region.population = int(pop.get(rid, 0))
        region.food_output = _as_count(food.get(rid, 0.0))
        region.industrial_output = _as_count(industry.get(rid, 0.0))


def seed_cell_state(
    world: "WorldState",
    overlays: dict | None = None,
    *,
    force: bool = False,
) -> list[str]:
    """cell_state 为空时按地区均分铺格。已有格子则跳过，避免洗掉中局进度。"""
    warnings: list[str] = []
    if not _ruleset_id(world):
        return warnings
    if getattr(world, "cell_state", None) and not force:
        return warnings
    from app.domain.hexgrid import ensure_hex_grid, hex_key

    ensure_hex_grid(world)
    overlays = overlays or {}
    by_region: dict[str, list] = {}
    for cell in (getattr(world, "hex_grid", None) or {}).values():
        by_region.setdefault(cell.region_id, []).append(cell)
    ruleset = _try_load_ruleset(_ruleset_id(world))
    new_states: dict[str, CellState] = {}
    used_terrain = False
    for region in (getattr(world, "regions", None) or {}).values():
        cells = by_region.get(region.id, [])
        if cells:
            keys = sorted(c.key for c in cells)
        else:
            raw = getattr(region, "hex_cells", None) or []
            keys = sorted(
                hex_key(int(c[0]), int(c[1])) for c in raw if len(c) >= 2
            )
        if not keys:
            continue
        split = split_region_values(
            region.population, region.food_output, region.industrial_output, keys
        )
        gold_map = {k: 0.0 for k in keys}
        slots = 0
        spec = None
        if ruleset is not None:
            spec = (getattr(ruleset, "terrain_profile", None) or {}).get(
                region.terrain
            )
        if _terrain_complete(spec):
            used_terrain = True
            split["food"] = {k: float(spec.food) for k in keys}
            split["industry"] = {k: float(spec.industry) for k in keys}
            gold_map = {k: float(spec.gold) for k in keys}
            slots = int(spec.facility_slots)
        for key in keys:
            ov_slots, ov_res = _overlay_slots_and_resource(overlays.get(key))
            new_states[key] = CellState(
                cell_key=key,
                base_yields=CellYields(
                    food=float(split["food"][key]),
                    industry=float(split["industry"][key]),
                    gold=float(gold_map[key]),
                ),
                resource=ov_res,
                facility_slots=int(ov_slots) if ov_slots is not None else slots,
                population=int(split["population"][key]),
            )
    world.cell_state = new_states
    world.world_schema_version = 1
    refresh_region_aggregates(world)
    if used_terrain:
        warnings.append(
            f"ruleset {_ruleset_id(world)!r} overrode region economic values "
            f"from terrain_profile ({len(new_states)} cells)"
        )
    return warnings


def collect_score_facts(
    world: "WorldState", turn: int | None = None
) -> list[ScoreFacts]:
    """B 读计分的唯一入口。scoring.py 在 B 的禁止 import 清单里，所以从本模块转。"""
    from app.engine.scoring import score_facts

    return score_facts(world, turn)


def collect_projected_food_need(
    world: "WorldState",
    country_id: str,
) -> float | None:
    """X-A-3 的 A 侧正式接口；只转交人口层真源，不在 domain 复制公式。"""
    from app.engine.population import projected_food_need

    return projected_food_need(world, country_id)


def _controlled_cell_states(world: "WorldState", country_id: str) -> list[CellState]:
    """本国控制格对应的 ``cell_state``，按 ``cell_key`` 字典序。

    控制权真源是 ``HexCell.controller_country_id``（不是 owner）——被占格的产出
    归实际控制者，这与 ``economy_constants.occupied_yield`` 的现有口径一致。
    """
    states: dict[str, CellState] = getattr(world, "cell_state", None) or {}
    out: list[CellState] = []
    for cell in world.controlled_hexes(country_id):
        state = states.get(cell.key)
        if state is not None:
            out.append(state)
    out.sort(key=lambda s: s.cell_key)
    return out


def country_industrial_capacity(world: "WorldState", country_id: str) -> float:
    """本国本回合可支配的工业产能（契约 §5.5）。

    按本国控制格的有效产出**现算**，不写回 world、不跳回合结转。
    产能是**流量不是库存**，因此不入 ``ResourceEnvelope``（G-2）。
    ``ruleset_id == ""`` 时返回 ``0.0``，两个消费方都不结算。
    """
    if not _ruleset_id(world):
        return 0.0
    eff = effective_cell_yields(world, _turn_for_stack(world))
    total = 0.0
    for state in _controlled_cell_states(world, country_id):
        y = eff.get(state.cell_key)
        total += y.industry if y is not None else state.base_yields.industry
    return float(total)


def country_yield_summary(world: "WorldState", country_id: str) -> dict[str, float]:
    """B 读格层数据的**唯一**入口（契约 §5.5）。

    B 不得直接读 ``cell_state`` 的原始字段，也不得直接调
    ``country_industrial_capacity()``——它已**并入**本函数的返回。
    调用方仍需先过 §4.5 的可见性登记表。
    """
    if not _ruleset_id(world):
        return {
            "food": 0.0,
            "industry": 0.0,
            "gold": 0.0,
            "population": 0.0,
            "cell_count": 0.0,
            "industrial_capacity": 0.0,
        }
    states = _controlled_cell_states(world, country_id)
    eff = effective_cell_yields(world, _turn_for_stack(world))
    food = industry = gold = 0.0
    pop = 0
    for state in states:
        y = eff.get(state.cell_key) or state.base_yields
        food += y.food
        industry += y.industry
        gold += y.gold
        pop += state.population
    return {
        "food": float(food),
        "industry": float(industry),
        "gold": float(gold),
        "population": float(pop),
        "cell_count": float(len(states)),
        "industrial_capacity": country_industrial_capacity(world, country_id),
    }


def adjacent_blockade_cell(
    world: "WorldState", country_id: str, path_cell_keys: list[str]
) -> str:
    """返回一枚确有本国驻军相邻的路径格；没有则返回空串（D-216）。

    路径格按键排序，相邻格也由 ``grid_neighbors`` 的确定结果读取。这里不接受
    “最近但尚未到位”的驻军：能被列为合法目标，就必须已经具备执行封锁的兵力条件。
    """
    from app.domain.hexgrid import grid_neighbors

    grid = getattr(world, "hex_grid", None) or {}
    for key in sorted(path_cell_keys):
        cell = grid.get(key)
        if cell is None:
            continue
        if any(
            neighbor.controller_country_id == country_id and neighbor.garrison > 0
            for neighbor in grid_neighbors(grid, cell)
        ):
            return key
    return ""


def country_blockade_targets(
    world: "WorldState", country_id: str, limit: int
) -> tuple[list[BlockadeTarget], int]:
    """只列出满足“交战 + 邻接驻军”的真实可执行封锁目标（D-216）。

    自家路线不入列；与路线两端均未交战不入列；本国没有邻接路径的正驻军也不入列。
    按 ``route_id`` 字典序截断，第二个返回值是被截断条数。兼容模式恒为空。
    """
    if not _ruleset_id(world) or limit <= 0:
        return ([], 0)
    enemies = set(world.active_war_enemies(country_id))
    candidates: list[BlockadeTarget] = []
    for route in getattr(world, "trade_routes", None) or []:
        members = set(route.pair_key.split("|"))
        if country_id in members or not (members & enemies):
            continue
        path_cell = adjacent_blockade_cell(world, country_id, route.path_cell_keys)
        if not path_cell:
            continue
        candidates.append(
            BlockadeTarget(
                route_id=route.route_id,
                pair_key=route.pair_key,
                nearest_cell_key=path_cell,
                status=route.status,
            )
        )
    candidates.sort(key=lambda target: target.route_id)
    truncated = max(0, len(candidates) - limit)
    return (candidates[:limit], truncated)


def plan_works(
    world: "WorldState",
    country_id: str,
    requests: list[WorksRequest],
    allocation: CivAllocation,
) -> list[WorksOrder]:
    """把内政的建设请求排成队列（契约 §5.1）。**签名在 A1 冻结，A4 落地**。

    A4 要实现的五类拒绝（全部返回 BLOCKED 单，**绝不抛异常、绝不静默丢弃**）：
    格不属本国 · 设施位满 · 解锁门拒绝（``GATE_LOCKED``）· 重复下单 ·
    目标格未知（``UNKNOWN_TARGET``）。排序键为 ``(priority, order_id)`` 升序。

    A 不解析文本，B 不做排队决策。
    """
    from app.domain.modifiers import is_facility_unlocked

    ruleset = _try_load_ruleset(_ruleset_id(world))
    if ruleset is None:
        return []
    # 拨付在 DECISION 时落地，而 WorldState.current_turn 到 SNAPSHOT 才前进；
    # order_id 与 started_turn 必须取这份拨付自身的裁定回合，不能慢一回合。
    turn = int(allocation.turn)
    states: dict[str, CellState] = getattr(world, "cell_state", None) or {}
    grid = getattr(world, "hex_grid", None) or {}
    queues: dict[str, list[WorksOrder]] = getattr(world, "works_queue", None)
    if queues is None:
        queues = {}
    existing = queues.setdefault(country_id, [])

    # 在建单也占设施位：不然同一格可以被反复下单，直到完工那一刻才发现超位。
    live = {WorksStatus.QUEUED, WorksStatus.IN_PROGRESS}
    pending: set[tuple[str, FacilityKind]] = {
        (o.cell_key, o.facility) for o in existing if o.status in live
    }
    pending_slots: dict[str, int] = {}
    for order in existing:
        if order.status in live:
            pending_slots[order.cell_key] = pending_slots.get(order.cell_key, 0) + 1
    seen_ids = {o.order_id for o in existing}

    out: list[WorksOrder] = []
    for seq, req in enumerate(requests):
        order_id = derive_order_id(country_id, turn, req.cell_key, req.facility, seq)
        state = states.get(req.cell_key) if req.cell_key else None
        cell = grid.get(req.cell_key) if req.cell_key else None
        # [D-145] 拒绝判定顺序写死，从最具体到最一般：格不存在就谈不上归属，
        # 不属本国就谈不上解锁，同格重复比位满更精确。顺序一乱，同一条错请求
        # 会随世界状态变化收到不同的 blocked_reason，内政席无法据此纠正。
        if state is None or cell is None:
            reason = BLOCK_UNKNOWN_TARGET
        elif cell.controller_country_id != country_id:
            reason = BLOCK_NOT_OWNED
        elif not is_facility_unlocked(world, country_id, req.facility):
            # 拿到 False 只记 GATE_LOCKED，**不问也不记原因**——那是 B 的事。
            reason = BLOCK_GATE_LOCKED
        elif req.facility in state.facilities or (req.cell_key, req.facility) in pending:
            reason = BLOCK_DUPLICATE
        elif len(state.facilities) + pending_slots.get(req.cell_key, 0) >= state.facility_slots:
            reason = BLOCK_SLOTS_FULL
        else:
            reason = ""

        if reason:
            # 五类拒绝**全部**返回 BLOCKED 单，一条都不静默丢弃：丢掉的话内政席
            # 永远不知道自己写错了格，会一直照错的写。BLOCKED 单不入队。
            out.append(
                WorksOrder(
                    order_id=order_id,
                    country_id=country_id,
                    facility=req.facility,
                    cell_key=req.cell_key,
                    priority=req.priority,
                    status=WorksStatus.BLOCKED,
                    started_turn=turn,
                    blocked_reason=reason,
                )
            )
            continue

        spec = ruleset.facilities.get(req.facility)
        # [D-146] 代价未标定 → 本层空转，**不入队**。若照旧入队，``industry_required``
        # 会是 0.0，而「已投入 >= 总需求」立刻成立——一下单就完工，凭空冒出一座设施。
        if spec is None or spec.industry_cost is None or spec.build_years is None:
            continue
        # [D-147] 拨付为 0（含君主 REJECTED）→ 不接受新单，且**不**产 BLOCKED 单。
        # §8.2 明文：BLOCKED 只用于五类拒绝，不用于「今年没钱」——混用会让内政席
        # 去改格子而不是去要钱。请求本身合法，下回合有钱再提即可。
        if allocation.works_gold <= 0.0:
            continue

        order = WorksOrder(
            order_id=order_id,
            country_id=country_id,
            facility=req.facility,
            cell_key=req.cell_key,
            priority=req.priority,
            status=WorksStatus.QUEUED,
            industry_required=float(spec.industry_cost),
            started_turn=turn,
        )
        out.append(order)
        # order_id 由 (国, 回合, 格, 设施, 下标) 派生，所以同回合重复调用是幂等的。
        if order_id not in seen_ids:
            existing.append(order)
            seen_ids.add(order_id)
            pending.add((req.cell_key, req.facility))
            pending_slots[req.cell_key] = pending_slots.get(req.cell_key, 0) + 1

    existing.sort(key=lambda o: (o.priority, o.order_id))
    out.sort(key=lambda o: (o.priority, o.order_id))
    return out


__all__ = [
    "BLOCK_DUPLICATE",
    "BLOCK_GATE_LOCKED",
    "BLOCK_NOT_OWNED",
    "BLOCK_SLOTS_FULL",
    "BLOCK_UNKNOWN_TARGET",
    "GRANT_BASES",
    "OVERRIDE_COUNT",
    "OVERRIDE_WARNINGS",
    "BlockadeMark",
    "BlockadeTarget",
    "ReignGoalResult",
    "CellState",
    "CellYields",
    "CivAllocation",
    "HexCellOverlay",
    "ScoreBreakdown",
    "ScoreFacts",
    "TradeRoute",
    "WorksOrder",
    "WorksRequest",
    "adjacent_blockade_cell",
    "civ_rng",
    "collect_projected_food_need",
    "collect_score_facts",
    "country_blockade_targets",
    "country_industrial_capacity",
    "country_yield_summary",
    "derive_order_id",
    "derive_route_id",
    "effective_cell_yields",
    "note_override",
    "occupied_factor",
    "pair_key",
    "plan_works",
    "refresh_region_aggregates",
    "reset_override_log",
    "resolve_cell_yields",
    "seed_cell_state",
    "split_region_values",
]
