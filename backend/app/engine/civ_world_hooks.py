"""世界层的六个挂钩点。**A 独占**（施工文档 A §12 第 7 条）。

A1 建空桩，A2 至 A5 往里填实现，**一行都不回头碰 ****`turn_orchestrator.py`**。
这是本步最重要的一道隔离：编排器在 A1 之后对**双方**冻结，而它是全仓最容易被
两个 agent 同时改到的文件（962 行、十一个相都穿过它）。

调用位置（文档 A §〇 回合图，逐字）：
  UPKEEP ②            -> ``apply_population_turn``   （增长 → 粮需 → 饥荒/外流）A3
  UPKEEP ③            -> ``apply_cell_taxation``      （逐格产出 × 修正栈 → 库房）A2
  UPKEEP ④            -> ``apply_trade_turn``         （路线复核 → 封锁重算 → 收入）A5
  UPKEEP ⑤            -> ``advance_construction``     （队列推进 → 完工 → 上线）A4
  DECISION 三波之后     -> ``apply_civ_allocation``     （拨付落盘）**A1 就交空桩**
  AFTERMATH ①         -> ``apply_war_damage``         （人口死伤 → 占区折损 → 设施损毁）A3

**为何钩子返回事件列表而不是 ****`None`**：回合事件需要连续的 ``sequence``，而序号由
编排器掌管。钩子收 ``seq_start``、返回事件，编排器负责拼接与计数——这正是 A0 的
``apply_deferred_domestic_effects()`` 已经用上的口径。如果钩子返回 ``None`` 而自己
往容器里塞事件，A2 就不得不回头改编排器去接序号，而那时它已经冻结了。
（B 的三个钩子返回 ``None``，因为它们只改朝廷层容器，不产世界事件。）

全部六个钩子在 ``ruleset_id == ""`` 时必须返回空列表（§4.3）；空桩阶段天然成立，
填实现时**第一行就要写那个判空**。
"""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from app.domain.events import DomainEvent
    from app.domain.execution import ExecutionContext
    from app.domain.world import WorldState


def apply_population_turn(
    world: "WorldState", turn: int, seq_start: int = 0
) -> list["DomainEvent"]:
    """UPKEEP ②：人口增长 → 粮食需求 → 饥荒 / 外流。**A3 填**。

    三件事必须同一个钩子里做完：先长人再算粮需，而饥荒又要回头扣刚长的人。
    拆成三个相会让「本回合长的人算不算进本回合的口粮」变成一个无法回答的问题。
    """
    if not getattr(world, "ruleset_id", ""):
        return []
    from app.engine.population import apply_population_turn as _run

    return _run(world, turn, seq_start)


def apply_cell_taxation(
    world: "WorldState", turn: int, seq_start: int = 0
) -> list["DomainEvent"]:
    """UPKEEP ③：逐格产出 × 修正栈 → 库房。**A2 填**。

    A2 接入时的铁律：``economy.py:253`` 仍是 ``food_stock`` 的**唯一**写入点，
    本钩子只提供逐格聚合后的产出，不自己开第二个写入点。
    """
    if not getattr(world, "ruleset_id", ""):
        return []
    from app.domain.civ import (
        effective_cell_yields,
        refresh_region_aggregates,
        seed_cell_state,
    )

    seed_cell_state(world)
    yields = effective_cell_yields(world, turn)
    refresh_region_aggregates(world, yields)
    del seq_start
    return []


def apply_trade_turn(
    world: "WorldState", turn: int, seq_start: int = 0
) -> list["DomainEvent"]:
    """UPKEEP ④：路线复核（通路 + 非交战）→ 封锁重算 → 收入。**A5 填**。

    开头第一件事是清空上回合的 ``world.blockades``：封锁标记单回合有效，
    不清就会出现「部队早已死光、商路还断着」。详见 ``BlockadeMark`` 的说明。
    """
    if not getattr(world, "ruleset_id", ""):
        return []
    from app.engine.trade import apply_trade_routes_turn

    return apply_trade_routes_turn(world, turn, seq_start)


def advance_construction(
    world: "WorldState", turn: int, seq_start: int = 0
) -> list["DomainEvent"]:
    """UPKEEP ⑤：建设队列推进 → 完工 → 设施上线。**A4 填**。

    一个容易错的时序（文档 A §四末）：UPKEEP 在本回合的朝议与裁断**之前**，
    所以 ``ExecutionContext`` 此时**还不存在**。队列消费的是**上一回合**
    ``apply_civ_allocation`` 落盘的 ``world.civ_allocation[cid]``，不是本回合的。
    """
    if not getattr(world, "ruleset_id", ""):
        return []
    from app.engine.construction import advance_construction_turn

    return advance_construction_turn(world, turn, seq_start)


def apply_civ_allocation(
    world: "WorldState", ctx: "ExecutionContext", *, seq_start: int = 0
) -> list["DomainEvent"]:
    """DECISION 三波之后：读君主裁断与四席奏报，算出各国本回合的工程 / 科研拨付，
    落盘为 ``world.civ_allocation``。判定式与时序见冻结契约 §5.4。

    **签名由文档 A §12 冻结为 ****`apply_civ_allocation(world, ctx)`**；``seq_start``
    作为仅关键字参数追加，两参的冻结调用形式仍然成立。

    **排序铁律**：必须在 B 的 ``maybe_run_policy_shift`` **之前**（§4.4）。

    本桩属 A1 交付范围、**不得留到 A4**（文档 A §一 第 130 行）：拨付是两侧
    共用的时序锚点，B 的奏报解析要靠它存在才能对齐。
    """
    if not getattr(world, "ruleset_id", ""):
        return []

    # D-210 / D-212：A 只消费 ExecutionContext 中已经验证的 typed memo；
    # 不再解析原文，也不建模块级缓存。规则值从 A 侧规则包读取，不硬编码。
    from app.domain.civ import CivAllocation, _try_load_ruleset, plan_works
    from app.domain.court import CourtSeat, RulingDisposition
    from app.domain.court_memos import ForeignMemo, InteriorMemo, WarMemo

    ruleset = _try_load_ruleset(str(getattr(world, "ruleset_id", "") or ""))
    if ruleset is None:
        return []

    command = getattr(ctx, "effective_command", None)
    country_id = str(getattr(command, "country_id", "") or "")
    turn = int(getattr(command, "turn", 0) or 0)
    country = (getattr(world, "countries", None) or {}).get(country_id)
    if not country_id or turn < 1 or country is None:
        return []

    ruling = getattr(command, "court_ruling", None)

    def disposition_of(seat: CourtSeat) -> RulingDisposition:
        # 正常朝议命令总有归一后的 ruling；旧/手写命令缺失时按契约的
        # UNSTATED 档处理，而不是擅造 ADOPTED。
        if ruling is None:
            return RulingDisposition.UNSTATED
        return ruling.disposition_of(seat)

    def factor_for(seat: CourtSeat) -> float:
        disposition = disposition_of(seat)
        if disposition is RulingDisposition.ADOPTED:
            return float(ruleset.works_grant_factor_adopted)
        if disposition in {
            RulingDisposition.PARTIAL,
            RulingDisposition.UNSTATED,
        }:
            return float(ruleset.works_grant_factor_partial)
        return 0.0

    memos = dict(getattr(ctx, "validated_memos", None) or {})
    interior = memos.get(CourtSeat.INTERIOR_MINISTER)

    # §5.4：称病、缺行或预算行降级都落为显式 NO_MEMO；局部数值夹回（如负数
    # 夹到 0）不是整行降级，仍保留本席其余合法请求。
    budget_degraded = False
    if isinstance(interior, InteriorMemo):
        budget_degraded = any(
            warning == "MISSING_OPTIONAL:BUDGET_REQUEST"
            or warning.startswith("MISSING_SEGMENT:BUDGET_REQUEST")
            or warning.startswith("INVALID_VALUE:BUDGET_REQUEST")
            for warning in interior.normalization_warnings
        )
    if not isinstance(interior, InteriorMemo) or budget_degraded:
        allocation = CivAllocation(
            turn=turn,
            works_gold=0.0,
            research_gold=0.0,
            research_share=0.0,
            grant_basis="NO_MEMO",
        )
        world.civ_allocation[country_id] = allocation
        del seq_start
        return []

    disposition = disposition_of(CourtSeat.INTERIOR_MINISTER)
    factor = factor_for(CourtSeat.INTERIOR_MINISTER)

    war = memos.get(CourtSeat.WAR_MINISTER)
    foreign = memos.get(CourtSeat.FOREIGN_MINISTER)
    military_reserve = (
        max(0.0, float(war.budget_request_gold))
        * factor_for(CourtSeat.WAR_MINISTER)
        if isinstance(war, WarMemo)
        else 0.0
    )
    foreign_reserve = (
        max(0.0, float(foreign.budget_request_gold))
        * factor_for(CourtSeat.FOREIGN_MINISTER)
        if isinstance(foreign, ForeignMemo)
        else 0.0
    )

    # ResourceEnvelope.gold_available 是本回合构造执行上下文时的正式国库快照；
    # 与 world treasury 取较小值可在异常重放时避免拨出快照之外的金币。
    envelope_treasury = float(
        getattr(getattr(ctx, "resource_envelope", None), "gold_available", 0.0)
        or 0.0
    )
    treasury = min(max(0.0, float(country.treasury)), max(0.0, envelope_treasury))
    available = max(0.0, treasury - military_reserve - foreign_reserve)

    # §5.4 的确定顺序：工程先于科研；research_share 不乘君主倍率。
    works_gold = min(
        max(0.0, float(interior.budget_request_gold_works)) * factor,
        available,
    )
    research_gold = min(
        max(0.0, float(interior.budget_request_gold_research)) * factor,
        max(0.0, available - works_gold),
    )
    allocation = CivAllocation(
        turn=turn,
        works_gold=works_gold,
        research_gold=research_gold,
        research_share=float(interior.research_focus_share),
        grant_basis=disposition.value,
    )
    world.civ_allocation[country_id] = allocation

    # 内政请求已有 typed list；这就是 plan_works 的生产入口。函数自身会守住
    # 五类 BLOCKED、零拨付不接新单与幂等 order_id。
    plan_works(world, country_id, list(interior.proposed_works), allocation)
    del seq_start
    return []


def apply_war_damage(
    world: "WorldState", turn: int, seq_start: int = 0
) -> list["DomainEvent"]:
    """AFTERMATH ①：人口死伤与逸散 → 被占格产出折损 → 设施损毁。

    产出折损仍由 ``occupied_yield`` 管（D-133）；人口折损是 A3 新增的；
    设施损毁与在建工程打断是 A4 新增的（§8.4）。

    两段拼接时 ``seq_start`` 必须接着人口那段的长度往后数：事件序号由编排器
    掌管、必须连续，两段各自从 ``seq_start`` 起算会碰号。
    """
    if not getattr(world, "ruleset_id", ""):
        return []
    from app.engine.construction import apply_facility_war_damage
    from app.engine.population import apply_war_damage as _run

    events = _run(world, turn, seq_start)
    events.extend(apply_facility_war_damage(world, turn, seq_start + len(events)))
    return events


__all__ = [
    "advance_construction",
    "apply_cell_taxation",
    "apply_civ_allocation",
    "apply_population_turn",
    "apply_trade_turn",
    "apply_war_damage",
]
