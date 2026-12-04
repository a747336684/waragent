"""AFTERMATH 阶段末：出局判定（v1.20 第三步）。

运行日志审计发现：控制格归零的国家仍然照常决策、照常被当作外交与进攻对象，
盘面上也看不出它已经没有领土。这里只做一件事——把「0 控制格」标记为出局，
并发一条公开事件。领土是唯一判据：国库和粮食不能让一个没有土地的政权继续存在。

v1.23 收尾（§35.5 第 1 条）追加：出局国参与的战争不会自动终止，导致
盘面上长期挂着一堆「与已亡国交战中」的 ACTIVE 战争，既污染战争计数，
又让存活国永远处于战时税收惩罚与战争疲劳递增之中。现在：当一场战争
的某一方已全员出局时，该战争直接置为 ENDED 并记录 end_turn。

刻意不做的事（保持本步改动面最小）：
- 不没收国库/粮食，终局计分仍按既有口径（出局国自然只剩经济项）。
- 双方都还活着的战争仍由 PeaceEngine 负责停火与和谈，本模块不插手。
- 不回滚已发生的条约与事件。

幂等：已标记 eliminated 的国家不会重复发事件；本函数可在同一回合内多次调用。
"""
from __future__ import annotations

from app.domain.enums import EventDomain, TurnPhase, WarStatus
from app.domain.events import DomainEvent, EventVisibility
from app.domain.world import WorldState


def _mk_event(
    sim_id: str, turn: int, seq: int, domain: EventDomain, event_type: str,
    actors: list[str], subjects: list[str], description: str,
    numeric_impact: dict, visibility: EventVisibility,
) -> DomainEvent:
    return DomainEvent(
        simulation_id=sim_id, turn=turn, sequence=seq,
        phase=TurnPhase.AFTERMATH, domain=domain, type=event_type,
        actor_country_ids=list(actors), subject_ids=list(subjects),
        description=description, numeric_impact=numeric_impact,
        visibility=visibility,
    )


def has_territory(world: WorldState, country_id: str) -> bool:
    """是否还控制着至少一块土地。

    有 hex_grid 时以格层实控为准（与 §26 计分口径一致）；
    旧场景无网格时退化为 Region 层实控。
    """
    if world.hex_grid:
        return any(
            c.controller_country_id == country_id for c in world.hex_grid.values()
        )
    return any(
        r.controller_country_id == country_id for r in world.regions.values()
    )


def is_active_country(world: WorldState, country_id: str) -> bool:
    """该国是否仍在局中（未被标记出局）。

    v1.23 收尾（§35.5 第 1 条）：外交目标、关系列表、进攻推荐等所有
    「可选对象」的生成处都该过这道闸，否则 AI 会反复向已亡国发提议、
    把宝贵的每回合两个外交名额烧在不存在的对手上。
    """
    # 判据本体住在 domain 层（WorldState.is_country_active），这里只做转发，
    # 保证 engine 与 agents 两边永远是同一口径。
    return world.is_country_active(country_id)


def _end_wars_with_eliminated_side(
    world: WorldState, turn: int, seq: int, sim_id: str,
) -> tuple[list[DomainEvent], int]:
    """一方已全员出局的 ACTIVE/CEASEFIRE 战争直接结束。"""
    events: list[DomainEvent] = []
    for war_id in sorted(world.wars.keys()):
        war = world.wars[war_id]
        if war.status is WarStatus.ENDED:
            continue
        attackers_alive = [c for c in war.attackers if is_active_country(world, c)]
        defenders_alive = [c for c in war.defenders if is_active_country(world, c)]
        if attackers_alive and defenders_alive:
            continue
        wiped = "defenders" if not defenders_alive else "attackers"
        war.status = WarStatus.ENDED
        war.end_turn = turn
        events.append(_mk_event(
            sim_id, turn, seq, EventDomain.WAR,
            "war.ended",
            actors=sorted(set(war.attackers) | set(war.defenders)),
            subjects=[war.id],
            description=f"战争 {war.id} 因{'守方' if wiped == 'defenders' else '攻方'}全员出局而终止",
            numeric_impact={
                "war_id": war.id, "reason": "side_eliminated",
                "eliminated_side": wiped, "end_turn": turn,
            },
            visibility=EventVisibility.public(),
        ))
        seq += 1
    return events, seq


def apply_elimination(
    world: WorldState, turn: int, seq_start: int = 0,
) -> tuple[WorldState, list[DomainEvent]]:
    """把控制格归零的国家标记为出局，并终止一方已全员出局的战争。"""
    events: list[DomainEvent] = []
    seq = seq_start
    sim_id = world.simulation.id
    for cid in sorted(world.countries.keys()):
        country = world.countries[cid]
        if getattr(country, "eliminated", False):
            continue
        if has_territory(world, cid):
            continue
        country.eliminated = True
        events.append(_mk_event(
            sim_id, turn, seq, EventDomain.WAR,
            "war.country_eliminated",
            actors=[cid], subjects=[cid],
            description=f"{country.name} 失去全部实控领土，退出本局",
            numeric_impact={"country_id": cid, "eliminated_turn": turn},
            visibility=EventVisibility.public(),
        ))
        seq += 1
    # 先标记出局，再结算战争——顺序不能反，否则本回合刚亡国的战争会拖到下回合才结束。
    war_events, seq = _end_wars_with_eliminated_side(world, turn, seq, sim_id)
    events.extend(war_events)
    return world, events


__all__ = ["apply_elimination", "has_territory", "is_active_country"]
