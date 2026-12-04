"""AFTERMATH 阶段一：占领计时、驻军成本与抵抗事件（施工文档 §11.17）。

实现约束：
- 不引入新字段（“驻军”仅用财政成本表达）。
- 不改 owner_country_id；抵抗事件不改控制权也不产生伤亡。
- 参数均取自 world.politics_constants，引擎层不硬编码。
阶段子步骤（固定）：
1. 对每个占领中的地区（controller != owner）occupation_turns += 1。
2. 按占领国汇总 occupation_cost，从 treasury 扣除；不足足档创treasury=0 并标记 garrison_underfunded。
3. 逐地区判定抵抗：garrison_underfunded 或 occupation_turns % interval == 0 → war.resistance。
4. 占领国 stability 扣减（单回合封顶 0.10），写 numeric_impact。
"""
from __future__ import annotations

from app.domain.enums import EventDomain, TurnPhase
from app.domain.events import DomainEvent, EventVisibility
from app.domain.world import WorldState


def _clamp01(x: float) -> float:
    return max(0.0, min(1.0, x))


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


def apply_occupation(
    world: WorldState, turn: int, seq_start: int = 0,
) -> tuple[WorldState, list[DomainEvent], set[str]]:
    """返回（world, events, resistance_region_ids）；resistance_region_ids 供 Politics/Peace归零使用。"""
    pc = world.politics_constants
    events: list[DomainEvent] = []
    seq = seq_start
    sim_id = world.simulation.id

    # 步 1：occupation_turns 递增（仅对真实占领、控制权 == 非 owner）
    occupied_by_country: dict[str, list[str]] = {}
    for rid in sorted(world.regions.keys()):
        r = world.regions[rid]
        if r.controller_country_id is None:
            continue
        if r.controller_country_id == r.owner_country_id:
            # controller 回到 owner 时仍归零在 Combat/PeaceEngine 处理；此处不重复
            continue
        r.occupation_turns = r.occupation_turns + 1
        occupied_by_country.setdefault(r.controller_country_id, []).append(rid)

    # 步 2：逐国计算占领成本
    garrison_underfunded: set[str] = set()
    for cid in sorted(occupied_by_country.keys()):
        occ_regions = occupied_by_country[cid]
        pop_sum = sum(world.regions[rid].population for rid in occ_regions)
        cost = int(round(pop_sum * pc.occupation_cost_per_pop))
        country = world.countries.get(cid)
        if country is None:
            continue
        before = country.treasury
        if country.treasury >= cost:
            country.treasury -= cost
            paid = cost
            underfunded = False
        else:
            paid = country.treasury
            country.treasury = 0
            underfunded = True
            garrison_underfunded.add(cid)
        events.append(_mk_event(
            sim_id, turn, seq, EventDomain.ECONOMY,
            "war.occupation_cost",
            actors=[cid], subjects=sorted(occ_regions),
            description=(
                f"{cid} 占领驻军成本 {paid}/{cost}、国库 {before} → {country.treasury}"
                + ("（不足额）" if underfunded else "")
            ),
            numeric_impact={
                "cost": cost, "paid": paid,
                "treasury_before": before, "treasury_after": country.treasury,
                "garrison_underfunded": underfunded,
                "region_count": len(occ_regions),
                "population_sum": pop_sum,
            },
            visibility=EventVisibility.public(),
        ))
        seq += 1

    # 步 3：抵抗事件逐地区判定
    resistance_regions: set[str] = set()
    stability_debit: dict[str, float] = {}
    for cid in sorted(occupied_by_country.keys()):
        underfunded = cid in garrison_underfunded
        for rid in sorted(occupied_by_country[cid]):
            r = world.regions[rid]
            triggers: list[str] = []
            if underfunded:
                triggers.append("garrison_underfunded")
            if r.occupation_turns > 0 and (r.occupation_turns % pc.occupation_unrest_interval == 0):
                triggers.append(f"occupation_turns={r.occupation_turns}")
            if not triggers:
                continue
            resistance_regions.add(rid)
            events.append(_mk_event(
                sim_id, turn, seq, EventDomain.WAR,
                "war.resistance",
                actors=[cid, r.owner_country_id], subjects=[rid],
                description=f"{rid} 居民起则（触发：{','.join(triggers)}）；本回合产出归零",
                numeric_impact={
                    "region_id": rid, "occupier": cid,
                    "owner": r.owner_country_id,
                    "occupation_turns": r.occupation_turns,
                    "triggers": triggers,
                },
                visibility=EventVisibility.public(),
            ))
            seq += 1
            # 安定度递接：每地区 -0.02，本回合累计上限 0.10
            stability_debit[cid] = stability_debit.get(cid, 0.0) + 0.02

    # 步 4：安定度一次性扣除（封顶 0.10）
    for cid in sorted(stability_debit.keys()):
        debit = min(0.10, stability_debit[cid])
        country = world.countries.get(cid)
        if country is None:
            continue
        before = country.stability
        country.stability = _clamp01(country.stability - debit)
        events.append(_mk_event(
            world.simulation.id, turn, seq, EventDomain.DOMESTIC,
            "war.resistance_stability_penalty",
            actors=[cid], subjects=[cid],
            description=f"{cid} 因占领区抵抗 stability {before:.2f} → {country.stability:.2f}",
            numeric_impact={
                "stability_before": before, "stability_after": country.stability,
                "debit": debit,
            },
            visibility=EventVisibility.public(),
        ))
        seq += 1

    return world, events, resistance_regions
