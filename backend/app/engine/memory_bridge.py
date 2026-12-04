"""事件 -> 国家长期记忆 的桥接层（施工文档 步骤 6 遗留缺口修复 / 规格 §11.23）。

设计约束：
- 无 IO：仅接收本回合已生成的 DomainEvent 列表与一个 MemoryStore，就地写入。
- 只处理 memories._TEMPLATES 白名单事件类型；其余事件忽略。
- 每种白名单事件类型从 numeric_impact / actor_country_ids / subject_ids 中
  推导模板变量，并只对模板中涉及的国家（a/b）写入各自视角的一条记忆。
- 字段缺失时使用安全兜底（不抛异常），避免因引擎侧字段调整而中断整回合。
"""
from __future__ import annotations

from app.agents.court_state_compiler import prune_seat_memories
from app.agents.memories import MemoryStore
from app.domain.court import CourtSeat, CourtState, SeatMemoryEntry, TrustReadback
from app.domain.events import DomainEvent

SEAT_READBACK_MEMORY_KIND: str = "READBACK"
"""席位私有回读记忆的 ``kind`` 标记（§10.3）。"""


def _first(seq, default="?"):
    return seq[0] if seq else default


def _template_vars_and_parties(ev: DomainEvent) -> tuple[dict, list[str]]:
    """返回 (template_vars, 相关国家 id 列表)。未命中白名单时返回 ({}, [])。"""
    ni = ev.numeric_impact or {}
    actors = ev.actor_country_ids or []
    subjects = ev.subject_ids or []
    a_default = _first(actors)

    if ev.type == "war.declared":
        a = _first(ni.get("attackers") or actors)
        b = _first(ni.get("defenders") or subjects)
        return {"a": a, "b": b, "casus_belli": ni.get("casus_belli", "")}, [a, b]

    if ev.type == "diplomacy.treaty_broken":
        a = a_default
        parties = ni.get("parties") or subjects
        b = next((p for p in parties if p != a), "?")
        return {"a": a, "b": b, "treaty_type": ni.get("type", "")}, [a, b]

    if ev.type == "diplomacy.treaty_signed":
        parties = ni.get("parties") or subjects
        a = _first(parties, a_default)
        b = next((p for p in parties if p != a), "?")
        return {"a": a, "b": b, "treaty_type": ni.get("type", "")}, [a, b]

    if ev.type == "diplomacy.call_to_arms_rejected":
        a = ni.get("sender", "?")
        b = ni.get("recipient", a_default)
        return {"a": a, "b": b}, [a, b]

    if ev.type == "diplomacy.call_to_arms_answered":
        a = ni.get("answerer", a_default)
        b = ni.get("sender", "?")
        return {"a": a, "b": b}, [a, b]

    if ev.type == "war.region_control_changed":
        region = ni.get("region_id", _first(subjects))
        a = ni.get("old_controller", "?")
        b = ni.get("new_controller", a_default)
        return {"region": region, "a": a, "b": b}, [a, b]

    if ev.type == "war.ended":
        a = ni.get("payee", a_default)
        b = ni.get("payer", "?")
        return {"a": a, "b": b, "terms_digest": "领土/赔款条款已执行"}, [a, b]

    return {}, []


def record_turn_memories(
    memory_store: MemoryStore,
    events: list[DomainEvent],
    valid_country_ids: set[str],
) -> int:
    """将本回合事件写入 memory_store。返回实际写入的记忆条数。

    valid_country_ids 用于过滤掉战争 id / 地区 id 等被误当作国家 id 的取值。
    """
    written = 0
    for ev in events:
        template_vars, parties = _template_vars_and_parties(ev)
        if not parties:
            continue
        seen: set[str] = set()
        for cid in parties:
            if cid in seen or cid not in valid_country_ids:
                continue
            seen.add(cid)
            entry = memory_store.write_from_event(
                country_id=cid,
                event_type=ev.type,
                turn=ev.turn,
                source_event_id=ev.id,
                template_vars=template_vars,
            )
            if entry is not None:
                written += 1
    return written


def record_seat_readback_memories(
    court_state: CourtState,
    readbacks,
    *,
    turn: int,
    skip_seats=(),
) -> int:
    """把本回合的信任回读写成**席位私有记忆**（施工文档 §10.3）。

    §12.2 划的线：AI 不读完整纪要，下一回合每席**只**收到自己的回读与有限私有记忆。
    因此本函数只往 ``court_state.seats[seat].private_memories`` 里写本席自己的那几条，
    绝不把别席的回读交叉写入；也不写国家级 :class:`MemoryStore`（那是全局可见的）。

    写入后立即调 :func:`prune_seat_memories` 裁剪，把未决预测归为保留优先项，
    避免席位提示无限膨胀（§6.1）。

    Args:
        court_state: 本国朝廷状态，就地修改。
        readbacks: 本回合产生的 :class:`TrustReadback` 序列。
        turn: 当前回合号。
        skip_seats: 本回合已换人的席位；新人不继承旧人的成绩单（§11.2）。

    Returns:
        实际写入的记忆条数（裁剪前的计数）。

    Raises:
        ValueError: ``turn`` 为负。
    """
    if int(turn) < 0:
        raise ValueError(f"turn must be >= 0, got {turn}")
    skip = set(skip_seats)
    grouped: dict[CourtSeat, list[TrustReadback]] = {}
    for rb in readbacks:
        if rb.seat in skip:
            continue
        grouped.setdefault(rb.seat, []).append(rb)

    written = 0
    for seat, items in grouped.items():
        seat_state = court_state.seats.get(seat)
        if seat_state is None:
            continue
        entries = list(seat_state.private_memories)
        for rb in items:
            text = (rb.summary or "").strip()
            if not text:
                # summary 为空时不写空记忆（SeatMemoryEntry.text 要求非空），
                # 也不静默造一句假话——直接拿结论码当正文。
                text = f"{rb.prediction_id}: {rb.status.value}"
            entries.append(
                SeatMemoryEntry(
                    turn=int(turn),
                    kind=SEAT_READBACK_MEMORY_KIND,
                    text=text,
                    related_prediction_id=rb.prediction_id,
                )
            )
            written += 1
        pending_ids = frozenset(
            p.prediction_id for p in seat_state.pending_predictions
        )
        seat_state.private_memories = list(
            prune_seat_memories(
                entries, current_turn=int(turn), pending_prediction_ids=pending_ids
            )
        )
    return written
