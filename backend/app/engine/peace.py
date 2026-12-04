"""AFTERMATH 阶段三：和平执行引擎（施工文档 §11.19 / §11.20 / §3.2.4）。

实现约束：
- 本引擎是 **唯一** 可以修改 region.owner_country_id 的路径。
- 不新增字段：根据本回合 diplomacy.proposal_accepted 事件手提取 PROPOSE_PEACE 提议。
- 逐提议：验证→执行领土→执行赔款→执行 REGIME_PRESSURE→信誉惩罚→关战争。
提议 terms 约定（LLM 提交的 payload.terms）：
    {
      "war_id": str,                          # 必填
      "territorial_terms": [region_id, ...],  # 可选，默认 []
      "reparations": int,                     # 可选，默认 0
      "ceasefire_now": bool,                  # 可选，默认 True
      "regime_pressure": bool,                # 可选，默认 False
    }
sender 为“索取方”，recipient 为“垫付方”：领土从垫付方 owner 转至索取方，赔款从垫付方 treasury 转至索取方。
"""
from __future__ import annotations

from app.domain.enums import (
    EventDomain, ProposalStatus, RegionControlStatus, TurnPhase,
    WarGoalType, WarStatus,
)
from app.domain.events import DomainEvent, EventVisibility
from app.domain.world import WorldState

_PROPOSE_PEACE = "PROPOSE_PEACE"


def _clamp01(x: float) -> float:
    return max(0.0, min(1.0, x))


def _mk(sim_id, turn, seq, domain, etype, actors, subjects, desc, ni, vis):
    return DomainEvent(
        simulation_id=sim_id, turn=turn, sequence=seq,
        phase=TurnPhase.AFTERMATH, domain=domain, type=etype,
        actor_country_ids=list(actors), subject_ids=list(subjects),
        description=desc, numeric_impact=ni, visibility=vis,
    )


def _collect_accepted_peace_proposals(cur_events, world: WorldState) -> list[str]:
    ids: list[str] = []
    seen: set[str] = set()
    for e in cur_events:
        if e.type != "diplomacy.proposal_accepted":
            continue
        ni = e.numeric_impact or {}
        if ni.get("type") != _PROPOSE_PEACE:
            continue
        pid = ni.get("proposal_id")
        if not isinstance(pid, str) or pid in seen:
            continue
        prop = world.proposals.get(pid)
        if prop is None or prop.status is not ProposalStatus.ACCEPTED:
            continue
        ids.append(pid)
        seen.add(pid)
    return ids


def _deactivate_treaty_from_proposal(world: WorldState, prop) -> None:
    parties = sorted({prop.sender, *prop.recipients})
    # 最新创建且与 prop 匹配的 PEACE 条约失活（无 id 反向引用，取同参与方且 active 最新一条）
    from app.domain.enums import TreatyType
    cands = [a for a in world.agreements.values()
             if a.type is TreatyType.PEACE and sorted(a.parties) == parties and a.active]
    if cands:
        cands.sort(key=lambda a: a.start_turn, reverse=True)
        cands[0].active = False


def _apply_one_offer(world: WorldState, turn: int, seq: int, pid: str,
                     ) -> tuple[list[DomainEvent], int]:
    events: list[DomainEvent] = []
    sim_id = world.simulation.id
    prop = world.proposals[pid]
    terms = dict(prop.terms or {})
    war_id = terms.get("war_id")
    if not isinstance(war_id, str) or war_id not in world.wars:
        events.append(_mk(
            sim_id, turn, seq, EventDomain.DIPLOMACY,
            "diplomacy.peace_invalid",
            [prop.sender], [pid],
            f"{prop.sender} 和平提议 {pid} 无效：缺少 war_id 或战争不存在",
            {"code": "PEACE_WAR_NOT_FOUND", "proposal_id": pid},
            EventVisibility.public(),
        )); seq += 1
        prop.status = ProposalStatus.REJECTED
        _deactivate_treaty_from_proposal(world, prop)
        return events, seq
    war = world.wars[war_id]
    if war.status is WarStatus.ENDED:
        return events, seq  # 已关战争直接忽略

    # payer / payee 推断：单接受方情形
    if len(prop.recipients) != 1:
        events.append(_mk(
            sim_id, turn, seq, EventDomain.DIPLOMACY,
            "diplomacy.peace_invalid",
            [prop.sender], [pid, war_id],
            f"{prop.sender} 和平提议 {pid} 无效：需单接受方",
            {"code": "PEACE_MULTI_RECIPIENT", "proposal_id": pid},
            EventVisibility.public(),
        )); seq += 1
        prop.status = ProposalStatus.REJECTED
        _deactivate_treaty_from_proposal(world, prop)
        return events, seq
    payee = prop.sender
    payer = prop.recipients[0]
    if payee not in (war.attackers + war.defenders) or payer not in (war.attackers + war.defenders):
        events.append(_mk(
            sim_id, turn, seq, EventDomain.DIPLOMACY,
            "diplomacy.peace_invalid",
            [payee], [pid, war_id],
            f"和平双方不属于战争 {war_id}",
            {"code": "PEACE_PARTY_NOT_IN_WAR", "proposal_id": pid},
            EventVisibility.public(),
        )); seq += 1
        prop.status = ProposalStatus.REJECTED
        _deactivate_treaty_from_proposal(world, prop)
        return events, seq

    territorial = terms.get("territorial_terms") or []
    if not isinstance(territorial, list):
        territorial = []
    reparations = int(terms.get("reparations") or 0)
    regime_pressure = bool(terms.get("regime_pressure", False))
    ceasefire_now = bool(terms.get("ceasefire_now", True))

    # ---- 验证：领土需从 payer owner；未知地区直接拒绝
    for rid in territorial:
        r = world.regions.get(rid)
        if r is None or r.owner_country_id != payer:
            events.append(_mk(
                sim_id, turn, seq, EventDomain.DIPLOMACY,
                "diplomacy.peace_invalid",
                [payee], [pid, war_id],
                f"领土条款含非 {payer} 法理领土或不存在地区 {rid}",
                {"code": "PEACE_TERRITORY_NOT_OWNED", "region_id": rid,
                 "proposal_id": pid},
                EventVisibility.public(),
            )); seq += 1
            prop.status = ProposalStatus.REJECTED
            _deactivate_treaty_from_proposal(world, prop)
            return events, seq

    # ---- §11.19 过提定（仅针对 payee 方声明的目标）
    # §11.19: spec has no target_country filter -- all TAKE_REGION goals count.
    goal_regions = {
        g.target_region_id for g in war.war_goals
        if g.type is WarGoalType.TAKE_REGION
    }
    goal_reparations = sum(
        int(g.reparations_amount or 0) for g in war.war_goals
        if g.type is WarGoalType.REPARATIONS and g.target_country_id == payer
    )
    goal_regime_pressure = any(
        g.type is WarGoalType.REGIME_PRESSURE and g.target_country_id == payer
        for g in war.war_goals
    )
    # 仅当 payee 为声明方（攻方）时才以其目标为基准；防方提议时 goals 就 payer 而言为空，
    # 任何领土需求均视为 extra（符合 §11.19 “超出声明目标”）。
    extra_regions = len([rid for rid in territorial if rid not in goal_regions])
    pc = world.peace_constants
    if extra_regions > pc.overreach_extra_regions:
        events.append(_mk(
            sim_id, turn, seq, EventDomain.DIPLOMACY,
            "diplomacy.peace_rejected_overreach",
            [payee], [pid, war_id],
            f"和平条款超出声明目标 {extra_regions} 个地区（上限 {pc.overreach_extra_regions}），拒绝执行",
            {"code": "PEACE_TERMS_EXCEED_GOALS",
             "proposal_id": pid, "war_id": war_id,
             "extra_regions": extra_regions,
             "limit": pc.overreach_extra_regions,
             "goal_regions": sorted(goal_regions),
             "declared_regions": list(territorial)},
            EventVisibility.public(),
        )); seq += 1
        prop.status = ProposalStatus.REJECTED
        _deactivate_treaty_from_proposal(world, prop)
        return events, seq

    # ---- 执行：领土转移（PeaceEngine 为唯一可改 owner 的路径）
    payee_country = world.countries[payee]
    payer_country = world.countries[payer]
    changed_regions: list[str] = []
    for rid in territorial:
        r = world.regions[rid]
        r.owner_country_id = payee
        r.controller_country_id = payee
        r.control_status = RegionControlStatus.NORMAL
        r.occupation_turns = 0
        # fortification_level 保持（§11.20）
        changed_regions.append(rid)
        events.append(_mk(
            sim_id, turn, seq, EventDomain.WAR,
            "war.territory_transferred",
            [payee, payer], [rid, war_id],
            f"{rid} owner {payer} → {payee}（和约）",
            {"region_id": rid, "from": payer, "to": payee,
             "war_id": war_id, "proposal_id": pid},
            EventVisibility.public(),
        )); seq += 1

    # ---- 执行：赔款（clamp 到 payer.treasury × reparations_max_ratio）
    payable = 0
    if reparations > 0:
        cap = int(payer_country.treasury * pc.reparations_max_ratio)
        payable = min(reparations, cap)
        payer_country.treasury -= payable
        payee_country.treasury += payable
        events.append(_mk(
            sim_id, turn, seq, EventDomain.ECONOMY,
            "war.reparations_paid",
            [payer, payee], [war_id, pid],
            f"{payer} 向 {payee} 赔款 {payable}/{reparations}",
            {"payer": payer, "payee": payee,
             "declared": reparations, "paid": payable,
             "cap": cap, "proposal_id": pid, "war_id": war_id},
            EventVisibility.public(),
        )); seq += 1
        if payable < reparations:
            events.append(_mk(
                sim_id, turn, seq, EventDomain.ECONOMY,
                "diplomacy.reparations_partial",
                [payer, payee], [war_id, pid],
                f"{payer} 赔款不足额 {reparations - payable}（cap={cap}），不再追缴",
                {"shortfall": reparations - payable,
                 "cap": cap, "declared": reparations, "paid": payable,
                 "proposal_id": pid, "war_id": war_id},
                EventVisibility.public(),
            )); seq += 1

    # ---- 执行：REGIME_PRESSURE（仅 stability 扣除，不改 persona / advisories / discouraged_actions）
    regime_applied = False
    if regime_pressure:
        before = payer_country.stability
        payer_country.stability = _clamp01(
            payer_country.stability - pc.regime_pressure_stability_cost,
        )
        regime_applied = True
        events.append(_mk(
            sim_id, turn, seq, EventDomain.DOMESTIC,
            "domestic.regime_pressure_applied",
            [payer, payee], [war_id, pid],
            f"{payer} 受政权压力：stability {before:.2f} → {payer_country.stability:.2f}",
            {"target": payer, "stability_before": before,
             "stability_after": payer_country.stability,
             "cost": pc.regime_pressure_stability_cost,
             "proposal_id": pid, "war_id": war_id},
            EventVisibility.public(),
        )); seq += 1

    # ---- 信誉惩罚：超出声明目标但在硬上限内（仅少于则不惩罚不奖励）
    overreach_items = 0
    overreach_items += extra_regions
    if reparations > int(max(goal_reparations, 0) * 1.5):
        overreach_items += 1
    if regime_applied and not goal_regime_pressure:
        overreach_items += 1
    if overreach_items > 0:
        penalty = min(
            overreach_items * pc.overreach_reputation_penalty,
            pc.overreach_reputation_penalty_max,
        )
        before = payee_country.diplomatic_reputation
        payee_country.diplomatic_reputation = _clamp01(before - penalty)
        events.append(_mk(
            sim_id, turn, seq, EventDomain.DIPLOMACY,
            "diplomacy.peace_overreach",
            [payee], [war_id, pid],
            f"{payee} 信誉 {before:.2f} → {payee_country.diplomatic_reputation:.2f}"
            f"（超出 {overreach_items} 项）",
            {"overreach_items": overreach_items,
             "extra_regions": extra_regions,
             "reparations_over_goal": reparations > int(max(goal_reparations, 0) * 1.5),
             "regime_pressure_unauthorized": regime_applied and not goal_regime_pressure,
             "reputation_before": before,
             "reputation_after": payee_country.diplomatic_reputation,
             "penalty": penalty,
             "proposal_id": pid, "war_id": war_id},
            EventVisibility.public(),
        )); seq += 1

    # ---- 关战争：存档 war_score，设 end_turn=turn，status=ENDED（ceasefire_now 且当回合执行）
    war.status = WarStatus.ENDED
    war.end_turn = turn
    # 解散本战争相关前线
    for fid in list(war.front_ids):
        if fid in world.fronts:
            del world.fronts[fid]
    war.front_ids = []
    events.append(_mk(
        sim_id, turn, seq, EventDomain.WAR,
        "war.ended",
        [payee, payer], [war_id],
        f"战争 {war_id} 结束（和约）；accept={payer} sender={payee}",
        {"war_id": war_id, "payee": payee, "payer": payer,
         "end_turn": turn, "ceasefire_now": ceasefire_now,
         "transferred_regions": changed_regions,
         "reparations_paid": payable,
         "regime_pressure": regime_applied,
         "proposal_id": pid},
        EventVisibility.public(),
    )); seq += 1

    return events, seq


def apply_peace(
    world: WorldState, turn: int, seq_start: int = 0,
    cur_events: list[DomainEvent] | None = None,
) -> tuple[WorldState, list[DomainEvent]]:
    """执行本回合 DIPLOMACY 阶段刚刚接受的和平提议。cur_events 必传。"""
    if not cur_events:
        return world, []
    seq = seq_start
    events: list[DomainEvent] = []
    for pid in _collect_accepted_peace_proposals(cur_events, world):
        ne, seq = _apply_one_offer(world, turn, seq, pid)
        events.extend(ne)
    return world, events
