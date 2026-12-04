"""国家长期记忆写入与淘汰（§11.23）。

白名单事件→固定模板→写入 country_memories。上限 20 条；
溢出时按 (weight 升序, turn 升序) 淘汰第一条。
写入决策包时按 (weight 降序, turn 降序) 取前 8 条，上限 500 tokens。
同一事件不为同一国家重复写入（按 source_event_id 去重）。
本步仅提供内存型实现。持久化层接入属于步骤 6。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from app.agents.tokens import estimate_tokens

MAX_MEMORY_PER_COUNTRY = 20
DECISION_MEMORY_TOP_K = 8
DECISION_MEMORY_BUDGET = 500

_TEMPLATES: dict[str, tuple[int, str]] = {
    "war.declared": (5, "T{turn}：{a} 向 {b} 宣战，理由：{casus_belli}"),
    "diplomacy.treaty_broken": (5, "T{turn}：{a} 撕毁与 {b} 的 {treaty_type}"),
    "diplomacy.call_to_arms_rejected": (4, "T{turn}：{a} 未履行对 {b} 的参战义务"),
    "war.region_control_changed": (3, "T{turn}：{region} 控制权由 {a} 转入 {b}"),
    "war.ended": (3, "T{turn}：{a} 与 {b} 达成和平，{terms_digest}"),
    "diplomacy.call_to_arms_answered": (2, "T{turn}：{a} 应召参战支援 {b}"),
    "diplomacy.treaty_signed": (1, "T{turn}：{a} 与 {b} 签订 {treaty_type}"),
}


@dataclass
class MemoryEntry:
    country_id: str
    turn: int
    weight: int
    text: str
    source_event_id: str


@dataclass
class MemoryStore:
    entries: dict[str, list[MemoryEntry]] = field(default_factory=dict)

    def write_from_event(
        self,
        *,
        country_id: str,
        event_type: str,
        turn: int,
        source_event_id: str,
        template_vars: dict,
    ) -> MemoryEntry | None:
        rule = _TEMPLATES.get(event_type)
        if rule is None:
            return None
        weight, tmpl = rule
        # §11.23: 保留完整模板文本；500-token 预算由 top_for_decision 控制总量，无需单条截断。
        text = tmpl.format(turn=turn, **template_vars)
        lst = self.entries.setdefault(country_id, [])
        # 按 source_event_id 去重；再按正文去重。
        # 仅靠事件 id 不够：同一语义的事件（反复签同一条约、同一格反复易手）
        # 每次都是新事件 id，会把同一句话重复塞进 20 条上限里挤掉真正的历史。
        for e in lst:
            if e.source_event_id == source_event_id or e.text == text:
                return None
        entry = MemoryEntry(
            country_id=country_id,
            turn=turn,
            weight=weight,
            text=text,
            source_event_id=source_event_id,
        )
        lst.append(entry)
        # 溢出时按 (weight升, turn升) 淘汰第一条
        if len(lst) > MAX_MEMORY_PER_COUNTRY:
            lst.sort(key=lambda e: (e.weight, e.turn))
            lst.pop(0)
        return entry

    def top_for_decision(self, country_id: str) -> list[MemoryEntry]:
        lst = list(self.entries.get(country_id, []))
        lst.sort(key=lambda e: (-e.weight, -e.turn))
        chosen: list[MemoryEntry] = []
        total_tokens = 0
        for e in lst:
            if len(chosen) >= DECISION_MEMORY_TOP_K:
                break
            t = estimate_tokens(e.text)
            if total_tokens + t > DECISION_MEMORY_BUDGET:
                break
            chosen.append(e)
            total_tokens += t
        return chosen
