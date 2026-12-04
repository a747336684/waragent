"""人口层：UPKEEP ② 与 AFTERMATH ①（文档 A §七）。**A 独占**。

**铁律：本文件一行都不得出现那个粮存量字段名**（文档 A §7.3）。存量已经在
满足系数里被消耗过一次，人口层再扣一次就是双花，而人口总量守恒测试**抳不到它**
（它守的是人，不是粮）。粮的唯一写入点仍在 ``economy.py`` 步 4，可用粮一律问
``economy.food_supply_of()``。``test_civ_population.py`` 里有一条反向扫描盯着这一条。

相内顺序（§7.3，全图一次结算，**不得按国家分批**）：
  全图增长 → 需求与满足系数 → 全图饥荒损失 → 全图迁徙 → 一次 refresh。
人口能跳国境流动；按国家循环会让先算的国家看到未迁徙的世界、后算的看到已迁徙的，
同一份存档里两个国家吃到两套事实，而总量守恒测试照样是绿的。
"""
from __future__ import annotations

import math
from typing import TYPE_CHECKING

from app.domain.enums import EventDomain, TurnPhase
from app.domain.events import DomainEvent, EventVisibility

if TYPE_CHECKING:  # pragma: no cover
    from app.domain.ruleset import PopulationSpec, Ruleset
    from app.domain.world import WorldState

GROWTH_EVENT_TYPE = "population.growth"
FAMINE_LOSS_EVENT_TYPE = "population.famine_loss"
MIGRATION_EVENT_TYPE = "population.migration"
WAR_LOSS_EVENT_TYPE = "population.war_loss"


# ------------------------------------------------------------------ 满足系数寄存
# 人口层在 UPKEEP ② 算出的缺口比例，稍后由 ``economy.py`` 步 4 消费（§7.3：
# 系数一处算出，人口损失 / unrest / stability 三项同源）。
#
# [自行决断 D-139] 为何这张表也必须按**世界对象**分键，而不只是 ``(sim, turn, 国)``：
# 阶段 B 的决策副本也会跑 ``economy.apply_upkeep``，而副本上**不跑**人口钩子
# （civ 钩子不镜像，D-129）。只按 sim 分键的话，副本会读到权威世界的系数，
# 而它自己的人口与粮存并不对应那个系数——这就是 D-137 那个坑的同构版本。
# 分键后副本查不到自己的条目，回退到 v1 自行重算，正是正确行为。
_SATISFACTION: dict[str, list[tuple[int, "WorldState", dict[str, float]]]] = {}
_SATISFACTION_MAX_WORLDS = 4


def _sim_id(world: "WorldState") -> str:
    return getattr(getattr(world, "simulation", None), "id", "")


def _store_shortfalls(world: "WorldState", turn: int, table: dict[str, float]) -> None:
    sim_id = _sim_id(world)
    entries = [e for e in _SATISFACTION.get(sim_id, []) if e[0] == turn and e[1] is not world]
    entries.append((turn, world, dict(table)))
    _SATISFACTION[sim_id] = entries[-_SATISFACTION_MAX_WORLDS:]


def stored_shortfall(world: "WorldState", turn: int, country_id: str) -> float | None:
    """取本回合、本世界、该国的缺口比例。查不到返回 ``None``（调用方自行重算）。"""
    for entry_turn, entry_world, table in _SATISFACTION.get(_sim_id(world), []):
        if entry_turn == turn and entry_world is world:
            return table.get(country_id)
    return None


def reset_population_state() -> None:
    """清空满足系数寄存。仅供测试夹具与 ``reset_registries()`` 调用。"""
    _SATISFACTION.clear()


# ------------------------------------------------------------------ 旋钮与就绪判定
def _ruleset_and_spec(world: "WorldState"):
    """取规则包与人口旋钮。``ruleset_id == ""`` 或加载不出来 → ``(None, None)``。"""
    from app.domain.civ import _ruleset_id, _try_load_ruleset

    if not _ruleset_id(world):
        return None, None
    ruleset = _try_load_ruleset(_ruleset_id(world))
    if ruleset is None:
        return None, None
    return ruleset, getattr(ruleset, "population", None)


def _growth_ready(spec: "PopulationSpec | None") -> bool:
    """增长需要的两个值齐备了吗。任一为空 → 本层 no-op，不报错也不猜数。"""
    return spec is not None and spec.base_growth_per_year is not None


def _famine_ready(spec: "PopulationSpec | None") -> bool:
    """饥荒只需要损失上限一个值。

    [自行决断 D-141] 注意这里**不**要求 ``food_per_capita_per_year``：饥荒强度的
    分母是 ``food_need_of()``（economy 的现有公式，文档 A §7.2「一个字不改」），
    用的是 ``ec.food_per_pop``。规则包里的人年口粮是**预计值**，服务于
    ``FINANCE_FOOD`` 与内政席的粮口判断（见 ``projected_food_need()``），不参与结算。
    把两者混用会当场打破 ``ruleset_id == ""`` 的字节级回归。
    """
    return spec is not None and spec.famine_loss_max_per_year is not None


def projected_food_need(world: "WorldState", country_id: str) -> float | None:
    """民食需求预计值 = 总人口 × per_turn(food_per_capita_per_year)（§7.2）。

    这是三条旧欠账的 A 侧真源（民食需求公式、``FINANCE_FOOD`` 预计值、内政席的
    粮口缺口判断）。**接线属 B**（跳方请求 ``X-A-3``）；A 只交函数。
    旋钮未标定时返回 ``None``，而不是 0——恒 0 正是这条欠账当年的症状。
    """
    ruleset, spec = _ruleset_and_spec(world)
    if ruleset is None or spec is None or spec.food_per_capita_per_year is None:
        return None
    from app.domain.hexgrid import ensure_hex_grid

    ensure_hex_grid(world)
    states = getattr(world, "cell_state", None) or {}
    grid = world.hex_grid
    total = sum(
        state.population
        for key, state in states.items()
        if (cell := grid.get(key)) is not None
        and cell.controller_country_id == country_id
    )
    return float(total) * ruleset.per_turn(float(spec.food_per_capita_per_year))


def _ev(
    world: "WorldState",
    turn: int,
    seq: int,
    country_ids: list[str],
    event_type: str,
    description: str,
    impact: dict,
    phase: TurnPhase = TurnPhase.UPKEEP,
) -> DomainEvent:
    return DomainEvent(
        simulation_id=world.simulation.id,
        turn=turn,
        sequence=seq,
        phase=phase,
        domain=EventDomain.DOMESTIC,
        type=event_type,
        actor_country_ids=list(country_ids),
        description=description[:2000],
        numeric_impact=impact,
        visibility=(
            EventVisibility.restricted(list(country_ids))
            if country_ids
            else EventVisibility.god()
        ),
    )


# ------------------------------------------------------------------ 承载上限
def cell_capacity(
    world: "WorldState",
    cell,
    mods,
    ruleset: "Ruleset | None",
    spec: "PopulationSpec | None",
    *,
    turn: int | None = None,
) -> float | None:
    """一格的人口承载上限：地形底子 × ``POPULATION_CAP`` 修正栈。

    地形未声明或值为空 → ``None``（那类格不受拥挤率限制）。
    ``POPULATION_CAP`` 只管上限，``POPULATION_GROWTH`` 只管增长率，**两者不许混用**（§7.1）。
    """
    if spec is None or cell is None:
        return None
    base = (spec.cap_per_terrain or {}).get(cell.terrain)
    if base is None:
        return None
    from app.domain.civ import cell_scope_chain
    from app.domain.modifiers import ModifierKind, resolve_for_world

    resolved_turn = (
        int(getattr(world.simulation, "current_turn", 0) or 0)
        if turn is None else int(turn)
    )
    return resolve_for_world(
        world, resolved_turn, float(base), ModifierKind.POPULATION_CAP,
        cell_scope_chain(cell), mods, ruleset,
    ).value


def _growth_rate(
    world: "WorldState",
    cell,
    state,
    satisfaction: float,
    mods,
    ruleset: "Ruleset | None",
    spec: "PopulationSpec",
    *,
    turn: int,
) -> float:
    """年增长率（§7.1 的确定公式，不用随机）。"""
    from app.domain.civ import cell_scope_chain
    from app.domain.modifiers import ModifierKind, resolve_for_world

    rate = resolve_for_world(
        world,
        turn,
        float(spec.base_growth_per_year),
        ModifierKind.POPULATION_GROWTH,
        cell_scope_chain(cell),
        mods,
        ruleset,
    ).value
    cap = cell_capacity(world, cell, mods, ruleset, spec, turn=turn)
    if cap is not None and cap > 0:
        crowding = min(1.0, state.population / cap)
    else:
        crowding = 0.0
    penalty = spec.unrest_growth_penalty
    unrest_term = 1.0 - state.unrest * float(penalty) if penalty is not None else 1.0
    return rate * (1.0 - crowding) * satisfaction * max(0.0, unrest_term)


# ------------------------------------------------------------------ 满足系数
def country_shortfalls(world: "WorldState", spec: "PopulationSpec") -> dict[str, float]:
    """逐国缺口比例。**走 ``economy.food_need_of()`` 同一个表达式**（§7.2）。

    可用粮**含存量**（契约 §5.6）：只看当期流量会让一个粮仓满仓的国家在收成略低
    的一年被判饥荒。但本文件连「读」粮仓都不直接做（§7.3 的反向扫描），
    可用粮一律问 ``economy.food_supply_of()``。
    """
    from app.engine.economy import food_need_of, food_supply_of

    out: dict[str, float] = {}
    for cid in sorted(world.countries.keys()):
        need = food_need_of(world, cid, world.economy_constants)
        # 与 economy.py 步 4 同一表达式：缺口取自「净存量为负的那一部分」。
        net = food_supply_of(world, cid) - need
        out[cid] = min(1.0, -net / max(1, need)) if net < 0 else 0.0
    return out


# ------------------------------------------------------------------ UPKEEP ②
def apply_population_turn(
    world: "WorldState", turn: int, seq_start: int = 0
) -> list[DomainEvent]:
    """全图增长 → 需求与满足系数 → 饥荒损失 → 迁徙 → 一次 refresh。"""
    from app.domain.civ import effective_cell_yields, refresh_region_aggregates
    from app.domain.hexgrid import ensure_hex_grid, grid_neighbors
    from app.domain.modifiers import turn_modifiers

    ruleset, spec = _ruleset_and_spec(world)
    if ruleset is None or spec is None:
        return []
    states = getattr(world, "cell_state", None) or {}
    if not states:
        return []

    ensure_hex_grid(world)
    grid = world.hex_grid
    mods = turn_modifiers(world, turn)
    events: list[DomainEvent] = []
    seq = seq_start

    # —— 第一步：全图增长。用「本回合入口时」的满足系数（= 上一回合结算完毕的
    # 粮情，D-138）：本回合的粮还没收，用它去驱动本回合的增长是因果倒置。
    entry_shortfall = country_shortfalls(world, spec) if _famine_ready(spec) else {}
    grown_total = 0
    if _growth_ready(spec):
        for key in sorted(states):
            state = states[key]
            cell = grid.get(key)
            if cell is None or state.population <= 0:
                continue
            sat = 1.0 - entry_shortfall.get(cell.controller_country_id, 0.0)
            annual = _growth_rate(
                world, cell, state, sat, mods, ruleset, spec, turn=turn
            )
            if annual <= 0.0:
                continue
            delta = int(ruleset.per_turn(annual) * state.population)
            if delta <= 0:
                continue
            state.population += delta
            grown_total += delta
        if grown_total:
            events.append(
                _ev(
                    world, turn, seq, [], GROWTH_EVENT_TYPE,
                    f"population grew by {grown_total}",
                    {"growth": grown_total},
                )
            )
            seq += 1

    # —— 第二步：用**增长后**的人口与本回合格产粮重算需求与满足系数。
    # 先把格层聚合回填进 Region，使本函数与稍后的 ``economy.apply_upkeep``
    # 读到**同一批整数**，两边的缺口才能逐位相同。
    yields = effective_cell_yields(world, turn)
    refresh_region_aggregates(world, yields)
    shortfalls = country_shortfalls(world, spec) if _famine_ready(spec) else {}
    _store_shortfalls(world, turn, shortfalls)

    # —— 第三步：全图饥荒损失（死亡 + 待外流）与 unrest。
    deaths: dict[str, int] = {}
    outflow: dict[str, int] = {}
    if _famine_ready(spec):
        max_loss = ruleset.per_turn(float(spec.famine_loss_max_per_year))
        share = spec.migration_share
        for key in sorted(states):
            state = states[key]
            cell = grid.get(key)
            if cell is None or state.population <= 0:
                continue
            ratio = shortfalls.get(cell.controller_country_id, 0.0)
            if ratio <= 0.0:
                continue
            loss = int(state.population * max_loss * ratio)
            state.unrest = min(1.0, state.unrest + ratio)
            if loss <= 0:
                continue
            flee = int(loss * float(share)) if share is not None else 0
            deaths[key] = loss - flee
            if flee:
                outflow[key] = flee
            state.population -= loss

    # —— 第四步：全图迁徙。源格按 cell_key 字典序；目标格按（满足系数降序，
    # cell_key 升序）取第一个。不定死的话结果虽可重放，却是「碰巧」的可重放。
    moved = 0
    for key in sorted(outflow):
        people = outflow[key]
        cell = grid.get(key)
        if cell is None:
            deaths[key] = deaths.get(key, 0) + people
            continue
        here = shortfalls.get(cell.controller_country_id, 0.0)
        candidates = []
        for nb in grid_neighbors(grid, cell):
            if nb.key not in states:
                continue
            there = shortfalls.get(nb.controller_country_id, 0.0)
            if there < here:  # 满足系数更高 = 缺口比例更小
                candidates.append((there, nb.key))
        if not candidates:
            # 无处可去 → 全转死亡（§7.3）。
            deaths[key] = deaths.get(key, 0) + people
            continue
        candidates.sort()
        states[candidates[0][1]].population += people
        moved += people
    if moved:
        events.append(
            _ev(
                world, turn, seq, [], MIGRATION_EVENT_TYPE,
                f"{moved} people migrated",
                {"migrated": moved},
            )
        )
        seq += 1

    total_deaths = sum(deaths.values())
    if total_deaths:
        events.append(
            _ev(
                world, turn, seq, [], FAMINE_LOSS_EVENT_TYPE,
                f"famine killed {total_deaths}",
                {"deaths": total_deaths, "migrated": moved},
            )
        )
        seq += 1

    refresh_region_aggregates(world, yields)
    return events


# ------------------------------------------------------------------ AFTERMATH ①
def apply_war_damage(
    world: "WorldState", turn: int, seq_start: int = 0
) -> list[DomainEvent]:
    """交战格与被占格的人口死伤。产出折损仍由 ``occupied_yield`` 管（D-133）。"""
    from app.domain.civ import refresh_region_aggregates
    from app.domain.hexgrid import ensure_hex_grid

    ruleset, spec = _ruleset_and_spec(world)
    if ruleset is None or spec is None:
        return []
    states = getattr(world, "cell_state", None) or {}
    if not states or spec.war_loss_per_year is None:
        refresh_region_aggregates(world)
        return []

    ensure_hex_grid(world)
    grid = world.hex_grid
    per_turn_loss = ruleset.per_turn(float(spec.war_loss_per_year))
    events: list[DomainEvent] = []
    seq = seq_start
    losses = 0
    for key in sorted(states):
        state = states[key]
        cell = grid.get(key)
        if cell is None or state.population <= 0:
            continue
        # 被占格：实际控制者 ≠ 名义所有国。与 ``occupation.py`` 的口径同源。
        if cell.controller_country_id == cell.owner_country_id:
            continue
        loss = int(math.ceil(state.population * per_turn_loss))
        if loss <= 0:
            continue
        loss = min(loss, state.population)
        state.population -= loss
        losses += loss
    if losses:
        events.append(
            _ev(
                world, turn, seq, [], WAR_LOSS_EVENT_TYPE,
                f"war cost {losses} people",
                {"deaths": losses},
                phase=TurnPhase.AFTERMATH,
            )
        )
        seq += 1
    refresh_region_aggregates(world)
    return events


__all__ = [
    "FAMINE_LOSS_EVENT_TYPE",
    "GROWTH_EVENT_TYPE",
    "MIGRATION_EVENT_TYPE",
    "WAR_LOSS_EVENT_TYPE",
    "apply_population_turn",
    "apply_war_damage",
    "cell_capacity",
    "country_shortfalls",
    "reset_population_state",
    "stored_shortfall",
]
