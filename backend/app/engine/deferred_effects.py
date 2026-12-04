"""UPKEEP 最前置步骤：兑现上一回合欠下的内政代价（施工文档 A §12 Commit A0 / 冻结契约 §5.6）。

背景（为什么必须有本模块）：
:class:`app.domain.execution.DeferredDomesticEffect` 的类注释写着「下回合 UPKEEP
才生效」，``insubordination.py`` 也确实在偏离命中时把 ``apply_on_turn =
命令回合 + 1`` 的欠账排了进来，但全仓库**没有任何消费点**——欠账只被生产、
从不兑现。于是「这回合少征了人，代价下回合才付」在数值上等于免费：
稳定度不掉、人力不扣、容器只涨不清。本模块就是那个缺失的兑现点。

契约要点：

* **位置**：由 :mod:`app.engine.turn_orchestrator` 在 UPKEEP 阶段**最前**调用，
  早于税收与人口结算（§5.6）。先付欠账、再按新稳定度征税，欠账才真的有代价；
  反过来先征税会让这一回合的惩罚凭空延后一整回合。
* **不按 ``reason_code`` 分支**：本模块对欠账**一视同仁**，只认
  ``stability_cost`` / ``shortfall_manpower`` 两个数值字段（[自行决断 D-120]）。
  朝廷层后续会往同一个容器里塞 ``reason_code="BROKEN_PROMISE"`` 的公开毁约欠账；
  任何按 ``reason_code`` 写死的 if 分支都会把它静默吞掉。
* **出队即清账**：兑现后立刻把该条从 ``world.deferred_domestic_effects`` 摘掉，
  保证 T+2 不会二次扣减（验收 D-206）。
* **确定性**：按 ``(country_id, effect_id)`` 字典序兑现，同一状态重放逐字节一致；
  本模块不掷骰、不读时钟、不使用内置 ``hash()``。

模块边界：只依赖 ``domain``（世界状态与事件），不依赖持久化、API 与 agents。
"""
from __future__ import annotations

from app.domain.enums import EventDomain, TurnPhase
from app.domain.events import DomainEvent, EventVisibility
from app.domain.execution import DeferredDomesticEffect
from app.domain.world import WorldState

# §5.6：兑现事件的类型名。domestic.* 前缀与 politics.py 的内政事件保持同一族，
# 便于前端与计分按域筛选；名字里写 applied 是为了和「排进欠账」区分开。
DEFERRED_EFFECT_EVENT_TYPE: str = "domestic.deferred_effect_applied"


def _clamp01(x: float) -> float:
    """把归一化字段夹回 [0.0, 1.0]。

    ``Country.stability`` 是 ``Unit`` 且 ``Country`` 开了 ``validate_assignment``，
    扣成负数会直接抛校验错误，因此写回前必须夹紧。
    """
    return max(0.0, min(1.0, x))


def _due_effects(
    world: WorldState, turn: int
) -> list[DeferredDomesticEffect]:
    """挑出本回合到期的欠账，并给出确定性顺序。

    输入：世界状态与当前回合。
    输出：按 ``(country_id, effect_id)`` 升序排列的到期欠账列表。
    异常：无。

    只取 ``apply_on_turn == turn``（§5.6 原文）。回合只会由
    ``current_turn + 1`` 单步推进，且生产端一律写 ``命令回合 + 1``，
    因此不存在「跳过一回合导致欠账过期」的路径；这里刻意不写
    ``<= turn`` 的兜底，避免把潜在的回合推进 bug 悄悄吃掉。
    """
    return sorted(
        (e for e in world.deferred_domestic_effects if e.apply_on_turn == turn),
        key=lambda e: (e.country_id, e.effect_id),
    )


def apply_deferred_domestic_effects(
    world: WorldState, turn: int, seq_start: int = 0
) -> tuple[WorldState, list[DomainEvent]]:
    """兑现 ``apply_on_turn == turn`` 的内政欠账，并把它们从容器里摘除。

    每条到期欠账依次：扣 ``stability_cost`` → 扣 ``shortfall_manpower`` →
    发一条结构化事件 → 出队。容器为空（默认状态）时本函数是纯粹的空转，
    不产生事件、不改世界，因此 ``court_enabled=false`` 的旧路径零影响。

    输入：
        world: 世界状态，就地修改。
        turn: 当前回合号；只兑现 ``apply_on_turn`` 恰好等于它的欠账。
        seq_start: 本阶段首条事件的 ``sequence``（[自行决断 D-119]，与
            ``economy.apply_upkeep`` 同款可选参数，默认 0 时调用方可写作
            ``apply_deferred_domestic_effects(world, turn)``）。

    输出：``(world, events)``，``events`` 的 ``sequence`` 从 ``seq_start`` 递增。

    异常：无。找不到对应国家的欠账（已出局/已删除）照样出队但不发事件，
        以免烂账永远卡在容器里反复重试（[自行决断 D-120]）。
    """
    due = _due_effects(world, turn)
    if not due:
        return world, []

    sim_id = world.simulation.id
    events: list[DomainEvent] = []
    seq = seq_start

    for effect in due:
        country = world.countries.get(effect.country_id)
        if country is None:
            continue

        stability_before = country.stability
        country.stability = _clamp01(stability_before - effect.stability_cost)
        stability_after = country.stability

        manpower_before = country.manpower_available
        country.manpower_available = max(
            0, manpower_before - effect.shortfall_manpower
        )
        manpower_after = country.manpower_available

        events.append(
            DomainEvent(
                simulation_id=sim_id,
                turn=turn,
                sequence=seq,
                phase=TurnPhase.UPKEEP,
                domain=EventDomain.DOMESTIC,
                type=DEFERRED_EFFECT_EVENT_TYPE,
                actor_country_ids=[effect.country_id],
                subject_ids=[effect.country_id],
                description=(
                    f"{effect.country_id} 兑现上回合内政欠账"
                    f"（{effect.reason_code}，由 {effect.source_seat.value} 造成）："
                    f"稳定度 {stability_before:.4f} → {stability_after:.4f}；"
                    f"可用人力 {manpower_before} → {manpower_after}"
                ),
                numeric_impact={
                    "effect_id": effect.effect_id,
                    "reason_code": effect.reason_code,
                    "source_seat": effect.source_seat.value,
                    "apply_on_turn": effect.apply_on_turn,
                    "stability_cost": effect.stability_cost,
                    "stability_before": stability_before,
                    "stability_after": stability_after,
                    "shortfall_manpower": effect.shortfall_manpower,
                    "manpower_available_before": manpower_before,
                    "manpower_available_after": manpower_after,
                },
                # 欠账的来由是本国朝堂内部的阳奉阴违，与 court.deviation_applied
                # 同为本国可见；对外只表现为稳定度数字变化。
                visibility=EventVisibility.restricted([effect.country_id]),
            )
        )
        seq += 1

    # 出队按对象身份剔除，避免两条字段完全相同的欠账被一起误删。
    paid_ids = {id(e) for e in due}
    world.deferred_domestic_effects[:] = [
        e for e in world.deferred_domestic_effects if id(e) not in paid_ids
    ]
    return world, events


__all__ = ["DEFERRED_EFFECT_EVENT_TYPE", "apply_deferred_domestic_effects"]
