"""建设层：UPKEEP ⑤ 队列推进，与 AFTERMATH ① 的设施损毁（文档 A §八）。**A 独占**。

为什么排队校验（``civ.plan_works``）不搬到本文件来：``plan_works`` 的签名在 A1 就
冻结在 ``domain/civ.py``，B 是从那里 import 的。而 domain 不许依赖 engine（§2.3），
在 civ.py 里延迟 import 本模块就是层级违规。所以按语义切开：
**校验与入队是领域规则**（只碰格状态、解锁门、派生 ID，全在 domain 层内），
**产能与金币结算是引擎**（要规则包换算、修正栈、事件、国库）。见 D-142。

设施上线**不改任何产出数值**，只把设施写进 ``cell_state.facilities``；下回合
``modifier_providers_world.facility_provider`` 采集时自然产出 ``FACILITY`` 源修正项。
A2 那个 provider 已经能覆盖，本步**一行都不用动它**（见 D-143）。

工期是**时长**，换算必经 ``ruleset.turns_for()``，不是 ``per_turn()``（§8.5）。
用错方向会把工期算差一个数量级，而 ``classical`` 的 ``turn_span_years`` 恰好是 1.0，
所以这个错误在默认包里**完全测不出来**——只有 span ≠ 1 的包能抓到。
"""
from __future__ import annotations

import math
from typing import TYPE_CHECKING

from app.domain.enums import EventDomain, TurnPhase, WorksStatus
from app.domain.events import DomainEvent, EventVisibility

if TYPE_CHECKING:  # pragma: no cover
    from app.domain.civ import WorksOrder
    from app.domain.ruleset import ConstructionSpec, Ruleset
    from app.domain.world import WorldState

PROGRESS_EVENT_TYPE = "construction.progress"
COMPLETED_EVENT_TYPE = "construction.completed"
CANCELLED_EVENT_TYPE = "construction.cancelled"
DAMAGE_EVENT_TYPE = "construction.facility_damaged"
INTERRUPT_EVENT_TYPE = "construction.order_interrupted"

# [D-148] 打断在建工程用 BLOCKED + 这个原因码。§8.2 说「BLOCKED 只用于五类拒绝」，
# §8.4 又说「在建工程单可被打断并退回 BLOCKED」——两句字面冲突。§8.2 真正禁的是
# 把「今年没钱」写成 BLOCKED（那会让内政席去改格子而不是去要钱）；战火打断是一件
# 真实发生的阻断，写 BLOCKED 正确。原因码留在 engine 层，**不进** civ.py 那五个
# 冻结常量——那五个是契约面，加第六个就是改契约。
WAR_INTERRUPTED = "WAR_INTERRUPTED"

# 队列里「还活着」的两档。COMPLETED / CANCELLED / BLOCKED 都不再吃产能。
_LIVE = (WorksStatus.QUEUED, WorksStatus.IN_PROGRESS)

# 浮点收尾容差：``invested`` 是多回合累加出来的，用严格 >= 会让最后一回合
# 因为末位误差差一丝而不完工，然后这张单永远卡在 99.999%。
_EPS = 1e-9


def _ruleset_and_spec(world: "WorldState") -> tuple["Ruleset | None", "ConstructionSpec | None"]:
    from app.domain.civ import _ruleset_id, _try_load_ruleset

    ruleset = _try_load_ruleset(_ruleset_id(world))
    if ruleset is None:
        return (None, None)
    return (ruleset, ruleset.construction)


def _ev(
    world: "WorldState",
    turn: int,
    seq: int,
    country_ids: list[str],
    event_type: str,
    description: str,
    impact: dict,
    phase: TurnPhase = TurnPhase.UPKEEP,
    public: bool = False,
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
            EventVisibility.public()
            if public
            else (
                EventVisibility.restricted(list(country_ids))
                if country_ids
                else EventVisibility.god()
            )
        ),
    )


def _construction_speed(world: "WorldState", country_id: str, turn: int) -> float:
    """``CONSTRUCTION_SPEED`` 修正栈的国家层结算值。base 取 1.0，当乘子用。"""
    from app.domain.modifiers import (
        ModifierKind, ModifierScope, resolve_for_world, turn_modifiers,
    )

    ruleset, _ = _ruleset_and_spec(world)
    mods = turn_modifiers(world, turn)
    chain = [(ModifierScope.WORLD, ""), (ModifierScope.COUNTRY, country_id)]
    return float(
        resolve_for_world(
            world, turn, 1.0, ModifierKind.CONSTRUCTION_SPEED,
            chain, mods, ruleset,
        ).value
    )


def _per_turn_cap(ruleset: "Ruleset", order: "WorksOrder", build_years: float) -> float:
    """单个工程本回合投入上限 = 总需求 ÷ 工期回合数（§8.2：避免一回合盖一座大城）。

    ``turns_for`` 永不返回 0，所以这里不会除零；用 ``per_turn`` 替换会得到一个
    在 span=1 时完全正确、在 span≠1 时差一个数量级的值（§8.5）。
    """
    return order.industry_required / float(ruleset.turns_for(build_years))


def advance_construction_turn(
    world: "WorldState", turn: int, seq_start: int = 0
) -> list[DomainEvent]:
    """UPKEEP ⑤：按 ``(priority, order_id)`` 依次投入产能与金币 → 完工 → 设施上线。

    消费的是**上一回合** ``apply_civ_allocation`` 落盘的 ``world.civ_allocation[cid]``：
    UPKEEP 早于本回合的朝议与裁断，``ExecutionContext`` 此时还不存在（§8.2 时序框）。

    降级顺序写死（§8.2）：升序**依次满足**，前面吃饱后面才吃，**不做均摊**——均摊会
    让所有工程一起慢慢爬，一个也完不了工。某单本回合分到 0 → 维持原状态，
    **绝不改判 BLOCKED**。
    """
    ruleset, _spec = _ruleset_and_spec(world)
    if ruleset is None:
        return []

    from app.domain.civ import country_industrial_capacity

    queues: dict[str, list] = getattr(world, "works_queue", None) or {}
    allocs: dict = getattr(world, "civ_allocation", None) or {}
    states: dict = getattr(world, "cell_state", None) or {}
    grid: dict = getattr(world, "hex_grid", None) or {}

    events: list[DomainEvent] = []
    seq = seq_start

    for country_id in sorted(queues):
        live = [o for o in queues[country_id] if o.status in _LIVE]
        if not live:
            continue
        live.sort(key=lambda o: (o.priority, o.order_id))

        alloc = allocs.get(country_id)
        # D-217：UPKEEP(T) 只消费 DECISION(T-1) 写入的拨付。旧、同回合、
        # 未来或缺失记录都按零处理，且不得借此扣库房。
        allocation_is_fresh = (
            alloc is not None and int(alloc.turn) == int(turn) - 1
        )
        research_share = (
            float(alloc.research_share) if allocation_is_fresh else 0.0
        )
        gold_left = float(alloc.works_gold) if allocation_is_fresh else 0.0
        # **双花根除**（§8.2）：产能在这里一次性按 research_share 劈开，建设只花
        # ``1 − share`` 那半；花不完不回流给科研、不跨回合结转。B 的科研同理各取一半。
        # 两边都按「工业产出 × share」自行取数的话，必然双花。
        capacity_left = max(
            0.0,
            country_industrial_capacity(world, country_id)
            * (1.0 - research_share)
            * _construction_speed(world, country_id, turn),
        )

        invested_total = 0.0
        gold_spent = 0.0
        completed: list[str] = []
        cancelled: list[str] = []

        for order in live:
            fspec = ruleset.facilities.get(order.facility)
            if fspec is None or fspec.industry_cost is None or fspec.build_years is None:
                continue
            remaining = order.industry_required - order.industry_invested
            if remaining <= _EPS or order.industry_required <= 0.0:
                continue

            # 金币与产能按同一比例消耗：每单位产能配 ``gold_cost / industry_cost`` 金币。
            # [D-149] WorksOrder 是冻结模型（extra="forbid"），**没有 gold_invested 字段**，
            # 所以金币只能当本回合的节流闸，不能跨回合记账。按比例挂在产能上是唯一
            # 既不加字段、又不会让「钱花了但工程没动」的口径。
            gold_per_unit = 0.0
            if fspec.gold_cost:
                gold_per_unit = float(fspec.gold_cost) / order.industry_required
            by_gold = (gold_left / gold_per_unit) if gold_per_unit > 0.0 else float("inf")

            invest = min(
                remaining,
                _per_turn_cap(ruleset, order, fspec.build_years),
                capacity_left,
                by_gold,
            )
            if invest <= _EPS:
                # 本回合分到 0：维持 QUEUED / IN_PROGRESS，progress 不变。
                continue

            order.industry_invested += invest
            capacity_left -= invest
            invested_total += invest
            spent = invest * gold_per_unit
            gold_left -= spent
            gold_spent += spent
            if order.status == WorksStatus.QUEUED:
                order.status = WorksStatus.IN_PROGRESS

            if order.industry_invested + _EPS < order.industry_required:
                continue

            # ---- 完工判定。期间格子可能已失守、或位子被别的工程占掉了。
            state = states.get(order.cell_key)
            cell = grid.get(order.cell_key)
            if (
                state is None
                or cell is None
                or cell.controller_country_id != country_id
                or order.facility in state.facilities
                or len(state.facilities) >= state.facility_slots
            ):
                # 已投入产能**不退**——打断的工期就是打断了（§8.4 同口径）。
                order.status = WorksStatus.CANCELLED
                cancelled.append(order.order_id)
                continue

            state.facilities.append(order.facility)
            state.facilities.sort(key=lambda f: f.value)
            order.status = WorksStatus.COMPLETED
            completed.append(order.order_id)

        # ---- 扣国库。treasury 是 int 且 ge=0、validate_assignment=True，
        # 所以先在本地算再 max(0, ...) 赋值，与 economy.py:386 同口径。
        if gold_spent > 0.0:
            country = world.countries.get(country_id)
            if country is not None:
                country.treasury = max(0, country.treasury - int(math.ceil(gold_spent)))

        if invested_total <= 0.0 and not completed and not cancelled:
            continue

        events.append(
            _ev(
                world,
                turn,
                seq,
                [country_id],
                PROGRESS_EVENT_TYPE,
                f"工程推进：投入产能 {invested_total:.2f}、金币 {gold_spent:.2f}",
                {
                    "industry_invested": invested_total,
                    "gold_spent": gold_spent,
                    "orders_advanced": float(len(live)),
                },
            )
        )
        seq += 1

        if completed:
            events.append(
                _ev(
                    world,
                    turn,
                    seq,
                    [country_id],
                    COMPLETED_EVENT_TYPE,
                    f"设施落成 {len(completed)} 座",
                    {"completed": float(len(completed))},
                    public=True,  # 别国看得见新起的要塞
                )
            )
            seq += 1
        if cancelled:
            events.append(
                _ev(
                    world,
                    turn,
                    seq,
                    [country_id],
                    CANCELLED_EVENT_TYPE,
                    f"工程作废 {len(cancelled)} 单（格已失守或设施位被占）",
                    {"cancelled": float(len(cancelled))},
                )
            )
            seq += 1

    return events


def apply_facility_war_damage(
    world: "WorldState", turn: int, seq_start: int = 0
) -> list[DomainEvent]:
    """AFTERMATH ①：交战格上的设施按概率损毁，在建工程可被打断退回 BLOCKED（§8.4）。

    两个概率都是**年率**，经 ``ruleset.per_turn()`` 换到回合——这里用 ``per_turn``
    而不是 ``turns_for``，因为它们是**比率**不是时长，方向与工期相反。
    未标定 → 整段 no-op，不猜数。
    """
    ruleset, spec = _ruleset_and_spec(world)
    if ruleset is None or spec is None:
        return []

    from app.domain.civ import civ_rng

    dmg = spec.facility_damage_chance_per_year
    itr = spec.order_interrupt_chance_per_year
    if dmg is None and itr is None:
        return []

    states: dict = getattr(world, "cell_state", None) or {}
    grid: dict = getattr(world, "hex_grid", None) or {}
    queues: dict[str, list] = getattr(world, "works_queue", None) or {}

    events: list[DomainEvent] = []
    seq = seq_start

    # 交战格 = 被占格：控制者与所有者不一致，与 occupation.py:63 / A3 战损同一口径。
    contested = {
        key
        for key, cell in grid.items()
        if cell.controller_country_id
        and cell.owner_country_id
        and cell.controller_country_id != cell.owner_country_id
    }
    if not contested:
        return []

    if dmg is not None:
        rate = float(ruleset.per_turn(float(dmg)))
        for cell_key in sorted(contested):
            state = states.get(cell_key)
            if state is None or not state.facilities:
                continue
            rng = civ_rng(world, turn, "AFTERMATH", cell_key, "facility_damage")
            # 逐座独立掷，按 value 排序保证同种子逐字可重放。
            for facility in sorted(list(state.facilities), key=lambda f: f.value):
                if rng.random() >= rate:
                    continue
                state.facilities.remove(facility)
                owner = grid[cell_key].owner_country_id or ""
                events.append(
                    _ev(
                        world,
                        turn,
                        seq,
                        [owner] if owner else [],
                        DAMAGE_EVENT_TYPE,
                        f"{cell_key} 的 {facility.value} 在战火中损毁",
                        {"facilities_lost": 1.0},
                        phase=TurnPhase.AFTERMATH,
                        public=True,
                    )
                )
                seq += 1

    if itr is not None:
        rate = float(ruleset.per_turn(float(itr)))
        for country_id in sorted(queues):
            for order in queues[country_id]:
                if order.status not in _LIVE or order.cell_key not in contested:
                    continue
                rng = civ_rng(world, turn, "AFTERMATH", order.order_id, "order_interrupt")
                if rng.random() >= rate:
                    continue
                order.status = WorksStatus.BLOCKED
                order.blocked_reason = WAR_INTERRUPTED
                events.append(
                    _ev(
                        world,
                        turn,
                        seq,
                        [country_id],
                        INTERRUPT_EVENT_TYPE,
                        f"{order.cell_key} 的 {order.facility.value} 工程被战火打断",
                        # 已投入产能不退，所以这里报的是「白扔了多少」。
                        {"industry_forfeited": float(order.industry_invested)},
                        phase=TurnPhase.AFTERMATH,
                    )
                )
                seq += 1

    return events


__all__ = [
    "CANCELLED_EVENT_TYPE",
    "COMPLETED_EVENT_TYPE",
    "DAMAGE_EVENT_TYPE",
    "INTERRUPT_EVENT_TYPE",
    "PROGRESS_EVENT_TYPE",
    "WAR_INTERRUPTED",
    "advance_construction_turn",
    "apply_facility_war_damage",
]
