"""DIPLOMACY 阶段：消息、提议、条约、宣战、信誉（施工文档 §5 步骤 6 / §9.1）。

设计约束（严格取自主文档 + §11 裁定）：
- 无 IO：仅接收 WorldState + 命令 + 回合号，返回 (world, events)。
- 数值裁决独占：LLM 只表达意图，本引擎不看 LLM 文本。
- 事件先行：任何状态变更前先构造 DomainEvent；同回合内 seq 严格递增。
- 提议默认有效期 2 回合（§9 假设），CALL_TO_ARMS 为 1 回合。
- CALL_TO_ARMS 未响应即过期 → 视为拒绝防御义务，扣发起方受援者的信誉印象（对拒绝方本人）。
- 条约撕毁：agreement.active = False，撕毁方 diplomatic_reputation -= break_treaty_reputation_penalty。
- 宣战：产生 War（含 casus_belli 与 1-2 个 war_goals），写 war.declared 事件；不自动生成前线（Step 7）。
- 和平：仅生成 Proposal(type=PROPOSE_PEACE)；实际条款执行属 PeaceEngine（Step 8）。
- 阶段内子顺序（不得改变）：
    1) 过期扫描：expires_turn < turn 且 status=PENDING → EXPIRED（CALL_TO_ARMS 附加拒援惩罚）。
    2) 按 country_id 字典序，依次执行每国命令；同国内按 DIPLOMATIC_ACTION_1、_2 顺序。
- 不做的事：不生成前线、不结算战斗、不改 owner_country_id、不自动接受提议。
"""
from __future__ import annotations

import uuid
from typing import Mapping

from app.domain.commands import DiplomaticCommand, TurnCommandSet
from app.domain.execution import DeliveryTone, DiplomaticDelivery, ExecutionContext
from app.domain.enums import (
    DiplomaticAction,
    EventDomain,
    ProposalStatus,
    TreatyType,
    TurnPhase,
    WarGoalType,
    WarStatus,
)
from app.domain.events import DomainEvent, EventVisibility
from app.domain.models import Agreement, Proposal, War, WarGoal
from app.domain.relations_ledger import (
    normalize_proposal_terms,
    open_promise_from_accepted_proposal,
)
from app.domain.world import WorldState

# ---- 常量：默认提议有效期（§9 实现假设）
# v1.37 修复：信件与提议要等到**下一回合**的 CHANGES_SINCE_LAST_TURN 才会出现在
# 收件国案头，旧 TTL 等于让对方看到时几乎已经过期（CALL_TO_ARMS 更极端：看到即失效，
# 还要白挨一次“未响应”的信誉惩罚）。两个 TTL 各加一回合，抵掉这一回合投递延迟。
DEFAULT_PROPOSAL_TTL = 3  # 一般提议（2 回合有效期 + 1 回合投递延迟）
CALL_TO_ARMS_TTL = 2      # CALL_TO_ARMS（§9 的一回合 + 1 回合投递延迟）

# ---- 提议类型 → 条约类型（ACCEPT 时用于建立 Agreement）
_PROPOSAL_TO_TREATY: dict[str, TreatyType] = {
    DiplomaticAction.PROPOSE_ALLIANCE.value: TreatyType.ALLIANCE,
    DiplomaticAction.PROPOSE_NON_AGGRESSION.value: TreatyType.NON_AGGRESSION,
    DiplomaticAction.PROPOSE_TRADE.value: TreatyType.TRADE,
    DiplomaticAction.PROPOSE_PEACE.value: TreatyType.PEACE,
}


def _new_id(prefix: str) -> str:
    # 命名 ID 只用于标签，非结算随机来源，可用 uuid（与 DomainEvent 一致）
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _clamp_unit(v: float) -> float:
    return max(0.0, min(1.0, v))


def _mk_event(
    sim_id: str, turn: int, seq: int, domain: EventDomain, event_type: str,
    actors: list[str], subjects: list[str], description: str,
    numeric_impact: dict, visibility: EventVisibility,
) -> DomainEvent:
    return DomainEvent(
        simulation_id=sim_id,
        turn=turn,
        sequence=seq,
        phase=TurnPhase.DIPLOMACY,
        domain=domain,
        type=event_type,
        actor_country_ids=list(actors),
        subject_ids=list(subjects),
        description=description,
        numeric_impact=numeric_impact,
        visibility=visibility,
    )


# ============================================================== 主入口
def apply_diplomacy(
    world: WorldState,
    turn: int,
    commands_by_country: Mapping[str, TurnCommandSet] | None,
    seq_start: int = 0,
    execution_context: Mapping[str, ExecutionContext] | None = None,
) -> tuple[WorldState, list[DomainEvent]]:
    """就地更新 world（proposals / agreements / wars / countries.diplomatic_reputation），
    返回新世界与本阶段事件列表。commands_by_country 可为 None（例如全 HOLD 的 stub 回合）。"""
    events: list[DomainEvent] = []
    seq = seq_start
    sim_id = world.simulation.id

    # ---- 子步 1：扫描过期提议
    for pid in sorted(world.proposals.keys()):
        prop = world.proposals[pid]
        if prop.status is not ProposalStatus.PENDING:
            continue
        if prop.expires_turn >= turn:
            continue
        prop.status = ProposalStatus.EXPIRED
        # CALL_TO_ARMS 未响应视为拒绝防御义务 → 每个未回应的 recipient 各自扣信誉
        if prop.type == DiplomaticAction.CALL_TO_ARMS.value:
            penalty = world.peace_constants.call_to_arms_reject_reputation_penalty
            for rid in sorted(prop.recipients):
                if rid not in world.countries:
                    continue
                recipient = world.countries[rid]
                before = recipient.diplomatic_reputation
                recipient.diplomatic_reputation = _clamp_unit(before - penalty)
                events.append(_mk_event(
                    sim_id, turn, seq, EventDomain.DIPLOMACY,
                    "diplomacy.call_to_arms_unanswered",
                    actors=[rid], subjects=[prop.sender, rid],
                    description=(
                        f"{rid} 未在期限内响应 {prop.sender} 的 CALL_TO_ARMS，"
                        f"信誉 {before:.2f} → {recipient.diplomatic_reputation:.2f}"
                    ),
                    numeric_impact={
                        "proposal_id": pid, "sender": prop.sender, "recipient": rid,
                        "reputation_before": before,
                        "reputation_after": recipient.diplomatic_reputation,
                        "penalty": penalty,
                    },
                    visibility=EventVisibility.public(),
                )); seq += 1
        else:
            events.append(_mk_event(
                sim_id, turn, seq, EventDomain.DIPLOMACY,
                "diplomacy.proposal_expired",
                actors=[prop.sender], subjects=[pid],
                description=f"{prop.type} 提议 {pid} 已过期",
                numeric_impact={"proposal_id": pid, "type": prop.type},
                visibility=EventVisibility.public() if not prop.is_secret
                          else EventVisibility.restricted([prop.sender, *prop.recipients]),
            )); seq += 1

    # ---- 子步 2：按国字典序执行本回合命令
    if commands_by_country:
        for cid in sorted(commands_by_country.keys()):
            cmdset = commands_by_country[cid]
            if cmdset.country_id != cid:
                continue  # 防守：命令国家 ID 不一致则跳过
            # v2.0 §9.3/§9.4：外务阳奉阴违的「软化语气」按收件国索引；
            # execution_context 为 None 时 deliveries 为空表，行为与 v1.46 一致。
            _ctx = execution_context.get(cid) if execution_context else None
            deliveries = _ctx.diplomatic_delivery if _ctx is not None else {}
            for cmd in cmdset.diplomatic:
                new_events, seq = _apply_one(world, turn, seq, cid, cmd, deliveries)
                events.extend(new_events)
            # v1.37 修复：PUBLIC_MESSAGE 字段此前从未被投递。解析器把它存进
            # TurnCommandSet.public_message，但引擎只处理 SEND_PUBLIC_MESSAGE
            # 这个外交动作，于是模型写在 PUBLIC_MESSAGE 行里的对外发言全程无人收到
            # （只在诊断接口里能看到）。这里把该字段补投为一次公开宣告；
            # 若本回合已经显式用了 SEND_PUBLIC_MESSAGE，则不重复发。
            _has_public_action = any(
                cmd.action is DiplomaticAction.SEND_PUBLIC_MESSAGE
                for cmd in cmdset.diplomatic
            )
            _pub_text = str(getattr(cmdset, "public_message", None) or "").strip()
            if _pub_text and not _has_public_action:
                _pub_cmd = DiplomaticCommand(
                    action=DiplomaticAction.SEND_PUBLIC_MESSAGE,
                    target_country_id=None,
                    payload={"text": _pub_text, "content": _pub_text},
                )
                new_events, seq = _do_public_message(
                    world, turn, seq, cid, _pub_cmd
                )
                events.extend(new_events)

    return world, events


# ============================================================== 单条命令分派
def _apply_one(
    world: WorldState, turn: int, seq: int, cid: str, cmd: DiplomaticCommand,
    deliveries: Mapping[str, DiplomaticDelivery] | None = None,
) -> tuple[list[DomainEvent], int]:
    action = cmd.action
    if action is DiplomaticAction.NONE:
        return [], seq
    if action is DiplomaticAction.SEND_PUBLIC_MESSAGE:
        return _do_public_message(world, turn, seq, cid, cmd)
    if action is DiplomaticAction.SEND_SECRET_MESSAGE:
        return _do_secret_message(world, turn, seq, cid, cmd)
    if action in (
        DiplomaticAction.PROPOSE_ALLIANCE,
        DiplomaticAction.PROPOSE_NON_AGGRESSION,
        DiplomaticAction.PROPOSE_TRADE,
        DiplomaticAction.PROPOSE_PEACE,
    ):
        _delivery = (
            deliveries.get(cmd.target_country_id or "") if deliveries else None
        )
        return _do_propose(world, turn, seq, cid, cmd, _delivery)
    if action is DiplomaticAction.CALL_TO_ARMS:
        return _do_call_to_arms(world, turn, seq, cid, cmd)
    if action in (
        DiplomaticAction.ACCEPT_PROPOSAL,
        DiplomaticAction.REJECT_PROPOSAL,
    ):
        # v1.37 修复：同一发起国在同一回合可能递来多份提议，而提示词只让模型填
        # 发起国 ID，旧实现固定回应“最早那一条”，其余提议无论如何都答不上。
        # 校验器现在会把该国全部待响应提议写进 payload["proposal_ids"]，
        # 这里逐条回应（缺该字段时退回单条老行为）。
        handler = (
            _do_accept
            if action is DiplomaticAction.ACCEPT_PROPOSAL
            else _do_reject
        )
        pids = cmd.payload.get("proposal_ids")
        if not isinstance(pids, list) or not pids:
            _single = cmd.payload.get("proposal_id")
            pids = [_single] if isinstance(_single, str) else []
        out: list[DomainEvent] = []
        for pid in pids:
            if not isinstance(pid, str):
                continue
            one = DiplomaticCommand(
                action=action,
                target_country_id=cmd.target_country_id,
                payload={**cmd.payload, "proposal_id": pid},
            )
            evs, seq = handler(world, turn, seq, cid, one)
            out.extend(evs)
        return out, seq
    if action is DiplomaticAction.DECLARE_WAR:
        return _do_declare_war(world, turn, seq, cid, cmd)
    if action is DiplomaticAction.BREAK_TREATY:
        return _do_break_treaty(world, turn, seq, cid, cmd)
    return [], seq  # unreachable given DiplomaticAction 枚举穷尽


# ---------------------------------------------------------------- 消息
def _msg_body(text, limit):
    """把信件正文压成单行，供事件描述直接携带；空信也要有可读占位。"""
    body = " ".join((text or "").split())
    return body[:limit] if body else "（未附正文）"


def _do_public_message(world, turn, seq, cid, cmd):
    text = str(cmd.payload.get("text") or cmd.payload.get("content") or "")
    ev = _mk_event(
        world.simulation.id, turn, seq, EventDomain.DIPLOMACY,
        "diplomacy.public_message",
        actors=[cid], subjects=[cid] + sorted(k for k in world.countries if k != cid),
        # v1.37 修复：校验器允许 400 字公开发言，事件描述却砍到 200 字，
        # 后半段内容永远送不到别国案头。两处上限统一为 400。
        description=f"{cid} 向列国公开宣告：{_msg_body(text, 400)}",
        numeric_impact={"target": cmd.target_country_id, "length": len(text)},
        visibility=EventVisibility.public(),
    )
    return [ev], seq + 1


def _do_secret_message(world, turn, seq, cid, cmd):
    target = cmd.target_country_id
    if not target or target not in world.countries:
        return [], seq  # 目标不合法则静默丢弃（应由 validator 前置拦截）
    text = str(cmd.payload.get("text") or cmd.payload.get("content") or "")
    ev = _mk_event(
        world.simulation.id, turn, seq, EventDomain.DIPLOMACY,
        "diplomacy.secret_message",
        actors=[cid], subjects=[cid, target],
        description=f"{cid} 遣使递来密信：{_msg_body(text, 400)}",
        numeric_impact={"target": target, "length": len(text), "text": _msg_body(text, 400)},
        visibility=EventVisibility.restricted([cid, target]),
    )
    return [ev], seq + 1


# ---------------------------------------------------------------- 提议
def _do_propose(world, turn, seq, cid, cmd, delivery=None):
    target = cmd.target_country_id
    if not target or target not in world.countries or target == cid:
        return [], seq
    is_secret = bool(cmd.payload.get("is_secret", False))
    ttl = DEFAULT_PROPOSAL_TTL
    # v1.35：提议附带的说明文字（content/text）需原样传到对方，不能只存事件日志。
    content = cmd.payload.get("content") or cmd.payload.get("text")
    content = str(content).strip() if content else None
    terms, promise_terms_error = normalize_proposal_terms(
        cmd.payload.get("terms", {}), opened_turn=int(turn)
    )
    prop = Proposal(
        id=_new_id("prop"),
        type=cmd.action.value,
        sender=cid,
        recipients=[target],
        terms=terms,
        status=ProposalStatus.PENDING,
        created_turn=turn,
        expires_turn=turn + ttl,
        is_secret=is_secret,
        content=content,
    )
    world.proposals[prop.id] = prop
    desc = f"{cid} 向 {target} 提出 {prop.type}"
    if content:
        desc += f"，说明：{_msg_body(content, 400)}"
    numeric: dict[str, object] = {
        "proposal_id": prop.id, "type": prop.type, "target": target,
        "expires_turn": prop.expires_turn, "is_secret": is_secret,
        "content": content or None,
        "promise_terms_error": promise_terms_error or None,
    }
    # v2.0 §9.3：外务阳奉阴违只软化语气，不改动作与目标。软化痕迹挂在事件上，
    # Proposal 本身是 extra="forbid" 的旧契约（§2.2），一个字段都不加。
    if delivery is not None and delivery.delivery_tone is DeliveryTone.SOFTENED:
        numeric["delivery_tone"] = delivery.delivery_tone.value
        numeric["acceptance_penalty"] = delivery.acceptance_penalty
    ev = _mk_event(
        world.simulation.id, turn, seq, EventDomain.DIPLOMACY,
        "diplomacy.proposal_created",
        actors=[cid], subjects=[prop.id, target],
        description=desc,
        numeric_impact=numeric,
        visibility=EventVisibility.public() if not is_secret
                  else EventVisibility.restricted([cid, target]),
    )
    return [ev], seq + 1


def _do_call_to_arms(world, turn, seq, cid, cmd):
    target = cmd.target_country_id
    if not target or target not in world.countries or target == cid:
        return [], seq
    war_id = cmd.payload.get("war_id")
    if not isinstance(war_id, str) or war_id not in world.wars:
        # 运行日志里 50 次 CALL_TO_ARMS 的 war_id 全是 None：模型几乎不会自己填。
        # 缺失时按发起国当前进行中的战争回填，取 id 最小者保证确定性。
        war_id = next(
            (
                w.id
                for w in sorted(world.wars.values(), key=lambda x: x.id)
                if w.status is WarStatus.ACTIVE
                and (cid in w.attackers or cid in w.defenders)
            ),
            None,
        )
    prop = Proposal(
        id=_new_id("cta"),
        type=DiplomaticAction.CALL_TO_ARMS.value,
        sender=cid,
        recipients=[target],
        terms={"war_id": war_id} if war_id else {},
        status=ProposalStatus.PENDING,
        created_turn=turn,
        expires_turn=turn + CALL_TO_ARMS_TTL,
        is_secret=False,
    )
    world.proposals[prop.id] = prop
    ev = _mk_event(
        world.simulation.id, turn, seq, EventDomain.DIPLOMACY,
        "diplomacy.call_to_arms",
        actors=[cid], subjects=[prop.id, target],
        description=f"{cid} 召唤 {target} 参战（war_id={war_id}）",
        numeric_impact={"proposal_id": prop.id, "target": target, "war_id": war_id,
                        "expires_turn": prop.expires_turn},
        visibility=EventVisibility.public(),
    )
    return [ev], seq + 1


# ---------------------------------------------------------------- 接受 / 拒绝
def _do_accept(world, turn, seq, cid, cmd):
    pid = cmd.payload.get("proposal_id")
    if not isinstance(pid, str) or pid not in world.proposals:
        return [], seq
    prop = world.proposals[pid]
    if prop.status is not ProposalStatus.PENDING:
        return [], seq  # 已终态：由 validator 兜底 DUPLICATE_PROPOSAL；此处安静丢弃
    if cid not in prop.recipients:
        return [], seq
    prop.status = ProposalStatus.ACCEPTED
    events: list[DomainEvent] = []
    events.append(_mk_event(
        world.simulation.id, turn, seq, EventDomain.DIPLOMACY,
        "diplomacy.proposal_accepted",
        actors=[cid], subjects=[pid, prop.sender],
        description=f"{cid} 接受了 {prop.sender} 的 {prop.type} 提议",
        numeric_impact={"proposal_id": pid, "type": prop.type, "sender": prop.sender},
        visibility=EventVisibility.public() if not prop.is_secret
                  else EventVisibility.restricted([prop.sender, *prop.recipients]),
    )); seq += 1

    promise = open_promise_from_accepted_proposal(
        world, prop, cid, turn=int(turn)
    )
    if promise is not None:
        events.append(_mk_event(
            world.simulation.id, turn, seq, EventDomain.DIPLOMACY,
            "diplomacy.promise_opened",
            actors=[prop.sender], subjects=[promise.entry_id, cid],
            description=f"{prop.sender} 对 {cid} 立下结构化承诺",
            numeric_impact={
                "proposal_id": prop.id,
                "promise_entry_id": promise.entry_id,
                "due_turn": promise.due_turn,
            },
            visibility=(EventVisibility.public() if not prop.is_secret
                        else EventVisibility.restricted([prop.sender, cid])),
        )); seq += 1

    # 建立条约（除 CALL_TO_ARMS 外）
    treaty_type = _PROPOSAL_TO_TREATY.get(prop.type)
    if treaty_type is not None:
        parties = sorted({prop.sender, *prop.recipients})
        # 有效期：PEACE / TRADE / NON_AGGRESSION 默认 10 回合（§9 允许作为实现假设），
        # ALLIANCE 无固定期限（end_turn=None）。可被 BREAK_TREATY 中止。
        end_turn = None if treaty_type is TreatyType.ALLIANCE else turn + 10
        existing = next(
            (
                a
                for a in sorted(world.agreements.values(), key=lambda x: x.id)
                if a.active and a.type is treaty_type and sorted(a.parties) == parties
            ),
            None,
        )
        if existing is not None:
            # 同一组当事国之间已有同类生效条约：续期，不再签第二份。
            # 否则 agreements 会堆叠等价条约，条约摘要与记忆同时重复刷屏。
            if end_turn is not None and (
                existing.end_turn is None or end_turn > existing.end_turn
            ):
                existing.end_turn = end_turn
            return events, seq
        ag = Agreement(
            id=_new_id("tr"), type=treaty_type, parties=parties,
            start_turn=turn, end_turn=end_turn,
            terms=dict(prop.terms), active=True,
        )
        world.agreements[ag.id] = ag
        events.append(_mk_event(
            world.simulation.id, turn, seq, EventDomain.DIPLOMACY,
            "diplomacy.treaty_signed",
            actors=parties, subjects=[ag.id],
            description=f"{'/'.join(parties)} 签订 {treaty_type.value}",
            numeric_impact={"agreement_id": ag.id, "type": treaty_type.value,
                            "parties": parties, "end_turn": end_turn},
            visibility=EventVisibility.public() if not prop.is_secret
                      else EventVisibility.restricted(parties),
        )); seq += 1
    elif prop.type == DiplomaticAction.CALL_TO_ARMS.value:
        events.append(_mk_event(
            world.simulation.id, turn, seq, EventDomain.DIPLOMACY,
            "diplomacy.call_to_arms_answered",
            actors=[cid], subjects=[prop.sender, cid],
            description=f"{cid} 应召，将支援 {prop.sender}",
            numeric_impact={"proposal_id": pid, "sender": prop.sender, "answerer": cid,
                            "war_id": prop.terms.get("war_id")},
            visibility=EventVisibility.public(),
        )); seq += 1
    return events, seq


def _do_reject(world, turn, seq, cid, cmd):
    pid = cmd.payload.get("proposal_id")
    if not isinstance(pid, str) or pid not in world.proposals:
        return [], seq
    prop = world.proposals[pid]
    if prop.status is not ProposalStatus.PENDING:
        return [], seq
    if cid not in prop.recipients:
        return [], seq
    prop.status = ProposalStatus.REJECTED
    events: list[DomainEvent] = []
    # v1.33：把拒绝方给出的理由一并交付给提议方，否则对方只能看到“被拒绝”而不知道为什么。
    reason = str(cmd.payload.get("content") or cmd.payload.get("text") or "").strip()
    desc = f"{cid} 拒绝了 {prop.sender} 的 {prop.type} 提议"
    if reason:
        desc += f"，理由：{reason}"
    events.append(_mk_event(
        world.simulation.id, turn, seq, EventDomain.DIPLOMACY,
        "diplomacy.proposal_rejected",
        actors=[cid], subjects=[pid, prop.sender],
        description=desc,
        numeric_impact={"proposal_id": pid, "type": prop.type, "sender": prop.sender, "reason": reason or None},
        visibility=EventVisibility.public() if not prop.is_secret
                  else EventVisibility.restricted([prop.sender, *prop.recipients]),
    )); seq += 1

    # CALL_TO_ARMS 显式拒绝 → 拒援惩罚
    if prop.type == DiplomaticAction.CALL_TO_ARMS.value:
        recipient = world.countries.get(cid)
        if recipient is not None:
            penalty = world.peace_constants.call_to_arms_reject_reputation_penalty
            before = recipient.diplomatic_reputation
            recipient.diplomatic_reputation = _clamp_unit(before - penalty)
            events.append(_mk_event(
                world.simulation.id, turn, seq, EventDomain.DIPLOMACY,
                "diplomacy.call_to_arms_rejected",
                actors=[cid], subjects=[prop.sender, cid],
                description=(
                    f"{cid} 拒绝支援 {prop.sender}，信誉 {before:.2f} → "
                    f"{recipient.diplomatic_reputation:.2f}"
                ),
                numeric_impact={
                    "proposal_id": pid, "sender": prop.sender, "recipient": cid,
                    "reputation_before": before,
                    "reputation_after": recipient.diplomatic_reputation,
                    "penalty": penalty,
                },
                visibility=EventVisibility.public(),
            )); seq += 1
    return events, seq


# ---------------------------------------------------------------- 宣战
def _do_declare_war(world, turn, seq, cid, cmd):
    target = cmd.target_country_id
    if not target or target not in world.countries or target == cid:
        return [], seq
    casus_belli = str(cmd.payload.get("casus_belli") or cmd.payload.get("content") or "").strip() or "未声明"
    goals_raw = cmd.payload.get("war_goals", [])
    if not isinstance(goals_raw, list) or not (1 <= len(goals_raw) <= 2):
        return [], seq
    goals: list[WarGoal] = []
    for g in goals_raw:
        # 校验器传入的是战争目标关键词字符串（如 ["TAKE_REGION"]）；
        # 单测与其他调用方可能直接传结构化 dict。两种形状都要接受。
        if isinstance(g, str):
            g = {"type": g}
        if not isinstance(g, dict):
            return [], seq
        try:
            gt = WarGoalType(g.get("type"))
            # 修复：校验器仅传过来关键词字符串（如 ["TAKE_REGION"]），不带 target_region_id /
            # reparations_amount；而 WarGoal 对 TAKE_REGION / REPARATIONS 有强制字段校验，若不补齐
            # 默认值就会抛异常被下面 except 吸收，导致战争静靓未建立。这里补上合理默认值。
            target_region_id = g.get("target_region_id")
            if gt is WarGoalType.TAKE_REGION and not target_region_id:
                target_region_id = world.countries[target].capital_region_id
            reparations_amount = g.get("reparations_amount")
            if gt is WarGoalType.REPARATIONS and reparations_amount is None:
                reparations_amount = 0
            goals.append(WarGoal(
                type=gt,
                target_country_id=g.get("target_country_id", target),
                target_region_id=target_region_id,
                reparations_amount=reparations_amount,
            ))
        except Exception:
            return [], seq
    war = War(
        id=_new_id("war"),
        attackers=[cid], defenders=[target],
        casus_belli=casus_belli, war_goals=goals,
        start_turn=turn, status=WarStatus.ACTIVE,
    )
    world.wars[war.id] = war
    ev = _mk_event(
        world.simulation.id, turn, seq, EventDomain.WAR,
        "war.declared",
        actors=[cid], subjects=[war.id, target],
        description=f"{cid} 向 {target} 宣战：{casus_belli}",
        numeric_impact={
            "war_id": war.id, "attackers": [cid], "defenders": [target],
            "casus_belli": casus_belli,
            "war_goals": [g.model_dump() for g in goals],
        },
        visibility=EventVisibility.public(),
    )
    return [ev], seq + 1


# ---------------------------------------------------------------- 撕毁条约
def _do_break_treaty(world, turn, seq, cid, cmd):
    aid = cmd.payload.get("agreement_id")
    if not isinstance(aid, str) or aid not in world.agreements:
        return [], seq
    ag = world.agreements[aid]
    if not ag.active or cid not in ag.parties:
        return [], seq
    ag.active = False
    breaker = world.countries.get(cid)
    events: list[DomainEvent] = []
    before = breaker.diplomatic_reputation if breaker else None
    if breaker is not None:
        penalty = world.peace_constants.break_treaty_reputation_penalty
        breaker.diplomatic_reputation = _clamp_unit(before - penalty)
    events.append(_mk_event(
        world.simulation.id, turn, seq, EventDomain.DIPLOMACY,
        "diplomacy.treaty_broken",
        actors=[cid], subjects=[aid, *ag.parties],
        description=(
            f"{cid} 撕毁 {ag.type.value}"
            + (f"，信誉 {before:.2f} → {breaker.diplomatic_reputation:.2f}"
               if breaker is not None else "")
        ),
        numeric_impact={
            "agreement_id": aid, "type": ag.type.value,
            "parties": list(ag.parties),
            "reputation_before": before,
            "reputation_after": breaker.diplomatic_reputation if breaker else None,
        },
        visibility=EventVisibility.public(),
    ))
    return events, seq + 1


__all__ = [
    "apply_diplomacy",
    "DEFAULT_PROPOSAL_TTL",
    "CALL_TO_ARMS_TTL",
]
